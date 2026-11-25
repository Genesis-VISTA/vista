"""
Skills service.
"""

# TODO: scope skills to a project; they are global entities for now.
import asyncio
import logging
import re
import shutil
import tempfile
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, ValidationError
from pydantic_ai.messages import ModelMessage
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from ..agents.skill_authoring import SkillDraft, generate_skill_draft
from ..agents.skill_import import (
    SkillImportError,
    import_skill_from_dir,
    import_skill_from_files,
    plain_files,
    read_plain_file,
)
from ..agents import skill_repo
from ..agents.skill_repo import (
    RepoSkill,
    SkillRepoAuthError,
    SkillRepoError,
    SkillRepoUnreachableError,
)
from ..agents.skills import (
    ParseError,
    Skill,
    SkillError,
    find_skill_md,
    parse_skill,
    read_skill,
    skill_hpc_jobs,
    skill_to_markdown,
    write_skill,
)
from ..config import settings
from ..db.ownership import visible, uid
from ..db.schemas import (
    LocalSettingsPublic,
    ProjectTable,
    SkillTable,
    SkillUpdate,
    UserTable,
)
from ..utils.misc import now_iso
from . import chat_session as chat_session_service
from ._helpers import new_storage_path
from .repo_tokens import settings_repo_token
from .teams import current_url, require_skill_usable, set_team, team_for_new


logger = logging.getLogger(__name__)


def build_skill_row(
    skill: Skill,
    *,
    path: str,
    repo_url: str | None,
    now: str,
    bundled: bool = False,
    user: UserTable | None = None,
) -> SkillTable:
    """
    Build a SkillTable row, mirroring spec metadata from the parsed skill. A
    new skill is `modified`, all of it being local, unless it is bundled.
    `user` owns it; a bundled skill has none, so it belongs to nobody.
    """
    return SkillTable(
        user_id=uid(user) if user is not None else None,
        name=skill.name,
        path=path,
        description=skill.description,
        license=skill.license,
        compatibility=skill.compatibility,
        allowed_tools=skill.allowed_tools,
        skill_metadata=skill.metadata,
        repo_url=repo_url,
        bundled=bundled,
        modified=not bundled,
        created_at=now,
        updated_at=now,
    )


def mirror_spec(row: SkillTable, skill: Skill) -> None:
    """Copy the spec metadata of a parsed SKILL.md onto its row."""
    row.description = skill.description
    row.license = skill.license
    row.compatibility = skill.compatibility
    row.allowed_tools = skill.allowed_tools
    row.skill_metadata = skill.metadata


async def list_skills(session: AsyncSession, user: UserTable) -> list[SkillTable]:
    """
    `user`'s skills and the global (bundled) ones, their own copy of a global
    one (see `copy_on_write`) standing in for it.
    """
    rows = (await session.exec(visible(select(SkillTable), user))).all()
    mine = {r.name for r in rows if r.user_id is not None}
    return [r for r in rows if r.user_id is not None or r.name not in mine]


async def get_skill_optional(
    session: AsyncSession, name: str, user: UserTable
) -> SkillTable | None:
    """
    The skill `user` means by `name`: their own, else a global (bundled) one.
    Another user's is not found.
    """
    stmt = visible(select(SkillTable).where(SkillTable.name == name), user)
    # Their own first: a NULL `user_id` sorts last.
    stmt = stmt.order_by(col(SkillTable.user_id).is_(None))
    return (await session.exec(stmt)).first()


async def get_skill(session: AsyncSession, name: str, user: UserTable) -> SkillTable:
    skill = await get_skill_optional(session, name, user)
    if skill is None:
        raise HTTPException(status_code=404, detail=f"Skill not found: {name}")
    return skill


async def get_skill_detail(
    session: AsyncSession, name: str, user: UserTable
) -> tuple[SkillTable, str]:
    """Return the row plus its SKILL.md body (read from disk)."""
    skill = await get_skill(session, name, user)
    return skill, read_skill(settings.data_dir / skill.path).body


