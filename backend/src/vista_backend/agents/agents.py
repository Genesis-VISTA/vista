"""
Logic to build the actual PydanticAI Agent
"""

import dataclasses
import json
import logging
import os
import shutil
import stat
import uuid
import asyncio
from contextlib import aclosing
from typing import AsyncGenerator, AsyncIterator, Literal, Annotated as A, Any
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from urllib.parse import quote

from pydantic import BaseModel, Field, Discriminator
from pydantic_ai import (
    Agent,
    RunContext,
    UsageLimits,
    RunUsage,
    AgentRunResultEvent,
    capture_run_messages,
)
from pydantic_ai.exceptions import ModelHTTPError, ModelRetry
from pydantic_ai.models import Model
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.mcp import (
    MCPServer,
    MCPServerStdio,
    MCPServerStreamableHTTP,
    ProcessToolCallback,
    CallToolFunc,
    ToolResult,
)
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartEndEvent,
    PartStartEvent,
    RetryPromptPart,
    TextPart,
)
from ..db.schemas import LOCAL_USER_ID, UserTable
from .sandbox_start import enter_dev_server
from .inference import (
    RejectedInferenceCredential,
    build_model_for,
    require_inference_credential,
    resolve_inference_target,
)
import mcp.client.session
import mcp.shared.context
import mcp.types
from sqlalchemy import or_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from ..config import settings
from ..db.db import get_engine
from ..metrics import get_recorder, run_id_var
from ..db.schemas import LocalSettingsPublic, ProjectPublic, SkillTable
from ..services.hosted import allowed_clusters, restricted_clusters
from ..services.job_records import describe as describe_jobs
from ..services.job_records import recent_jobs
from ..services.repo_tokens import settings_repo_token
from ..utils.streams import StreamMerger, StreamClosedError
from ..utils.misc import json_dump_if, tool_allowed
from palisade import PalisadeSidecar
from palisade.instrumentation import set_gate_recorder
from palisade.capabilities import (
    ApprovalOutcome,
    PalisadeApprovalCapability,
    PalisadeDeny,
)
from palisade.quarantine import (
    build_code_intent_extraction_agent,
    build_intent_extraction_agent,
    build_quarantine_agent,
)
from .eval_metrics import EvalMetricsCapability
from ..slack.choices import choice_of, choice_schema, register_choice_tool
from ..slack.gate import READ_ONLY, SLACK_INSTRUCTIONS, SlackGateCapability, args_dict
from . import source_fetch
from .kb_fetch import copy_kb_file, kb_prompt_block
from .skills import to_prompt
from .campaign.agent_tools import (
    CampaignDriverDeps,
    campaign_model_for,
    register_campaign_tools,
)
from .campaign.hpc_tools import McpHpcTools
from .campaign.manifest import load_manifest
from .campaign.mcp_invoke import build_invoke
from .campaign.planner import CampaignPlanner, build_subagents


def clusters_rule() -> str | None:
    """The one rule a deployment with an allow-list adds: only those clusters exist here."""
    if restricted_clusters() is None:
        return None
    names = ", ".join(c.title() for c in allowed_clusters())
    return (
        f"## Clusters\n\nOnly these HPC clusters exist here: {names}. Do not offer, plan for "
        "or submit to any other; if asked for one, say it is not available on this deployment."
    )


BASE_SYSTEM_PROMPT = (Path(__file__).parent / "base_system_prompt.md").read_text(
    encoding="utf-8"
)


def research_profile_prompt(local: LocalSettingsPublic) -> str:
    """Render the researcher's explicit, global personalization for the agent."""
    if not local.personalize_responses:
        return ""

    labels: dict[str, str] = {
        "si": "SI units",
        "source": "preserve source units",
        "expert": "expert",
        "balanced": "balanced",
        "introductory": "introductory",
        "cite_when_available": "cite sources when available",
        "always_cite": "always cite scientific claims",
        "concise": "keep evidence discussion concise",
    }

    def label(value: str | None) -> str | None:
        return labels.get(value, value) if value else None

    facts: list[tuple[str, str | None]] = [
        ("Role", local.research_role),
        ("Institution or laboratory", local.research_institution),
        (
            "Research interests",
            ", ".join(local.research_interests) if local.research_interests else None,
        ),
        ("Preferred units", label(local.preferred_units)),
        ("Technical depth", label(local.technical_depth)),
        (
            "Evidence preference",
            label(local.evidence_preference),
        ),
    ]
    lines = [f"- {name}: {value}" for name, value in facts if value]
    if not lines:
        return ""
    return "\n".join(
        [
            "## Researcher Profile",
            "The researcher explicitly supplied these global preferences:",
            *lines,
            (
                "Use them as defaults for terminology, examples, units, and response "
                "depth. The current request and Project Information take precedence. "
                "Do not mention or expose this profile unless it is relevant."
            ),
        ]
    )


class LogEntry(BaseModel):
    """
    A log line emitted during an agent run.

    Covers both the backend agent's own logs and logs forwarded from the
    VISTA MCP Server.
    """

    level: str
    """ Log level, e.g. "INFO", "WARNING", "ERROR". """
    area: str
    """ Where the log came from, e.g. "Agent", "Tool:run_bash", "MCP Server". """
    message: str


class LogEvent(LogEntry):
    event_kind: Literal["log"] = "log"


class McpFormElicitationEvent(BaseModel):
    event_kind: Literal["mcp_form_elicitation"] = "mcp_form_elicitation"
    mode: Literal["form"] = "form"
    elicitation_id: str
    message: str
    requested_schema: mcp.types.ElicitRequestedSchema


class McpUrlElicitationEvent(BaseModel):
    event_kind: Literal["mcp_url_elicitation"] = "mcp_url_elicitation"
    mode: Literal["url"] = "url"
    elicitation_id: str
    message: str
    url: str


Channel = Literal["app", "slack"]
"""
Where a turn was started from. One pooled agent serves every channel; the
channel only changes how prompts are answered and what the agent is told (see
`ProjectAgent.channel`).
"""


class McpToolApprovalEvent(BaseModel):
    """
    A high-stakes tool call awaiting human approval (PALISADE, Phase 3.5).

    Emitted when a tool registered with `requires_approval=True` is called.
    Resolve it with the existing `resolve_elicitation(elicitation_id, action,
    content)` API: `action="accept"` approves (optional `content` overrides
    the tool args), `decline`/`cancel` denies.
    """

    event_kind: Literal["mcp_tool_approval"] = "mcp_tool_approval"
    mode: Literal["tool_approval"] = "tool_approval"
    elicitation_id: str
    tool_name: str
    message: str
    args: dict[str, Any] | None = None
    decision_metadata: dict[str, Any] | None = None
    """
    PALISADE gate decision metadata for this call (e.g. G5's fast-tier
    summary: resolved SLURM script, account verified, resource ceiling
    passed, no denylist match). Populated from the sidecar's
    `pending_approval_metadata`; None for tool calls with no gate context.
    """


McpElicitationEvent = (
    McpFormElicitationEvent | McpUrlElicitationEvent | McpToolApprovalEvent
)


class EgressWarning(BaseModel):
    """
    A PALISADE G6 egress finding, surfaced as a warning blurb *after* the
    answer rather than woven into it.

    Emitted (annotate mode) when the egress gate flags an unverified citation
    or a scientific value outside its contract bounds. Kept out of the answer
    text deliberately: a finding the model could have written itself is not a
    finding the reader can trust.
    """

    severity: str = "warning"
    """ `warning` (annotate) or `error` (block mode). """
    message: str
    """ Rendered blurb, already formatted for display. """


