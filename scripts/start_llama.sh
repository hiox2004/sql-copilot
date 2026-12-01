#!/bin/bash
# Start the local model server (llama.cpp llama-server) on http://127.0.0.1:8080
# Run from the repo root in Git Bash:   bash scripts/start_llama.sh
# Stop with Ctrl+C. Needs scripts/setup_llama.sh to have been run once.
#
# -ngl 99   put all model layers on the GPU (4 GB VRAM is plenty for the 1.5B model)
# -c 4096   context window in tokens (prompt + answer). Override: CTX=8192. 4096 leaves ~1 GB VRAM
#           headroom for the 4B model with retrieval; 8192 left only ~300 MB (docs/results/003).
# --host    127.0.0.1 only: reachable from this machine, not from the network
# Override the model with:  MODEL=path/to/file.gguf bash scripts/start_llama.sh
# Extra llama-server flags (appended after the defaults, so they win for repeated flags):
#   LLAMA_EXTRA_ARGS="-fa on -ctk q8_0 -ctv q8_0 -np 3" bash scripts/start_llama.sh
# LLAMA_EXTRA is the older name of the same variable and still works.
set -euo pipefail

LLAMA_TAG="b12175"
SERVER="tools/llama.cpp/${LLAMA_TAG}/llama-server.exe"
MODEL="${MODEL:-models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf}"  # fallback: models/qwen2.5-coder-1.5b-instruct/...

[ -f "$SERVER" ] || { echo "missing $SERVER: run  bash scripts/setup_llama.sh  first"; exit 1; }
[ -f "$MODEL" ] || { echo "missing $MODEL: run  bash scripts/setup_llama.sh  first"; exit 1; }

CTX="${CTX:-4096}"

# Free VRAM before start-up, so a too-big CTX or model is visible at a glance (skipped if no GPU tool).
if command -v nvidia-smi >/dev/null 2>&1; then
  echo "GPU memory before start (used, total):"
  nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader || echo "  (nvidia-smi failed)"
else
  echo "nvidia-smi not found: VRAM not checked"
fi
echo "Starting llama-server with context CTX=${CTX} tokens (must match LLM_CONTEXT_TOKENS in .env)"
exec "$SERVER" -m "$MODEL" -ngl 99 -c "$CTX" ${LLAMA_EXTRA_ARGS:-${LLAMA_EXTRA:-}} --host 127.0.0.1 --port 8080