def load_into(
    session: AsyncSession, project: ProjectTable, skill: SkillTable, url: str | None
) -> None:
    """
    Add `skill` to `project.skills` in the pending transaction, and rebuild
    the project's agents once it commits, so their next turn sees the skill.
    Refuses (400) a skill of another team on `url`, the server in effect
    (`teams.require_skill_usable`).
    """
    # Imported here: `project_agent` reaches `db.seed`, which imports this module.
    from .project_agent import invalidate_agents

    require_skill_usable(project, skill, url)
    name = skill.name
    if name in project.skills:
        return
    project.skills = [
        *project.skills,
        name,
    ]  # a new list, so the JSON column is marked dirty
    project.modified = True
    session.add(project)
    invalidate_agents(session, project_id=project.id)


async def invalidate_loading_projects(
    session: AsyncSession, name: str, owner_id: str | None
) -> None:
    """
    Rebuild, once the transaction commits, the agents of every project of
    `owner_id` that loads skill `name`: their skills volume holds its old files.
    """
    from .project_agent import invalidate_agents

    stmt = select(ProjectTable).where(col(ProjectTable.user_id) == owner_id)
    for loaded in (await session.exec(stmt)).all():
        if name in loaded.skills:
            invalidate_agents(session, project_id=loaded.id)


def is_name_clash(error: IntegrityError) -> bool:
    """Whether a failed commit broke the unique skill name, and nothing else."""
    message = str(error.orig)
    return "skill.name" in message or "uq_skill_name" in message


def name_in_use(name: str) -> HTTPException:
    return HTTPException(status_code=409, detail=f"Name already in use: {name}")


async def commit_skill_files(
    session: AsyncSession,
    row: SkillTable,
    *,
    old_path: str | None = None,
    project: ProjectTable | None = None,
) -> None:
    """
    Commit `row`, whose files are already in their own new folder (`row.path`),
    loading it into `project` in the same commit.

    `old_path` is the folder a kept row's files were in: the projects that load
    the skill are rebuilt, and the old folder is removed once the commit lands.
    A failed commit removes the new folder instead (it belongs to this row
    alone) and re-raises; a caller tells a name clash apart with
    `is_name_clash`.
    """
    new_path = row.path
    if old_path is not None:
        # Asked before the row is added: the query would flush it, outside the
        # cleanup below.
        await invalidate_loading_projects(session, row.name, row.user_id)
    url = await current_url(session) if project is not None else None
    session.add(row)
    try:
        if project is not None:
            load_into(session, project, row, url)
        await session.commit()
    except Exception:
        await session.rollback()
        await asyncio.to_thread(
            shutil.rmtree, settings.data_dir / new_path, ignore_errors=True
        )
        raise
    if old_path is not None:
        await asyncio.to_thread(
            shutil.rmtree, settings.data_dir / old_path, ignore_errors=True
        )
    await session.refresh(row)
    if project is not None:
        await session.refresh(project)


def replace_files(row: SkillTable, skill: Skill, path: str) -> str:
    """
    Point a kept row at a new folder of files (`path`) holding `skill`, marking
    it modified, and return the folder it had. Commit it with
    `commit_skill_files`.
    """
    old_path = row.path
    row.path = path
    mirror_spec(row, skill)
    row.modified = True
    row.updated_at = now_iso()
    return old_path


async def _insert_skill_row(
    session: AsyncSession, row: SkillTable, project: ProjectTable | None = None
) -> None:
    """Commit a freshly built skill row (see `commit_skill_files`); a taken name is 409."""
    name = row.name
    try:
        await commit_skill_files(session, row, project=project)
    except IntegrityError as e:
        if is_name_clash(e):
            raise name_in_use(name) from e
        raise


async def create_skill(
    session: AsyncSession,
    *,
    spec: Skill,
    user: UserTable,
    project: ProjectTable | None = None,
) -> SkillTable:
    """
    Create a skill from a structured `spec` (the server generates the SKILL.md
    frontmatter from its fields). `spec.body` is markdown only. Given a
    `project`, the skill is loaded into it.
    """
    if await get_skill_optional(session, spec.name, user) is not None:
        raise name_in_use(spec.name)

    path = new_storage_path()
    skill = write_skill(settings.data_dir / path, spec)
    row = build_skill_row(skill, path=path, repo_url=None, now=now_iso(), user=user)
    set_team(row, *await team_for_new(session, project))
    await _insert_skill_row(session, row, project)
    return row