def _make_readable_by_others(root: Path) -> None:
    """
    In-process `chmod -R o+rX`, so the sandbox can read skills whatever user it runs as.
    Directories become traversable, and files become readable (and executable when already
    executable by someone). Symlinks are left alone, as `chmod -R` leaves them.
    """
    for dirpath, _dirnames, filenames in os.walk(root):
        _add_mode(Path(dirpath), stat.S_IROTH | stat.S_IXOTH)
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            mode = path.stat().st_mode
            executable = mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            _add_mode(path, stat.S_IROTH | (stat.S_IXOTH if executable else 0))


def _add_mode(path: Path, bits: int) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & bits != bits:
        os.chmod(path, mode | bits)


def agent_volume_root(project_id: uuid.UUID | str, user_id: str | None = None) -> Path:
    """
    The host folder mounted at `/mnt` in the sandbox of `project_id`'s agents.
    Its `data/output` is the sandbox's `/mnt/data/output`.

    `volumes/{user_id}/{project_id}`; the desktop's implicit user `local` keeps
    `volumes/{project_id}`, so existing sandboxes survive. `user_id` defaults to
    the current user's.
    """
    from ..services.current_user import current_user_id

    user_id = user_id or current_user_id()
    base = settings.data_dir / "volumes"
    if user_id == LOCAL_USER_ID:
        return base / str(project_id)
    return base / user_id / str(project_id)


def _remove(path: Path) -> None:
    """Delete a file, symlink or folder. A failure raises: it would stay mounted."""
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    else:
        shutil.rmtree(path)


def stage_skills(
    skills_volume_dir: Path, names: list[str], skill_dirs: dict[str, Path]
) -> None:
    """
    Bring a project's skills volume to exactly `names`: each copied from its folder
    in `skill_dirs` to `<skills_volume_dir>/<name>`, which is how the MCP server
    finds a skill's jobs as `<name>/<job>`. A name without a folder is skipped.

    The volume is shared: every chat of the project has this folder mounted in its
    sandbox, and a new chat stages it while the others run. So it is synced in
    place and never deleted or recreated, or each running sandbox would lose its
    mount. A skill is replaced by building the new copy beside it under a dot name
    (the MCP server ignores names that do not start with a letter or digit) and
    renaming it into place, so a sandbox reads the old copy or the new one.
    """
    skills_volume_dir.mkdir(parents=True, exist_ok=True)
    sources: dict[str, Path] = {}
    for name in names:
        src = skill_dirs.get(name)
        if src is None or not src.is_dir():
            logging.warning(f"Skill {name!r} not found at {src}; skipping")
            continue
        sources[name] = src
    for entry in skills_volume_dir.iterdir():
        # Also clears any dot-named leftover of an interrupted run.
        if entry.name not in sources:
            _remove(entry)
    for name, src in sources.items():
        target = skills_volume_dir / name
        fresh = skills_volume_dir / f".new-{name}"
        old = skills_volume_dir / f".old-{name}"
        for leftover in (fresh, old):
            if leftover.exists() or leftover.is_symlink():
                _remove(leftover)
        shutil.copytree(src, fresh, symlinks=True)
        _make_readable_by_others(fresh)
        if target.exists() or target.is_symlink():
            target.rename(old)
        fresh.rename(target)
        if old.exists() or old.is_symlink():
            _remove(old)
    _make_readable_by_others(skills_volume_dir)


class ProjectAgentResult(BaseModel):
    """
    Result of a single agent turn (`ProjectAgent.run`, or the terminal event
    of `ProjectAgent.run_stream`).

    `new_messages` is a list of PydanticAI `ModelMessage` objects produced during this
    run -- model requests, tool calls, tool returns, and the final text response. Append
    them to your stored `message_history` to continue the conversation on the next call.

    See https://pydantic.dev/docs/ai/core-concepts/agent/#running-agents for the agent
    run model and https://pydantic.dev/docs/ai/core-concepts/messages/ for the message
    schema.
    """

    new_messages: list[ModelMessage]
    """ Messages produced during this run; append to `message_history` for the next call. """
    usage: RunUsage
    """ Token / request usage for this run -- see `pydantic_ai.RunUsage`. """
    logs: list[LogEntry] = Field(default_factory=list)
    """ All log lines emitted during this run (also streamed live as `LogEvent`s). """
    egress_warnings: list[EgressWarning] = Field(default_factory=list)
    """ PALISADE G6 egress findings for this turn (unverified citations,
    out-of-bounds scientific values). Empty when G6 is off or clean. """


class RunCapture:
    """
    Live view of a turn's PydanticAI messages, for a caller that may cancel it.

    `run_stream` points `messages` at the list `capture_run_messages()` fills as
    the turn goes. It holds the prior history plus everything exchanged so far,
    so after a cancel or an error the caller can keep the steps that completed.
    """

    def __init__(self) -> None:
        self.messages: list[ModelMessage] = []


class ProjectAgentResultEvent(BaseModel):
    """Terminal event of `ProjectAgent.run_stream`, carrying the `ProjectAgentResult`."""

    event_kind: Literal["agent_run_result"] = "agent_run_result"
    result: ProjectAgentResult


ProjectAgentStreamEvent = A[
    AgentStreamEvent | LogEvent | McpElicitationEvent | ProjectAgentResultEvent,
    Discriminator("event_kind"),
]


VISTA_MCP_READ_TIMEOUT = 24 * 60 * 60
""" Seconds one VISTA MCP tool call may take. A prompt raised inside a tool call (a
transfer approval, or the optional agenthpc server's SSH login) waits for the
researcher, who may be away for hours. """


def mcp_secret_headers() -> dict[str, str] | None:
    """The shared secret the VISTA MCP server requires, when one is configured."""
    if settings.mcp_secret is None:
        return None
    return {"X-Vista-MCP-Secret": settings.mcp_secret.get_secret_value()}


def get_vista_mcp_server(
    elicitation_callback: mcp.client.session.ElicitationFnT | None = None,
    process_tool_call: ProcessToolCallback | None = None,
    log_handler: mcp.client.session.LoggingFnT | None = None,
) -> MCPServerStreamableHTTP:
    """Connect to the VISTA MCP Server (HTTP) for HPC, RAG, and file display tools."""
    return MCPServerStreamableHTTP(
        url=settings.mcp_url,
        headers=mcp_secret_headers(),
        elicitation_callback=elicitation_callback,
        process_tool_call=process_tool_call,
        log_handler=log_handler,
        log_level="info" if log_handler else None,
        timeout=10,
        read_timeout=VISTA_MCP_READ_TIMEOUT,
    )


SANDBOX_ENV_ALLOWLIST = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TERM", "TZ",
        "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
        "DOCKER_HOST", "CONTAINER_HOST", "PODMAN_HOST", "SYSTEMROOT", "COMSPEC",
        "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
        "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_NO_SYNC",
        "TOKIO_WORKER_THREADS",
    }
)  # fmt: skip
"""
What the dev MCP server (and the container runtime it starts) genuinely needs.
`TOKIO_WORKER_THREADS` sizes microsandbox's runtimes, one worker per core otherwise:
on a many-core host each conversation then costs hundreds of threads (see the
server image's Dockerfile). `UV_NO_SYNC` keeps `uv run dev-mcp-server` from
re-syncing an environment the image built, which it cannot do offline.
"""


def sandbox_env(environ: Mapping[str, str]) -> dict[str, str]:
    """
    The sandbox subprocess's environment: only the allowlisted names, `LC_*`,
    the dev MCP server's own `VISTA_DEV_MCP_*`, and microsandbox's `MSB_*`
    (`MSB_HOME` is the store the package launcher and the server image load the
    sandbox image into; without it the server finds no image and tries to pull
    one). Never the backend's own (`VISTA_BACKEND_*`, the encryption key, model
    and Slack keys, `VISTA_MCP_SECRET`).
    """
    return {
        k: v
        for k, v in environ.items()
        if k in SANDBOX_ENV_ALLOWLIST or k.startswith(("LC_", "VISTA_DEV_MCP_", "MSB_"))
    }


