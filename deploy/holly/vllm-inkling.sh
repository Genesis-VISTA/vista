#!/bin/bash
# Starts Inkling 2 Mini on vLLM for vllm-inkling.service, in the same environment as
# an interactive shell on Holly: env.sh sets the caches, the proxy and the CUDA module.
# No -u: the modules script and env.sh are not written for it.
set -eo pipefail

# A service's shell is not a login shell, so `module` is not defined yet.
source /etc/profile.d/modules.sh
source /scratch/baumannsk/env.sh

# The weights are already in HF_HOME; never fetch at start.
export HF_HUB_OFFLINE=1
export VLLM_ENGINE_READY_TIMEOUT_S=3600
# One GPU holds it; the other seven stay free for the team.
export CUDA_VISIBLE_DEVICES=0

# vLLM 0.36.0, in its own environment (Beam's is venvs/vllm, on 0.33.0). The DSpark
# draft is in the model's own checkpoint, so it names no draft model.
exec /scratch/baumannsk/venvs/vllm-036/bin/vllm serve thinkingmachines/Inkling-2-Mini \
  --served-model-name inkling-mini --host 127.0.0.1 --port 8100 \
  --max-model-len 262144 --gpu-memory-utilization 0.90 \
  --enable-auto-tool-choice --tool-call-parser inkling --reasoning-parser inkling \
  --speculative-config '{"method":"dspark","num_speculative_tokens":7,"draft_sample_method":"probabilistic"}'