class _SentToken(BaseModel):
    value: str
    from_request: bool
    """ Given with this import (never stored), rather than from Settings. """


async def _import_token(
    session: AsyncSession, url: str, token: str | None
) -> _SentToken | None:
    """
    The token a repository import sends: the one given with the request, for
    this import only, else the Settings token for the URL's host. Either goes
    only to the URL's own host.
    """
    if token and token.strip():
        return _SentToken(value=token.strip(), from_request=True)
    saved = await settings_repo_token(session, url)
    return _SentToken(value=saved.value, from_request=False) if saved else None


def _repo_error(e: SkillRepoError, token: _SentToken | None) -> HTTPException:
    """The HTTP error for a failed repository fetch, saying where a token comes from."""
    if isinstance(e, SkillRepoAuthError):
        if token is None:
            hint = " Add a token for it in the import dialog" + (
                ", or save a GitHub token in Settings → Repositories."
                if e.host == "github.com"
                else ", or for gitlab.com save one in Settings → Repositories."
                if e.host == "gitlab.com"
                else "."
            )
        elif token.from_request:
            hint = " (The token given in the import dialog was sent.)"
        else:
            hint = " (Your token in Settings → Repositories was sent.)"
        return HTTPException(status_code=403, detail=f"{e}{hint}")
    if isinstance(e, SkillRepoUnreachableError):
        return HTTPException(status_code=502, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


class ScannedSkill(BaseModel):
    """A skill found in a repository, as `POST /skills/import/scan` lists it."""

    path: str
    """ Its folder in the repository; "" for the root. """
    url: str
    """ A link to that folder, which imports just this skill. """
    name: str | None
    description: str | None
    error: str | None = None
    warnings: list[str] = []
    included: list[str] = []
    hpc_jobs: list[str] = []
    files: int = 0
    exists: bool = False
    """ A skill with this name is already in the library. """
    replaceable: bool = False
    """ It exists, so it may be overwritten (a bundled one in your own copy). """
    duplicate: bool = False
    """ Another skill in this scan has the same name: import one, or rename. """


class RepoScan(BaseModel):
    url: str
    repository: str
    ref: str
    commit: str
    """ What an install of these skills downloads, so it copies what was listed. """
    path: str
    skills: list[ScannedSkill]


@asynccontextmanager
async def work_dir() -> AsyncIterator[Path]:
    """
    A temporary folder, removed off the event loop: it can hold a whole
    unpacked repository.
    """
    tmp = Path(tempfile.mkdtemp())
    try:
        yield tmp
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)


def _scan(
    url: str, token: str | None, commit: str | None, work: Path
) -> tuple[skill_repo.FetchedRepo, list[tuple[RepoSkill, Path]]]:
    """Fetch and stage every skill under the URL's folder into `work` (blocking)."""
    fetched = skill_repo.fetch(url, work / "repo", token=token, commit=commit)
    staged: list[tuple[RepoSkill, Path]] = []
    for i, path in enumerate(skill_repo.discover(fetched)):
        dest = work / "staged" / str(i)
        staged.append((skill_repo.stage(fetched, path, dest), dest))
    return fetched, staged


async def scan_repository(
    session: AsyncSession, url: str, user: UserTable, token: str | None = None
) -> RepoScan:
    """List the skills a repository URL holds, without importing any."""
    sent = await _import_token(session, url, token)
    async with work_dir() as tmp:
        try:
            fetched, staged = await asyncio.to_thread(
                _scan, url, sent.value if sent else None, None, Path(tmp)
            )
        except SkillRepoError as e:
            raise _repo_error(e, sent)
    library = {row.name: row for row in await list_skills(session, user)}
    counts = Counter(info.name for info, _ in staged if info.name and not info.error)
    skills = []
    for info, _ in staged:
        existing = library.get(info.name) if info.name else None
        skills.append(
            ScannedSkill(
                path=info.path,
                url=fetched.url.tree_url(fetched.ref, info.path),
                name=info.name,
                description=info.description,
                error=info.error,
                warnings=info.warnings,
                included=info.included,
                hpc_jobs=info.hpc_jobs,
                files=info.files,
                exists=existing is not None,
                replaceable=existing is not None,
                duplicate=counts[info.name] > 1 if info.name else False,
            )
        )
    return RepoScan(
        url=url,
        repository=fetched.url.web_url,
        ref=fetched.ref,
        commit=fetched.commit,
        path=fetched.url.path,
        skills=skills,
    )