def get_dev_mcp_server(
    volumes: list[tuple[str, str, Literal["r", "w"]]],
    elicitation_callback: mcp.client.session.ElicitationFnT | None = None,
    process_tool_call: ProcessToolCallback | None = None,
    log_handler: mcp.client.session.LoggingFnT | None = None,
) -> MCPServerStdio:
    """
    Launch an dev_mcp_server instance via STDIO for sandbox tools (run_bash, create_file, view).

    This is intended to be called once per `ProjectAgent` so that each project gets an
    isolated sandbox.
    """
    dev_server_dir = settings.mcp_servers_path / "dev_mcp_server"
    return MCPServerStdio(
        command="uv",
        args=["run", "dev-mcp-server", "--transport=stdio"],
        cwd=str(dev_server_dir),
        env={
            # TODO: This is fine for dev server, but when we allow custom servers we'll need to rethink how env vars are set
            # and how the MCP server itself is sandboxed.
            **sandbox_env(os.environ),
            "VISTA_DEV_MCP_VOLUMES": json.dumps(volumes),
        },
        elicitation_callback=elicitation_callback,
        process_tool_call=process_tool_call,
        log_handler=log_handler,
        log_level="info" if log_handler else None,
        timeout=120,
        read_timeout=1800 + 60,
    )


HIDDEN_SANDBOX_TOOLS = frozenset({"wait_task", "signal_task"})
""" Dev MCP server tools only VISTA's own background-task watcher calls, never the agent. """

HIDDEN_TOOLS = HIDDEN_SANDBOX_TOOLS | {"read_hpc_job_state"}
""" Every MCP tool VISTA calls itself and the agent is never offered: these, and the job watches' reading. """

BACKEND_RUN_BASH_ARGS = ("task_id", "log_path")
""" `run_bash` arguments VISTA fills in for a background run; the model is not shown them. """


