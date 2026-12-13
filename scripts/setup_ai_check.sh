#!/bin/bash
# Downloads the local AI double-check stack (llama.cpp b13083 for macOS arm64 + Qwen3.5-2B + Qwen3.5-4B GGUF).
# Everything lands in $FABRIKA_VLM_ROOT (default ~/FabrikaNeutral). No sudo. ~5 GB. Nothing is uploaded anywhere.
set -euo pipefail
ROOT="${FABRIKA_VLM_ROOT:-$HOME/FabrikaNeutral}"
mkdir -p "$ROOT/runtime" "$ROOT/models_ii" "$ROOT/data"
cd "$ROOT"

LLAMA_TAG="b13083"
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-macos-arm64.tar.gz"
if [ ! -x runtime/llama/llama-server ]; then
  T=$(mktemp -d); curl -L --fail -o "$T/llama.tgz" "$LLAMA_URL"; tar xzf "$T/llama.tgz" -C "$T"
  SRV=$(find "$T" -name llama-server -type f | head -1); [ -n "$SRV" ] || { echo "llama-server not found in archive"; exit 1; }
  mv "$(dirname "$SRV")" runtime/llama; rm -rf "$T"
  xattr -dr com.apple.quarantine runtime/llama 2>/dev/null || true
fi
runtime/llama/llama-server --version >/dev/null 2>&1 || { echo "llama-server does not start"; exit 1; }

HF="https://huggingface.co"
get() { # url, target
  [ -s "models_ii/$2" ] && return 0
  curl -L --fail -C - -o "models_ii/$2.part" "$1" && mv "models_ii/$2.part" "models_ii/$2"
}
# 2B re-reader (unsloth GGUF, Apache-2.0) — the projector is saved under the file name the code expects
get "$HF/unsloth/Qwen3.5-2B-GGUF/resolve/main/Qwen3.5-2B-Q4_K_M.gguf" "Qwen3.5-2B-Q4_K_M.gguf"
get "$HF/unsloth/Qwen3.5-2B-GGUF/resolve/main/mmproj-F16.gguf"        "mmproj-Qwen3.5-2B-F16.gguf"
# 4B judge (ggml-org GGUF, Apache-2.0)
get "$HF/ggml-org/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf"        "Qwen3.5-4B-Q4_K_M.gguf"
get "$HF/ggml-org/Qwen3.5-4B-GGUF/resolve/main/mmproj-Qwen3.5-4B-Q8_0.gguf"   "mmproj-Qwen3.5-4B-Q8_0.gguf"

echo "Done. Check: FABRIKA_VLM_ROOT=\"$ROOT\" python -m fabrika.vlmcheck"