OnConflict = Literal["skip", "overwrite", "rename"]


class SkillChoice(BaseModel):
    path: str
    """ The skill's folder in the repository, as the scan listed it. """
    on_conflict: OnConflict | None = None
    """
    What to do if its name is taken; without one, a taken name is an error.
    "rename" with a `rename_to` renames it even if its name is free, so two
    skills of one repository that share a name can both be imported.
    """
    rename_to: str | None = None


class SkillImportResult(BaseModel):
    path: str
    name: str | None
    status: Literal["imported", "overwritten", "renamed", "skipped", "failed"]
    detail: str | None = None
    skill: SkillTable | None = None


async def _install_staged(
    session: AsyncSession,
    info: RepoSkill,
    staged: Path,
    choice: SkillChoice,
    *,
    repo_url: str,
    project: ProjectTable | None,
    user: UserTable,
) -> SkillImportResult:
    """Install one staged skill, applying the choice for a taken name. Commits."""

    def result(status, detail=None, skill=None, name=None) -> SkillImportResult:
        return SkillImportResult(
            path=info.path,
            name=name or info.name,
            status=status,
            detail=detail,
            skill=skill,
        )

    if info.error:
        return result("failed", info.error)
    name = info.name
    assert name is not None
    status: Literal["imported", "overwritten", "renamed"] = "imported"
    # A new name applies whether or not the original is taken: it also tells
    # apart two skills of one repository that share a name.
    new_name = (
        (choice.rename_to or "").strip() if choice.on_conflict == "rename" else ""
    )
    if new_name:
        if await get_skill_optional(session, new_name, user) is not None:
            return result("failed", f"{new_name} is taken too.", name=new_name)
        try:
            await asyncio.to_thread(skill_repo.rename_skill, staged, new_name)
        except SkillRepoError as e:
            return result("failed", str(e), name=new_name)
        name, status = new_name, "renamed"
    existing = await get_skill_optional(session, name, user)
    if existing is not None:
        if choice.on_conflict == "skip":
            return result("skipped", f"A skill named {name} is already installed.")
        if choice.on_conflict == "rename":
            return result("failed", "Give a new name to rename it to.")
        if choice.on_conflict == "overwrite":
            # A bundled skill is overwritten in the researcher's own copy of it.
            existing = await copy_on_write(session, existing, user)
            status = "overwritten"
        else:
            return result(
                "failed",
                f"A skill named {name} is already installed: skip, overwrite or rename it.",
            )

    skill = read_skill(staged)
    path = new_storage_path()
    dest = settings.data_dir / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(shutil.copytree, staged, dest)

    old_path: str | None = None
    if existing is None:
        row = build_skill_row(
            skill, path=path, repo_url=repo_url, now=now_iso(), user=user
        )
        set_team(row, *await team_for_new(session, project))
    else:
        row = existing
        old_path = replace_files(row, skill, path)
        row.repo_url = repo_url
    try:
        await commit_skill_files(session, row, old_path=old_path, project=project)
    except IntegrityError as e:
        if not is_name_clash(e):
            raise
        return result("failed", f"Name already in use: {skill.name}", name=skill.name)
    except HTTPException as e:
        # Refused for the project (another team's skill), and rolled back:
        # this one fails, and the rest of the batch goes on.
        return result("failed", str(e.detail), name=skill.name)
    return result(status, skill=row, name=skill.name)