async def _hide_backend_args(
    ctx: RunContext[Any], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    """Drop the arguments VISTA sets itself from `run_bash`'s schema, as the model sees it."""
    out = []
    for tool_def in tool_defs:
        if tool_def.name == "run_bash":
            schema = dict(tool_def.parameters_json_schema)
            schema["properties"] = {
                k: v
                for k, v in schema.get("properties", {}).items()
                if k not in BACKEND_RUN_BASH_ARGS
            }
            if "required" in schema:
                schema["required"] = [
                    r for r in schema["required"] if r not in BACKEND_RUN_BASH_ARGS
                ]
            tool_def = dataclasses.replace(tool_def, parameters_json_schema=schema)
        out.append(tool_def)
    return out


class ProjectAgent:
    def __init__(
        self,
        project: ProjectPublic,
        local: LocalSettingsPublic,
        session_id: uuid.UUID | None = None,
        model_override: str | None = None,
        owner_id: str = LOCAL_USER_ID,
    ):
        self.project = project
        self.owner_id = owner_id
        """ The project's owner: the skills and knowledge bases this agent resolves by name are theirs (or global). """
        self.local = local
        """ The installation's settings, as they were when this agent was pooled. """
        self.session_id = session_id
        # This chat's own `provider:name` model, loaded when the agent is
        # pooled; changing it evicts the agent (see `update_chat_session`).
        self.model_override = model_override
        # Id per project agent. A new ProjectAgent for the same project will have the same id
        self.id = str(project.id)
        self.volume_root = agent_volume_root(project.id, owner_id)
        self.output_dir = self.volume_root / "data" / "output"
        self.uploads_dir = self.volume_root / "data" / "uploads"
        self.skills_volume_dir = self.volume_root / "skills"
        self._elicitations: dict[str, asyncio.Future] = {}
        # PALISADE is a package and cannot import this host, so the gate
        # timing probe is inverted: we hand it our recorder. Idempotent, and
        # a no-op for behaviour -- an inactive recorder takes no clock
        # reading (see `palisade.instrumentation`).
        set_gate_recorder(get_recorder())
        self._sidecar = PalisadeSidecar(settings.palisade, project)

        # We need to pass constant callbacks to the MCP server, so that we can reuse the same PydanticAI MCPServer
        # instance between run_stream calls and not relaunch the MCP servers each call. However, we need to
        # customize the callbacks in each run_stream call to hook up the streaming output and such. We set the callbacks
        # to dispatch to these, which we will swap out in run_stream.
        # TODO: Note, this means we have to lock to prevent parallel run_stream calls. We should look for a way to remove
        # that restriction. Though, once we implement sessions, we can scope the agent to each session and then locking
        # would be more reasonable.
        self._run_lock = asyncio.Lock()
        # skill name -> allowed_tools pattern string, for tool->skill
        # attribution on metric events (M11/E14). Filled by _setup_volumes
        # from the same SkillTable rows that populate the skills volume.
        self._skill_allowed_tools: dict[str, str] = {}
        self._cur_mcp_elicitation_callback: mcp.client.session.ElicitationFnT | None = (
            None
        )
        self._cur_mcp_process_tool_call: ProcessToolCallback | None = None
        self._cur_mcp_log_handler: mcp.client.session.LoggingFnT | None = None
        # Per-run emitter for high-stakes tool-approval requests (PALISADE
        # R6); set in run_stream when elicitation is enabled.
        self._cur_approval_emit: Callable[..., Any] | None = None
        # Per-run hooks for campaign mode (set in run_stream): the request DB
        # session the campaign tools persist through, and a progress emitter
        # that streams planner/subagent progress into this run's event stream.
        self._cur_db_session: AsyncSession | None = None
        self._cur_progress_emitter: Callable[[str], None] | None = None
        # The current run's channel, read by capabilities through `channel`.
        self._cur_channel: Channel = "app"
        # Asks the researcher to tap one of a few options (`offer_choices`).
        self._cur_choice_ask: (
            Callable[[str, list[str]], Awaitable[str | None]] | None
        ) = None
        self.agent = self._build_agent()

    @property
    def channel(self) -> Channel:
        """The channel of the run in progress; "app" between runs."""
        return self._cur_channel

    @property
    def sidecar(self) -> PalisadeSidecar:
        """The per-session PALISADE sidecar (capability registry, trust
        scorer, incident manager). The trust scorer backing the
        ``/palisade/state`` and ``/palisade/reauth`` endpoints lives
        here."""
        return self._sidecar

    def _build_agent(self) -> Agent:
        """
        Construct a PydanticAI Agent for a project.
        """

        async def elicitation_callback(
            context: mcp.shared.context.RequestContext,
            params: mcp.types.ElicitRequestParams,
        ) -> mcp.types.ElicitResult | mcp.types.ErrorData:
            cb = self._cur_mcp_elicitation_callback
            if cb:
                return await cb(context, params)
            else:
                return mcp.types.ElicitResult(action="cancel")

        async def process_tool_call(
            ctx: RunContext[Any],
            call_tool: CallToolFunc,
            name: str,
            tool_args: dict[str, Any],
        ):
            cb = self._cur_mcp_process_tool_call
            if cb:
                return await cb(ctx, call_tool, name, tool_args)
            else:
                return await call_tool(name, tool_args, metadata=None)

        async def log_handler(
            params: mcp.types.LoggingMessageNotificationParams,
        ) -> None:
            cb = self._cur_mcp_log_handler
            if cb:
                return await cb(params)

        self._dev_mcp_server = get_dev_mcp_server(
            volumes=[
                (str(self.volume_root), "/mnt", "w"),
                # Read-only over the writable /mnt: the MCP server submits
                # `<skill>/<job>` from these files, so an agent able to write
                # here could add a cluster job to a loaded skill with no
                # import by the researcher.
                (str(self.skills_volume_dir), "/mnt/skills", "r"),
            ],
            elicitation_callback=elicitation_callback,
            process_tool_call=process_tool_call,
            log_handler=log_handler,
        )
        self._mcp_servers: list[MCPServer] = [
            get_vista_mcp_server(
                elicitation_callback=elicitation_callback,
                process_tool_call=process_tool_call,
                log_handler=log_handler,
            ),
            self._dev_mcp_server,
        ]
        toolsets = [
            s.filtered(lambda ctx, tool: self._tool_allowed(tool.name)).prepared(
                _hide_backend_args
            )
            for s in self._mcp_servers
        ]

        # PALISADE gates are PydanticAI capabilities (Phase 3.5). The
        # sidecar is the factory that builds the capability list from its
        # active gate set; a flag-off build yields an empty list, keeping
        # the agent byte-identical to baseline VISTA. The Q-LLM agents
        # (built from the top-level model spec) are threaded in for the
        # slow tiers.
        quarantine_agent = None
        intent_extraction_agent = None
        code_intent_extraction_agent = None
        # One `Model` for this agent and its Q-LLM sub-agents. Built from the
        # installation's settings row where they set one, falling back to `Settings`
        # -- see `agents.inference.resolve_inference_target`. Shared rather
        # than rebuilt per sub-agent so all four talk to the same endpoint
        # with the same credential, and so a single HTTP client is reused.
        model = build_model_for(self.local, self.model_override)
        if settings.palisade.quarantine_enabled:
            quarantine_agent = build_quarantine_agent(model)
            intent_extraction_agent = build_intent_extraction_agent(model)
            # Shared by G4 and G5 slow tiers ("what is this code/job
            # trying to do?").
            code_intent_extraction_agent = build_code_intent_extraction_agent(model)

        capabilities = self._sidecar.build_capabilities(
            quarantine_agent=quarantine_agent,
            intent_extraction_agent=intent_extraction_agent,
            code_intent_extraction_agent=code_intent_extraction_agent,
        )
        self._eval_metrics_capability = EvalMetricsCapability(
            session_id=self.id,
            project_id=str(self.project.id),
            skills_loaded=lambda: list(self.project.skills),
            attribute_skill=self._attribute_skill,
        )
        capabilities.append(self._eval_metrics_capability)
        # Human-in-the-loop approval for `requires_approval=True` tools
        # (PALISADE R6). Inert until such a tool is registered (G5 in
        # Phase 4); resolves via the existing resolve_elicitation surface.
        capabilities.append(
            PalisadeApprovalCapability(request_approval=self._request_tool_approval)
        )
        # A Slack turn's side effects wait for the requester's Confirm, through
        # the approval path above. Inert on every other channel.
        capabilities.append(
            SlackGateCapability(
                channel=lambda: self._cur_channel,
                chat_session_id=lambda: self.session_id,
            )
        )

        agent = Agent(
            model=model,
            toolsets=toolsets,
            end_strategy="exhaustive",
            capabilities=capabilities,
        )

        @agent.system_prompt
        def system_prompt(ctx: RunContext[None]) -> str:
            parts = [BASE_SYSTEM_PROMPT]
            if rule := clusters_rule():
                parts.append(rule)
            profile = research_profile_prompt(self.local)
            if profile:
                parts.append(profile)
            if self.project.system_prompt:
                parts.append("## Project Information")
                parts.append(self.project.system_prompt)

            # TODO Should cache these, but do need them to update when the project is edited
            kb_block = kb_prompt_block(self.project.knowledge_bases)
            parts.append(kb_block)

            skills_block = to_prompt(
                [self.skills_volume_dir / skill for skill in self.project.skills],
                {self.skills_volume_dir: "/mnt/skills"},
            )
            parts.append(skills_block)

            return "\n\n".join([p for p in parts if p])

        @agent.instructions
        def channel_instructions() -> str | None:
            # Instructions, not the system prompt: they are read on every turn
            # and kept out of the history, so they hold for Slack turns only.
            if self._cur_channel != "slack":
                return None
            # Imported here: `slack.credentials` reaches `chat_run`, which imports this.
            from ..slack.credentials import prompt_note

            note = prompt_note()
            return f"{SLACK_INSTRUCTIONS}\n{note}" if note else SLACK_INSTRUCTIONS

        register_campaign_tools(agent, self._campaign_driver_deps())
        register_choice_tool(
            agent, channel=lambda: self._cur_channel, ask=lambda: self._cur_choice_ask
        )

        @agent.tool_plain(metadata=READ_ONLY)
        async def list_my_recent_jobs(
            cluster: str | None = None, limit: int = 10
        ) -> str:
            """
            The HPC jobs this researcher submitted from a chat (here or in Slack),
            newest first: job id, cluster, job folder, when, and what was asked
            for. Use it to resolve "my last job" or "the job I submitted this
            morning" before checking a status, reading logs or cancelling, rather
            than guessing a job id. `cluster` narrows it to one system.
            """
            async with AsyncSession(get_engine()) as session:
                jobs = await recent_jobs(session, cluster=cluster, limit=limit)
                return describe_jobs(jobs)

        @agent.tool_plain(metadata=READ_ONLY)
        async def list_tasks() -> str:
            """
            List this conversation's background tasks (commands started with
            run_bash(background=true), and job watches from watch_hpc_job), each
            with its id, kind, state and runtime. Finished tasks are listed too.
            """
            from ..services import background_tasks

            if self.session_id is None:
                return "No background tasks: this is not a conversation."
            async with background_tasks.session_factory() as session:
                records = await background_tasks.list_for_chat(session, self.session_id)
            if not records:
                return "No background tasks in this conversation."
            return "\n".join(background_tasks.describe(r) for r in records)

        @agent.tool_plain(metadata=READ_ONLY)
        async def watch_hpc_job(
            job_id: str, cluster: Literal["odo", "frontier", "lux", "perlmutter"]
        ) -> str:
            """
            Have VISTA watch a job you submitted with submit_hpc_job, and tell this
            conversation once when it starts running and once when it ends, so you
            need not poll it. Use the job id and cluster submit_hpc_job reported.
            Report every final state to the researcher, a failure as much as a success.
            """
            from ..services import background_tasks

            if self.session_id is None:
                return "Refused: a watch needs a conversation to report back to."
            try:
                async with background_tasks.session_factory() as session:
                    record = await background_tasks.create_watch(
                        session,
                        chat_session_id=self.session_id,
                        project_id=self.project.id,
                        job_id=job_id,
                        cluster=cluster,
                    )
            except background_tasks.TaskRefused as refused:
                return f"Refused: {refused}"
            background_tasks.background_task_registry.watch_job(
                record, read=background_tasks.shared_state_reader()
            )
            return background_tasks.watch_started_message(record)

        @agent.tool_plain
        async def stop_task(task_id: str) -> str:
            """
            Stop one of this conversation's background tasks by its id (such as
            bg-3 or watch-2). A command is ended with everything it started; a
            watch stops watching, and its job is left as it is.
            """
            from ..services import background_tasks

            if self.session_id is None:
                return "No background tasks: this is not a conversation."
            async with background_tasks.session_factory() as session:
                record = await background_tasks.find(session, self.session_id, task_id)
            if record is None:
                return f"No background task {task_id!r} in this conversation."
            if record.state in background_tasks.ENDED_STATES:
                return f"{record.label} has already ended ({record.state})."
            ended = await background_tasks.background_task_registry.stop(record.id)
            state = ended.state if ended else "unknown"
            return f"{record.label} is {state}."

        @agent.tool_plain
        async def fetch_repository(url: str, ref: str | None = None) -> str:
            """
            Download a github.com or gitlab.com repository (or a folder in it) into
            /mnt/data/work/<name>/ for you to read, pinned to the commit `ref` (or
            the default branch, or the branch or tag in a `/tree/<ref>` URL) points
            at now. Use this instead of fetching code from the sandbox, which has no
            credentials and may not trust the network's proxy. Returns the folder
            and its SOURCE.json record (clone URL, commit, whether it is private).
            """
            # The Settings token for this host, read from the row now: it is not
            # on `self.local`, so a token changed in Settings applies at once.
            async with AsyncSession(get_engine()) as session:
                token = await settings_repo_token(session, url)
            try:
                record = await asyncio.to_thread(
                    source_fetch.fetch_repository,
                    url,
                    self.output_dir.parent / "work",
                    ref=ref,
                    token=token.value if token else None,
                )
            except source_fetch.SourceFetchError as e:
                raise ModelRetry(str(e)) from e
            folder = self.output_dir.parent / "work" / record["folder"]
            _make_readable_by_others(folder)
            return (
                f"Fetched into /mnt/data/work/{record['folder']}/ "
                f"({record['files']} files).\n"
                f"SOURCE.json: {json.dumps(record)}"
            )

        @agent.tool_plain
        async def fetch_kb_file(kb_slug: str, filename: str) -> str:
            """
            Copy a file from one of this project's knowledge bases into the sandbox, so
            you can read or compute on it with run_bash. Use it after `rag_search`
            returns a hit from a CSV, TSV, TXT, MD (or PDF) file that you need in full;
            the hit names the `kb_slug` and `filename`. The whole file is copied, even
            if only part of it was indexed. Returns the sandbox path
            (/mnt/data/work/kb/<kb_slug>/<filename>) and the size in bytes.

            Args:
                kb_slug: Slug of an attached knowledge base.
                filename: The file's name in that knowledge base, as shown in the hit.
            """
            work = self.output_dir.parent / "work"
            async with AsyncSession(get_engine()) as session:
                owner = await session.get(UserTable, self.owner_id)
                if owner is None:
                    raise ModelRetry("This project has no owner to fetch for.")
                dest, size = await copy_kb_file(
                    session,
                    attached=self.project.knowledge_bases,
                    kb_slug=kb_slug,
                    filename=filename,
                    work_dir=work,
                    user=owner,
                )
            _make_readable_by_others(work / "kb")
            rel = dest.relative_to(work).as_posix()
            return (
                f"Copied to /mnt/data/work/{rel} ({size} bytes). "
                "For a table, read it with pandas or csv in run_bash."
            )

        return agent

    def _campaign_driver_deps(self) -> CampaignDriverDeps:
        """Deps for the campaign tools, bound to this agent's project + per-run hooks."""

        def emit_progress(message: str) -> None:
            cb = self._cur_progress_emitter
            if cb is not None:
                cb(message)

        # What this agent resolved is recorded on the runs it starts. A run's
        # planner is rebuilt on the run's own model, the same way the monitor
        # rebuilds it (`campaign_model_for`), not on this agent's: the chat may
        # have moved to another model since the campaign launched.
        target = resolve_inference_target(self.local, self.model_override)

        return CampaignDriverDeps(
            project_id=self.project.id,
            session_id=self.session_id,
            get_session=lambda: self._cur_db_session,
            get_planner=lambda session, run: self._build_campaign_planner_for_run(
                session, run, model=campaign_model_for(self.local, run)
            ),
            emit_progress=emit_progress,
            model=target.model,
            provider=target.provider,
            owner_id=self.owner_id,
        )

    async def _build_campaign_planner_for_run(
        self, session: AsyncSession, run: Any, *, model: Model | None = None
    ) -> CampaignPlanner:
        """Build the planner for a campaign run: its manifest + subagents over this agent's MCP server."""
        project_paths = {
            "skills_dir": str(self.skills_volume_dir),
            "output_dir": str(self.output_dir),
            "uploads_dir": str(self.uploads_dir),
        }
        invoke = build_invoke(
            self._mcp_servers[0].direct_call_tool,
            local=self.local,
            project_paths=project_paths,
        )
        manifest = load_manifest(self.skills_volume_dir / run.planner_skill)
        subagents = build_subagents(
            manifest,
            hpc=McpHpcTools(invoke),
            skills_dir=self.skills_volume_dir,
            model=model,
        )
        return CampaignPlanner(manifest=manifest, subagents=subagents)

    def _tool_allowed(self, name: str) -> bool:
        """
        Check if a tool should be included in the project or not.

        Match `name` against a list of fnmatch-style patterns in project.tools. Entries beginning
        with `!` are deny patterns; everything else is an allow pattern. A tool is allowed iff at
        least one allow pattern matches and no deny pattern matches. If there are no allow_patterns,
        assume allow "*".
        """
        if name in HIDDEN_TOOLS:
            return False
        patterns = list(self.project.tools)
        if not self.project.knowledge_bases and "!rag_search" not in patterns:
            patterns.append("!rag_search")
        return tool_allowed(name, patterns)

    async def list_tools(self) -> list[mcp.types.Tool]:
        """
        List MCP tools available to this project across all attached MCP servers.

        The list is filtered by the project's `tools` allow/deny patterns (the same
        filter applied to the agent's toolsets), so callers see exactly the set the
        agent itself can invoke.
        """
        tools: list[mcp.types.Tool] = []
        for server in self._mcp_servers:
            for tool in await server.list_tools():
                if self._tool_allowed(tool.name):
                    tools.append(tool)
        return tools

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> mcp.types.CallToolResult:
        """
        Call an MCP tool by name, searching across all attached MCP servers.

        Honors the project's `tools` filter. Used by the `/mcp/call` API for
        user-triggered calls (and by the loadgen, M6). Carries the same
        `vista` metadata the agent dispatcher injects, so HPC credentials and
        metrics correlation reach the server; returns a `CallToolResult`
        envelope (`isError=True` on tool failure rather than raising).

        Bypasses the agent's capability hooks (PALISADE) by design — these
        are explicit user actions, not model-driven tool calls.
        """
        if not self._tool_allowed(name):
            raise KeyError(f"Tool {name!r} not found on any MCP server")
        metadata = self._build_vista_metadata(name)
        for server in self._mcp_servers:
            tools = await server.list_tools()
            if any(t.name == name for t in tools):
                return await server._get_client().call_tool(
                    name, arguments, meta=metadata
                )
        raise KeyError(f"Tool {name!r} not found on any MCP server")

    HPC_USER_FIELDS = (
        "odo_s3m_token", "frontier_s3m_token", "lux_s3m_token", "nersc_iri_token",
        "nersc_account", "nersc_remote_dir", "odo_remote_dir", "frontier_remote_dir",
        "lux_remote_dir", "odo_globus_token", "frontier_globus_token", "globus_token",
        "odo_globus_https_token", "frontier_globus_https_token", "globus_https_token",
    )  # fmt: skip
    """ The only settings fields the MCP server's `UserConfig` reads; nothing else is sent. """

    def _hpc_user_fields(self) -> dict[str, Any]:
        """The owner's HPC credentials and paths, not a settings dump."""
        data = self.local.model_dump(mode="json")
        out = {k: data[k] for k in self.HPC_USER_FIELDS if k in data}
        out["id"] = self.owner_id if self.owner_id != LOCAL_USER_ID else data.get("id")
        return out

    def _build_vista_metadata(self, name: str) -> dict[str, Any]:
        """
        Build the `vista` MCP request metadata for a tool call: project
        sandbox paths always, the HPC credentials from Settings for HPC tools, and
        (when metrics are on) the run/session correlation ids the server-side
        probes join against (M3).

        TODO Temporary scaffolding for getting HPC credentials to the
        MCP server via MCP metadata. Later we'll launch isolated, per-project
        MCP server instances configured with the right env vars/headers, and
        move project_paths off metadata too.
        """
        project_name = quote(self.project.name, safe="")
        metadata: dict[str, Any] = {
            "vista": {
                "user_id": self.owner_id,
                "project_paths": {
                    "skills_dir": str(self.skills_volume_dir),
                    "output_dir": str(self.output_dir),
                    "uploads_dir": str(self.uploads_dir),
                },
                # `display_file` turns a path inside the sandbox into something
                # the browser can fetch. Without this map it has nothing to
                # resolve against and refuses every path, which is why a plot
                # the agent had just written could not be shown.
                #
                # These are the UI's own file routes, not the backend's: the
                # browser only ever talks to the Next app, which proxies
                # through to `/projects/{name}/{kind}/{path}`. The `{path}`
                # placeholder is filled in by the MCP server.
                "uri_map": {
                    "file:///mnt/data/output/{path}": (
                        f"/api/files/outputs/{{path}}?project_name={project_name}"
                    ),
                    "file:///mnt/data/uploads/{path}": (
                        f"/api/files/uploads/{{path}}?project_name={project_name}"
                    ),
                },
            },
        }
        HPC_TOOLS = {
            "submit_hpc_job",
            "get_hpc_job_status",
            "read_hpc_job_state",
            "get_hpc_job_outputs",
            "cancel_hpc_job",
            "get_hpc_queue_status",
            "preview_hpc_job",
            "hpc_list_files",
            "hpc_download_files",
            "hpc_upload_files",
        }
        if name in HPC_TOOLS:
            if (allowed := restricted_clusters()) is not None:
                metadata["vista"]["allowed_clusters"] = allowed
            # Still `user` on the wire: the MCP server's `VistaMeta` reads it.
            metadata["vista"]["user"] = self._hpc_user_fields()
        if get_recorder().enabled:
            metadata["vista"]["metrics"] = {
                "run_id": run_id_var.get(),
                "session_id": self.id,
            }
        return metadata

    async def __aenter__(self):
        await self._setup_volumes()
        # The dev server first, so a sandbox that cannot start is named as such (design D10).
        await enter_dev_server(self._dev_mcp_server)
        try:
            await self.agent.__aenter__()
        except BaseException:
            await self._dev_mcp_server.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *exc):
        # Flush/stop the PALISADE provenance sink (e.g. the Flowcept
        # broker controller) before tearing down the agent. Best-effort:
        # provenance teardown must never mask the agent's own exit.
        try:
            self._sidecar.provenance.close()
        except Exception:  # noqa: BLE001 - teardown must not raise
            logging.getLogger(__name__).warning(
                "PALISADE: provenance.close() failed", exc_info=True
            )
        try:
            await self.agent.__aexit__(*exc)
        finally:
            await self._dev_mcp_server.__aexit__(None, None, None)

    async def _setup_volumes(self) -> None:
        """
        Prepare the sandbox volumes. Note that volumes persist across reboots and ProjectAgent
        evictions.
        """
        self.volume_root.mkdir(parents=True, exist_ok=True)

        # Set up skill volume
        async with AsyncSession(get_engine()) as session:
            rows = (
                await session.exec(
                    select(SkillTable)
                    .where(
                        col(SkillTable.name).in_(self.project.skills),
                        or_(
                            col(SkillTable.user_id) == self.owner_id,
                            col(SkillTable.user_id).is_(None),
                        ),
                    )
                    # Global first, so the owner's own skill of a name wins below.
                    .order_by(col(SkillTable.user_id).is_(None).desc())
                )
            ).all()
        skill_dirs = {row.name: settings.data_dir / row.path for row in rows}
        self._skill_allowed_tools = {
            row.name: row.allowed_tools for row in rows if row.allowed_tools
        }

        stage_skills(self.skills_volume_dir, self.project.skills, skill_dirs)

    def _attribute_skill(self, tool_name: str, args_blob: str | None) -> str | None:
        """
        Best-effort tool-call -> skill attribution (M11, powers E14). A call
        belongs to a loaded skill when the call references the skill's files
        in the sandbox (`/mnt/skills/<name>/...` — scripts invoked, SKILL.md
        read), or when exactly one loaded skill declares the tool in its
        `allowed_tools` patterns. Ambiguous calls stay unattributed: E14's
        definition of "use" is deliberately conservative.
        """
        if args_blob:
            for name in self.project.skills:
                if f"/mnt/skills/{name}" in args_blob:
                    return name
        matches = [
            name
            for name, patterns in self._skill_allowed_tools.items()
            if tool_allowed(tool_name, patterns.replace(",", " ").split())
        ]
        return matches[0] if len(matches) == 1 else None

    def _make_mcp_process_tool_call(self):
        async def process_tool_call(
            ctx: RunContext[Any],
            call_tool: CallToolFunc,
            name: str,
            tool_args: dict[str, Any],
        ) -> ToolResult:
            # PALISADE no longer mediates here: gate enforcement runs
            # via the Agent's capability hooks (Phase 3.5). This callback
            # injects the per-call MCP metadata (credentials + metrics
            # correlation), built by the shared helper, and hands a
            # background `run_bash` to the background-task service.
            metadata = self._build_vista_metadata(name)
            if name == "run_bash" and tool_args.get("background"):
                return await self._run_in_background(call_tool, tool_args, metadata)
            return await call_tool(name, tool_args, metadata=metadata)

        return process_tool_call

    async def _run_in_background(
        self,
        call_tool: CallToolFunc,
        tool_args: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        """
        Start a background `run_bash` (openspec change background-tasks, Decision 5):
        check the limits and record it, start it in the sandbox with the record's id
        and log path, and set a watcher on it. A refusal is the tool's answer, for
        the agent to act on.
        """
        from ..services import background_tasks

        try:
            start = await background_tasks.start_command(
                chat_session_id=self.session_id,
                project_id=self.project.id,
                tool_args=tool_args,
            )
        except background_tasks.TaskRefused as refused:
            return f"Refused: {refused}"
        try:
            await call_tool("run_bash", start.args, metadata=metadata)
        except BaseException:
            await background_tasks.record_end(start.record.id, "interrupted")
            raise
        await background_tasks.background_task_registry.watch_command(
            start.record,
            call=self.call_sandbox_tool,
            volume_root=self.volume_root,
            hold=background_tasks.holding(self),
        )
        return background_tasks.started_message(start.record)

    async def call_sandbox_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """
        Call one of the dev MCP server's hidden task tools (`wait_task`,
        `signal_task`) outside any run, for the background-task watcher. Returns
        the tool's structured result.
        """
        if name not in HIDDEN_SANDBOX_TOOLS:
            raise KeyError(f"{name!r} is not a sandbox task tool")
        return await self._dev_mcp_server.direct_call_tool(name, arguments)

    def _make_mcp_elicitation_callback(
        self, stream_merger: StreamMerger[ProjectAgentStreamEvent]
    ):
        async def elicitation_callback(
            context: mcp.shared.context.RequestContext[
                mcp.client.session.ClientSession, Any, Any
            ],
            params: mcp.types.ElicitRequestParams,
        ) -> mcp.types.ElicitResult | mcp.types.ErrorData:
            if self._cur_channel == "slack" and not (
                isinstance(params, mcp.types.ElicitRequestFormParams)
                and choice_of(params.requestedSchema) is not None
            ):
                # Other forms ask for logins and secrets, and a URL needs a
                # browser: neither goes through Slack. A choice among fixed
                # answers (a transfer's Approve/Decline) is shown as buttons.
                return mcp.types.ElicitResult(action="decline")
            if isinstance(params, mcp.types.ElicitRequestFormParams):
                event = McpFormElicitationEvent(
                    elicitation_id=str(uuid.uuid4()),
                    message=params.message,
                    requested_schema=params.requestedSchema,
                )
            elif isinstance(params, mcp.types.ElicitRequestURLParams):
                event = McpUrlElicitationEvent(
                    # TODO probably shouldn't assume the sent elicitationId is globally unique
                    elicitation_id=params.elicitationId,
                    url=params.url,
                    message=params.message,
                )
            else:
                return mcp.types.ElicitResult(action="cancel")

            # URL-mode ids come from the upstream server; refuse a duplicate sent by the MCP server
            if event.elicitation_id in self._elicitations:
                return mcp.types.ElicitResult(action="cancel")

            future: asyncio.Future[mcp.types.ElicitResult] = (
                asyncio.get_running_loop().create_future()
            )
            self._elicitations[event.elicitation_id] = future
            try:
                stream_merger.send(event)
            except StreamClosedError:
                # Merger already closed, the run finished before this notification.
                return mcp.types.ElicitResult(action="cancel")
            self._eval_metrics_capability.note_human_intervention()

            # No timeout: the researcher may be on another page for hours. The
            # wait ends when they answer, or when Stop cancels this task.
            try:
                return await future
            finally:
                self._elicitations.pop(event.elicitation_id, None)

        return elicitation_callback

    async def _request_tool_approval(
        self, *, tool_name: str, tool_call_id: str, args: Any
    ) -> ApprovalOutcome:
        """
        Ask the user to approve a high-stakes (`requires_approval`) tool
        call. Called by `PalisadeApprovalCapability`.

        Routes through the current run's approval emitter (set in
        `run_stream` when elicitation is enabled). When no approval
        channel is active (e.g. `enable_elicitation=False`), fails closed
        with a deny.
        """
        emit = self._cur_approval_emit
        if emit is None:
            return ApprovalOutcome(
                approved=False,
                message=(
                    f"Tool {tool_name!r} requires approval but no approval "
                    f"channel is active for this run."
                ),
            )
        return await emit(tool_name=tool_name, tool_call_id=tool_call_id, args=args)

    def _make_approval_emitter(
        self, stream_merger: StreamMerger[ProjectAgentStreamEvent]
    ) -> Callable[..., Awaitable[ApprovalOutcome]]:
        async def request_approval(
            *, tool_name: str, tool_call_id: str, args: Any
        ) -> ApprovalOutcome:
            # Reuse the elicitation Future registry + resolve_elicitation
            # surface so the frontend's existing approve/deny flow applies.
            if tool_call_id in self._elicitations:
                return ApprovalOutcome(approved=False, message="Duplicate approval id.")

            # PALISADE gate decision metadata for the approval UI (e.g.
            # G5's fast-tier summary), stashed on the sidecar by the gate
            # capability that deferred this call.
            decision_metadata = self._sidecar.pending_approval_metadata.get(
                tool_call_id
            )
            event = McpToolApprovalEvent(
                elicitation_id=tool_call_id,
                tool_name=tool_name,
                message=f"Approve call to {tool_name!r}?",
                args=args_dict(args),
                decision_metadata=decision_metadata,
            )
            future: asyncio.Future[mcp.types.ElicitResult] = (
                asyncio.get_running_loop().create_future()
            )
            self._elicitations[tool_call_id] = future
            try:
                stream_merger.send(event)
            except StreamClosedError:
                self._elicitations.pop(tool_call_id, None)
                self._sidecar.note_approval_outcome(tool_call_id, approved=False)
                return ApprovalOutcome(
                    approved=False, message="Run finished before approval."
                )
            self._eval_metrics_capability.note_human_intervention()

            # No timeout, as for elicitations: it waits for an answer or a Stop.
            try:
                result = await future
            except asyncio.CancelledError:
                self._sidecar.note_approval_outcome(tool_call_id, approved=False)
                raise
            finally:
                self._elicitations.pop(tool_call_id, None)

            approved = result.action == "accept"
            # Record the outcome: clears the pending metadata and, on a
            # decline of a G5-gated call, marks the sticky-on-decline.
            self._sidecar.note_approval_outcome(tool_call_id, approved=approved)
            if approved:
                override = result.content if isinstance(result.content, dict) else None
                return ApprovalOutcome(approved=True, override_args=override)
            return ApprovalOutcome(
                approved=False, message=f"Tool call {result.action} by user."
            )

        return request_approval

    def _make_choice_ask(
        self, stream_merger: StreamMerger[ProjectAgentStreamEvent]
    ) -> Callable[[str, list[str]], Awaitable[str | None]]:
        async def ask(question: str, options: list[str]) -> str | None:
            # A form with one enum field, which Slack shows as buttons.
            event = McpFormElicitationEvent(
                elicitation_id=str(uuid.uuid4()),
                message=question,
                requested_schema=choice_schema(options),  # type: ignore[arg-type]
            )
            future: asyncio.Future[mcp.types.ElicitResult] = (
                asyncio.get_running_loop().create_future()
            )
            self._elicitations[event.elicitation_id] = future
            try:
                stream_merger.send(event)
            except StreamClosedError:
                self._elicitations.pop(event.elicitation_id, None)
                return None
            try:
                result = await future
            finally:
                self._elicitations.pop(event.elicitation_id, None)
            chosen = (result.content or {}).get("choice")
            if result.action != "accept" or chosen not in options:
                return None
            return chosen

        return ask

    async def run(
        self,
        user_prompt: str,
        message_history: list[ModelMessage] | None = None,
    ) -> ProjectAgentResult:
        """
        Run the agent for a single agent "turn".
        """

        async for event in self.run_stream(
            user_prompt=user_prompt,
            message_history=message_history,
            enable_elicitation=False,
        ):
            if isinstance(event, ProjectAgentResultEvent):
                return event.result
        raise RuntimeError("Agent didn't emit a result")  # Should be unreachable

    def run_stream(
        self,
        user_prompt: str,
        message_history: list[ModelMessage] | None = None,
        enable_elicitation: bool = False,
        db_session: AsyncSession | None = None,
        capture: RunCapture | None = None,
        channel: Channel = "app",
        capabilities: Sequence[AbstractCapability[Any]] | None = None,
    ) -> AsyncIterator[ProjectAgentStreamEvent]:
        """
        Run the agent and return a stream of events.

        Yields all events from Pydantic, see `pydantic_ai.messages.AgentStreamEvent` and
        https://pydantic.dev/docs/ai/core-concepts/agent/#running-agents for more info.

        Also adds LogEvents of our own, that contains log lines from the agent and MCP server.

        Pass enable_elicitation to support MCP elicitation. When enabled, it will yield an McpElicitation
        event when elicitation is requested. You should call agent.resolve_elicitation with the result.

        Pass db_session to enable campaign mode: the campaign tools persist through this session and
        their progress streams into this run's events. Without it, the campaign tools are unavailable.

        Pass capture to read the turn's messages after it is cancelled or fails (see `RunCapture`).

        Pass channel for a turn started from somewhere other than the in-app chat; it holds for
        this run only.

        Pass capabilities to add PydanticAI capabilities to this turn only, such as the inbox's
        `InboxDelivery`, which hands queued items to the agent between its steps.

        Raises:
            MissingInferenceCredential: if no inference credential is
                configured. Raised here rather than at agent construction so
                the features that share this pooled agent but never reach the
                model -- listing uploads, listing MCP tools -- keep working on
                an install where nothing is configured yet. This method is a
                plain method returning an iterator, not an async generator, so
                the raise happens on the call and not on first iteration.
        """
        # `self.local` is the snapshot taken when this agent was pooled. It
        # stays current because `services.local_settings.update` evicts every
        # agent after each commit, which is also what lets a key pasted into
        # the settings modal take effect without a restart.
        require_inference_credential(self.local, self.model_override)

        usage_limits = UsageLimits(**(self.project.usage_limits or {}))

        # Merge the agent's own event stream with our own MCP Server log notifications
        merger = StreamMerger[ProjectAgentStreamEvent]()
        logs: list[LogEntry] = []

        def log(level: str, area: str, message: str):
            logs.append(LogEntry(level=level, area=area, message=message))
            return LogEvent(level=level, area=area, message=message)

        async def log_handler(params: mcp.types.LoggingMessageNotificationParams):
            try:
                merger.send(
                    log(
                        str(params.level).upper(),
                        "MCP Server",
                        json_dump_if(params.data),
                    )
                )
            except StreamClosedError:
                pass  # Merger already closed, the run finished before this notification.

        # Campaign progress -> synthetic text parts in this run's stream.
        synthetic_index = [10_000]

        def progress(text: str) -> None:
            try:
                idx = synthetic_index[0]
                synthetic_index[0] += 1
                part = TextPart(content=text)
                merger.send(PartStartEvent(index=idx, part=part))
                merger.send(PartEndEvent(index=idx, part=part))
            except StreamClosedError:
                pass

        async def agent_stream() -> AsyncIterator[ProjectAgentStreamEvent]:
            async with self._run_lock:
                self._cur_mcp_elicitation_callback = (
                    self._make_mcp_elicitation_callback(merger)
                    if enable_elicitation
                    else None
                )
                self._cur_mcp_process_tool_call = self._make_mcp_process_tool_call()
                self._cur_mcp_log_handler = log_handler
                self._cur_approval_emit = (
                    self._make_approval_emitter(merger) if enable_elicitation else None
                )
                self._cur_db_session = db_session
                self._cur_progress_emitter = progress
                self._cur_channel = channel
                self._cur_choice_ask = (
                    self._make_choice_ask(merger) if enable_elicitation else None
                )
                try:
                    # SEV1 termination (PALISADE incident playbook): once
                    # the trust scorer is terminated, refuse every request
                    # without invoking the model -- gate-agnostic, so the
                    # session stays dead even if G1 is disabled.
                    if self._sidecar.trust_scorer.terminated:
                        yield log(
                            "ERROR",
                            "PALISADE",
                            "Session terminated by a prior SEV1 incident; refusing request.",
                        )
                        yield ProjectAgentResultEvent(
                            result=ProjectAgentResult(
                                new_messages=[],
                                usage=RunUsage(),
                                logs=list(logs),
                            )
                        )
                        return

                    # Clear the G6 egress-findings buffer so this turn's warning
                    # blurb reflects only this response's egress checks.
                    self._sidecar.reset_egress_findings()

                    yield log(
                        "INFO",
                        "Agent",
                        "\n".join(
                            [
                                "New request:",
                                f"    project: {self.project.name}",
                                f"    userMessage: {json.dumps(user_prompt[:200])}",
                                f"    historyTurns: {len(message_history or [])}",
                            ]
                        ),
                    )

                    # G1 early-rejection runs via the capability's
                    # before_run hook and raises PalisadeDeny (caught
                    # below) before any model request.
                    async def model_events() -> AsyncGenerator[Any, None]:
                        with capture_run_messages() as captured:
                            if capture is not None:
                                capture.messages = captured
                            async for model_event in self.agent.run_stream_events(
                                user_prompt,
                                message_history=message_history,
                                usage_limits=usage_limits,
                                capabilities=capabilities,
                            ):
                                yield model_event

                    # aclosing: the loop below breaks at the result, and the
                    # capture context must exit here, in this task.
                    async with aclosing(model_events()) as model_stream:
                        async for event in model_stream:
                            if isinstance(event, AgentRunResultEvent):
                                yield log("INFO", "Agent", "Turn completed")
                                # Drain any G6 egress findings recorded during
                                # this run; the UI renders them as warning blurbs
                                # following the answer.
                                result = ProjectAgentResult(
                                    new_messages=event.result.new_messages(),
                                    usage=event.result.usage(),
                                    logs=list(logs),
                                    egress_warnings=[
                                        EgressWarning(**w)
                                        for w in self._sidecar.egress_findings
                                    ],
                                )
                                yield ProjectAgentResultEvent(result=result)
                                break  # Ignore any further log events
                            else:
                                # Add some logging
                                if isinstance(event, FunctionToolCallEvent):
                                    yield log(
                                        "INFO",
                                        f"Tool:{event.part.tool_name}",
                                        message=f"Called {event.part.tool_name} args: {json_dump_if(event.part.args)}",
                                    )
                                elif isinstance(event, FunctionToolResultEvent):
                                    if isinstance(event.part, RetryPromptPart):
                                        yield log(
                                            "WARNING",
                                            f"Tool:{event.part.tool_name}",
                                            f"Tool {event.part.tool_name} failed",
                                        )
                                    else:
                                        yield log(
                                            "INFO",
                                            f"Tool:{event.part.tool_name}",
                                            f"Tool {event.part.tool_name} completed",
                                        )

                                yield event
                except PalisadeDeny as deny:
                    yield log("WARNING", "PALISADE:G1", deny.decision.reason)
                    yield ProjectAgentResultEvent(
                        result=ProjectAgentResult(
                            new_messages=[],
                            usage=RunUsage(),
                            logs=list(logs),
                        )
                    )
                    return
                except ModelHTTPError as exc:
                    # A rejected credential is the same reportable condition as
                    # an absent one -- a typo'd key is the likeliest first-run
                    # failure -- but it can only be discovered by asking the
                    # provider, which happens after the response has started.
                    # Raised as a named condition, which fails the turn with
                    # its message as the reason. Anything else propagates
                    # as it is: an outage or a bad request is not a
                    # configuration problem and must not be described as one.
                    if exc.status_code not in (401, 403):
                        raise
                    raise RejectedInferenceCredential(exc.model_name) from exc
                finally:
                    self._cur_mcp_elicitation_callback = None
                    self._cur_mcp_process_tool_call = None
                    self._cur_mcp_log_handler = None
                    self._cur_approval_emit = None
                    self._cur_db_session = None
                    self._cur_progress_emitter = None
                    self._cur_channel = "app"
                    self._cur_choice_ask = None

        merger.add_stream(agent_stream())
        return aiter(merger)

    def resolve_elicitation(
        self,
        elicitation_id: str,
        action: Literal["accept", "decline", "cancel"],
        content: dict[str, Any] | None = None,
    ):
        """Resolve the elicitation request with a value"""
        future: asyncio.Future | None = self._elicitations.pop(elicitation_id, None)
        if future is None or future.done():
            raise KeyError(
                f"Elicitation {elicitation_id} not found or already resolved"
            )
        future.set_result(
            mcp.types.ElicitResult(
                action=action,
                content=content if action == "accept" else None,
            )
        )

    def cancel_elicitations(self):
        """Cancel all outstanding elicitation requests"""
        for future in self._elicitations.values():
            if not future.done():
                future.set_result(mcp.types.ElicitResult(action="cancel"))
        self._elicitations.clear()
