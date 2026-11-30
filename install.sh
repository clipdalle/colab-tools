#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_BIN_DIR="${HOME}/.local/bin"
mkdir -p "${TARGET_BIN_DIR}"

chmod +x "${REPO_DIR}/bin/colab-adopt"
ln -sf "${REPO_DIR}/bin/colab-adopt" "${TARGET_BIN_DIR}/colab-adopt"

echo "[colab-tools] Installed: ${TARGET_BIN_DIR}/colab-adopt -> ${REPO_DIR}/bin/colab-adopt"
if ! command -v colab-adopt >/dev/null 2>&1; then
  echo "[colab-tools] Note: add '${TARGET_BIN_DIR}' to your PATH:"
  echo "  export PATH=\"${TARGET_BIN_DIR}:\$PATH\""
else
  echo "[colab-tools] Verified on PATH: $(command -v colab-adopt)"
fi