async def import_repository_skills(
    session: AsyncSession,
    url: str,
    choices: list[SkillChoice],
    user: UserTable,
    project: ProjectTable | None = None,
    *,
    token: str | None = None,
    commit: str | None = None,
) -> list[SkillImportResult]:
    """
    Import the chosen skills from a repository URL, each on its own: one that
    fails or is skipped does not stop the rest. With `commit` (from a scan),
    that commit is installed, so the skills are those that were listed.
    Imported skills record their folder's URL as `repo_url`.
    """
    if not choices:
        raise HTTPException(
            status_code=400, detail="Choose at least one skill to import."
        )
    paths = [c.path for c in choices]
    if len(set(paths)) != len(paths):
        raise HTTPException(status_code=400, detail="A skill was chosen twice.")
    sent = await _import_token(session, url, token)
    async with work_dir() as tmp:
        try:
            fetched, staged = await asyncio.to_thread(
                _scan, url, sent.value if sent else None, commit, Path(tmp)
            )
        except SkillRepoError as e:
            raise _repo_error(e, sent)
        by_path = {info.path: (info, dest) for info, dest in staged}
        missing = [p for p in paths if p not in by_path]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"No skill at {missing[0]!r} in {fetched.url.web_url} at {fetched.ref}.",
            )
        # Two chosen skills that would end up with one name: refuse both up front.
        final: dict[str, list[str]] = {}
        for c in choices:
            info = by_path[c.path][0]
            if info.name:
                name = (
                    (c.rename_to or "").strip()
                    if c.on_conflict == "rename"
                    else info.name
                )
                final.setdefault(name or info.name, []).append(c.path)
        clashes = {n: ps for n, ps in final.items() if len(ps) > 1}
        if clashes:
            n, ps = next(iter(clashes.items()))
            raise HTTPException(
                status_code=409,
                detail=f"{', '.join(ps)} would all be named {n}; choose only one, or rename.",
            )
        results = []
        for c in choices:
            info, dest = by_path[c.path]
            results.append(
                await _install_staged(
                    session,
                    info,
                    dest,
                    c,
                    repo_url=fetched.url.tree_url(fetched.commit, info.path),
                    project=project,
                    user=user,
                )
            )
    # Each skill committed on its own, which expired the rows installed before it.
    for r in results:
        if r.skill is not None:
            await session.refresh(r.skill)
    return results


async def import_skill(
    session: AsyncSession,
    url: str,
    user: UserTable,
    project: ProjectTable | None = None,
    *,
    token: str | None = None,
    on_conflict: OnConflict | None = None,
    rename_to: str | None = None,
) -> SkillTable:
    """
    Import the one skill a repository URL names (SKILL.md at its root, or in the
    folder it links to), recording the source `url` as its `repo_url`; given a
    `project`, loaded into it. A repository holding
    several skills is refused with their list: import those through
    `import_repository_skills`.
    """
    sent = await _import_token(session, url, token)
    async with work_dir() as tmp:
        try:
            fetched, staged = await asyncio.to_thread(
                _scan, url, sent.value if sent else None, None, Path(tmp)
            )
        except SkillRepoError as e:
            raise _repo_error(e, sent)
        if len(staged) > 1:
            listed = ", ".join(info.name or info.path for info, _ in staged[:10])
            more = f" and {len(staged) - 10} more" if len(staged) > 10 else ""
            raise HTTPException(
                status_code=400,
                detail=f"{fetched.url.web_url} holds {len(staged)} skills ({listed}{more}). "
                "Choose which to import, or link one skill's folder.",
            )
        [(info, dest)] = staged
        if (
            on_conflict is None
            and info.name
            and await get_skill_optional(session, info.name, user)
        ):
            raise HTTPException(
                status_code=409, detail=f"Name already in use: {info.name}"
            )
        result = await _install_staged(
            session,
            info,
            dest,
            SkillChoice(path=info.path, on_conflict=on_conflict, rename_to=rename_to),
            repo_url=url,
            project=project,
            user=user,
        )
    if result.skill is None:
        code = 409 if result.status == "skipped" else 400
        raise HTTPException(status_code=code, detail=result.detail or "Import failed.")
    return result.skill


async def import_skill_upload(
    session: AsyncSession,
    files: list[UploadFile],
    paths: list[str],
    user: UserTable,
    project: ProjectTable | None = None,
) -> SkillTable:
    """
    Import a skill from a folder uploaded by the browser. `paths[i]` is
    `files[i]`'s path relative to the picked folder. Like a GitHub import, but
    with no `repo_url`. Given a `project`, the skill is loaded into it.
    """
    if len(paths) != len(files):
        raise HTTPException(
            status_code=400,
            detail=f"Got {len(files)} files but {len(paths)} paths.",
        )
    path = new_storage_path()
    try:
        skill = import_skill_from_files(
            ((rel, upload.file) for rel, upload in zip(paths, files)),
            settings.data_dir / path,
        )
    except SkillImportError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await _register_imported(
        session, skill, path, repo_url=None, project=project, user=user
    )


async def _register_imported(
    session: AsyncSession,
    skill: Skill,
    path: str,
    *,
    repo_url: str | None,
    project: ProjectTable | None,
    user: UserTable,
) -> SkillTable:
    """Record a skill already copied to `path`; remove the copy on a name clash."""
    if await get_skill_optional(session, skill.name, user) is not None:
        shutil.rmtree(settings.data_dir / path, ignore_errors=True)
        raise HTTPException(
            status_code=409, detail=f"Name already in use: {skill.name}"
        )

    row = build_skill_row(skill, path=path, repo_url=repo_url, now=now_iso(), user=user)
    set_team(row, *await team_for_new(session, project))
    await _insert_skill_row(session, row, project)
    return row


class OutputSkill(BaseModel):
    """A folder in the researcher's output folder that holds a SKILL.md."""

    folder: str
    """ The folder's name under `/mnt/data/output`. """
    name: str | None
    """ The SKILL.md `name`; None when the SKILL.md does not parse (see `error`). """
    error: str | None = None
    hpc_jobs: list[str] = []
    exists: bool = False
    """ A skill with this name is already in the library. """
    replaceable: bool = False
    """ It exists, so importing with `replace` swaps its files (a bundled one in your own copy). """


_OUTPUT_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


async def _project_output_dir(
    session: AsyncSession, project_name: str, user: UserTable
) -> tuple[ProjectTable, Path]:
    """The project, and its output folder (the sandbox's `/mnt/data/output`)."""
    # Imported here: the agent modules import the seed, which imports this module.
    from ..agents.agents import agent_volume_root
    from . import project as project_service

    project = await project_service.get_project_by_name(session, project_name, user)
    output = agent_volume_root(project.id) / "data" / "output"
    # The sandbox can replace either with a symlink to anywhere on this machine.
    if output.parent.is_symlink() or output.is_symlink():
        raise HTTPException(
            status_code=400, detail="This project's output folder is a symlink."
        )
    return project, output


async def list_output_skills(
    session: AsyncSession, project_name: str, user: UserTable
) -> list[OutputSkill]:
    """
    The top-level folders of the project's output folder in `project_name` that
    hold a SKILL.md, i.e. the skills the agent wrote to `/mnt/data/output/<skill>/`.
    """
    _, output = await _project_output_dir(session, project_name, user)
    if not output.is_dir():
        return []
    library = {row.name: row for row in await list_skills(session, user)}
    found: list[OutputSkill] = []
    for folder in sorted(output.iterdir()):
        if (
            folder.is_symlink()
            or not folder.is_dir()
            or not _OUTPUT_FOLDER.fullmatch(folder.name)
        ):
            continue
        # Nothing in the folder is read until it has passed the import's own
        # checks: a symlinked SKILL.md would show a host file in `error`.
        try:
            files = dict(plain_files(folder))
        except SkillImportError as e:
            if find_skill_md(folder) is not None:
                found.append(OutputSkill(folder=folder.name, name=None, error=str(e)))
            continue
        skill_md = files.get("SKILL.md") or files.get("skill.md")
        if skill_md is None:
            continue
        name, error = None, None
        try:
            text = read_plain_file(skill_md, skill_md.name).decode("utf-8")
            name = parse_skill(text).name
        except (SkillError, ValidationError, SkillImportError) as e:
            error = f"SKILL.md is invalid: {e}"
        except UnicodeDecodeError:
            error = "SKILL.md is not UTF-8 text."
        existing = library.get(name) if name else None
        found.append(
            OutputSkill(
                folder=folder.name,
                name=name,
                error=error,
                hpc_jobs=skill_hpc_jobs(folder),
                exists=existing is not None,
                replaceable=existing is not None,
            )
        )
    return found


async def import_skill_from_output(
    session: AsyncSession,
    project_name: str,
    folder: str,
    user: UserTable,
    *,
    replace: bool = False,
) -> SkillTable:
    """
    Import `/mnt/data/output/<folder>/` from the sandbox in
    `project_name` as a skill, and load it into that project.

    Same validation and limits as a folder upload, plus no symlinks. Loading
    means adding it to `Project.skills`, the list the agent's skills volume is
    built from, and evicting the project's agents so the next message stages
    it. A name already in use is refused unless `replace` is set; then the row is
    kept (a bundled skill's: the caller's own copy of it, made now), its files
    are swapped and it is marked modified, and every project that loads it is rebuilt.
    """
    project, output = await _project_output_dir(session, project_name, user)
    source = output / folder
    if (
        # The name is one plain path part, so `source` is lexically inside
        # `output`; `plain_files` refuses it if it is a symlink.
        not _OUTPUT_FOLDER.fullmatch(folder) or not source.is_dir()
    ):
        raise HTTPException(
            status_code=404, detail=f"No folder {folder!r} in this project's output."
        )

    path = new_storage_path()
    try:
        skill = import_skill_from_dir(source, settings.data_dir / path)
    except SkillImportError as e:
        raise HTTPException(status_code=400, detail=str(e))

    old_path: str | None = None
    existing = await get_skill_optional(session, skill.name, user)
    if existing is None:
        row = build_skill_row(skill, path=path, repo_url=None, now=now_iso(), user=user)
        set_team(row, *await team_for_new(session, project))
    elif replace:
        # A bundled skill is replaced in the researcher's own copy of it.
        row = await copy_on_write(session, existing, user)
        old_path = replace_files(row, skill, path)
    else:
        shutil.rmtree(settings.data_dir / path, ignore_errors=True)
        raise HTTPException(
            status_code=409,
            detail=f"Name already in use: {skill.name}. Import it with Replace to "
            "swap the existing skill's files for these.",
        )

    try:
        await commit_skill_files(session, row, old_path=old_path, project=project)
    except IntegrityError as e:
        if is_name_clash(e):
            raise name_in_use(skill.name) from e
        raise
    return row


async def generate_draft(
    message_history: list[ModelMessage],
    hint: str | None,
    local: LocalSettingsPublic | None = None,
    *,
    session: AsyncSession | None = None,
    chat_session_id: uuid.UUID | None = None,
    user: UserTable | None = None,
) -> SkillDraft:
    """
    Draft a SKILL.md from a chat conversation. Persists nothing.

    With `chat_session_id` (and a `session` to look it up in), the draft is
    written on that chat's own model. Skills belong to no project, so the chat
    is looked up by its id alone.
    """
    model = None
    if chat_session_id is not None:
        if session is None or user is None:
            raise HTTPException(status_code=404, detail="Chat session not found")
        model = await chat_session_service.get_chat_model(
            session, chat_session_id=chat_session_id, user=user
        )
    return await generate_skill_draft(message_history, hint, local, model)


async def update_skill(
    session: AsyncSession,
    name: str,
    updates: SkillUpdate,
    user: UserTable,
    *,
    body: str | None = None,
) -> SkillTable:
    """
    Partial update of the SKILL.md. Any change marks the skill modified.
    A bundled skill is edited in the caller's own copy of it (`copy_on_write`).
    """
    skill = await copy_on_write(session, await get_skill(session, name, user), user)
    data = updates.model_dump(exclude_unset=True)

    # Rejected up front, before touching disk, so a rejected PATCH never leaves
    # a rewritten SKILL.md behind.
    if "description" in data and data["description"] is None:
        raise HTTPException(status_code=422, detail="description cannot be null")

    spec_updates = {
        k: data[k]
        for k in (
            "description",
            "license",
            "compatibility",
            "allowed_tools",
            "metadata",
        )
        if k in data
    }
    if body is not None:
        spec_updates["body"] = body

    # Remember the SKILL.md we overwrite so we can restore it if the commit fails.
    skill_md_path: Path | None = None
    original_text: str | None = None
    if spec_updates:
        directory = settings.data_dir / skill.path
        skill_md_path = find_skill_md(directory)
        if skill_md_path is None:
            raise ParseError(f"SKILL.md not found in {directory}")
        original_text = skill_md_path.read_text(encoding="utf-8")
        current = parse_skill(original_text)
        # Re-validate the merged result (model_copy skips validators) so a PATCH
        # can't store a value that POST would reject, e.g. an unstripped
        # description. Note the regenerated document keeps only spec frontmatter
        # keys; any extra keys (e.g. in an imported skill) are dropped.
        try:
            merged = Skill.model_validate({**current.model_dump(), **spec_updates})
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e))
        skill_md_path.write_text(skill_to_markdown(merged), encoding="utf-8")
        # Re-sync mirrored spec metadata from the regenerated document.
        mirror_spec(skill, merged)
        skill.modified = True

    skill.updated_at = now_iso()
    session.add(skill)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        if skill_md_path is not None and original_text is not None:
            skill_md_path.write_text(original_text, encoding="utf-8")
        raise
    await session.refresh(skill)
    return skill


async def copy_on_write(
    session: AsyncSession, skill: SkillTable, user: UserTable
) -> SkillTable:
    """
    The skill `user` may write to: `skill` itself when it is theirs, else (a
    global, bundled one, the same for everybody) their own copy of it, made now:
    same name, owned by them, its files copied into a folder of its own and
    marked modified. Name resolution prefers it to the global one for them only.
    Deleting it brings the global one back.
    """
    if skill.user_id is not None:
        return skill
    # Read now: a failed commit below rolls back and expires `skill`, and an
    # async session cannot load an expired attribute when the 409 is written.
    name = skill.name
    path = new_storage_path()
    src = settings.data_dir / skill.path
    await asyncio.to_thread(shutil.copytree, src, settings.data_dir / path)
    now = now_iso()
    copy = build_skill_row(
        Skill.model_validate(
            {
                "name": skill.name,
                "description": skill.description,
                "license": skill.license,
                "compatibility": skill.compatibility,
                "allowed_tools": skill.allowed_tools,
                "metadata": skill.skill_metadata,
                "body": "",  # only the spec metadata is mirrored onto a row
            }
        ),
        path=path,
        repo_url=skill.repo_url,
        now=now,
        user=user,
    )
    try:
        await commit_skill_files(session, copy)
    except IntegrityError as e:
        if is_name_clash(e):
            raise HTTPException(
                status_code=409,
                detail=f"{name} is bundled with VISTA, and this database "
                "cannot hold a copy of it under the same name; import a copy "
                "under another name instead.",
            ) from e
        raise
    await invalidate_loading_projects(session, copy.name, copy.user_id)
    return copy


def refuse_bundled(skill: SkillTable, what: str) -> None:
    """409 for a skill bundled with VISTA: it is the same for every user, so nobody may change it."""
    if skill.bundled:
        raise HTTPException(
            status_code=409,
            detail=f"{skill.name} is bundled with VISTA and cannot be {what}; "
            "import a copy under another name instead.",
        )


async def delete_skill(session: AsyncSession, name: str, user: UserTable) -> None:
    """
    Delete the skill row, and remove its on-disk directory. What was published
    of it stays on the collaboration server.

    A bundled skill is refused: it ships with VISTA, so deleting it would at
    best last until the next startup, and one whose assets come from vista-data
    (`SKILL_ASSETS`) is only ever fetched by the first seeding, so it would
    never come back.
    """
    skill = await get_skill(session, name, user)
    if skill.bundled:
        raise HTTPException(
            status_code=409,
            detail=f"{name} is bundled with VISTA and cannot be deleted; unload it "
            "from the projects that use it instead.",
        )
    directory = settings.data_dir / skill.path
    await session.delete(skill)
    await session.commit()

    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("Failed to delete skill directory %s: %s", directory, e)
