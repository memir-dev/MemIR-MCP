#!/usr/bin/env sh
set -eu

REPO_URL="https://github.com/memir-dev/MemIR-MCP.git"
TOOLS_DIR="${HOME}/.gemini/tools"
TARGET_DIR="${TOOLS_DIR}/MemIR-MCP"
for legacy in CodeModeAgy code-mode-antigravity; do
  if [ -d "${TOOLS_DIR}/${legacy}" ] && [ ! -d "${TARGET_DIR}" ]; then
    TARGET_DIR="${TOOLS_DIR}/${legacy}"
    break
  fi
done

mkdir -p "${TOOLS_DIR}"

if [ -d "${TARGET_DIR}/.git" ]; then
  echo "[MemIR-MCP] Updating existing checkout at ${TARGET_DIR} ..."
  git -C "${TARGET_DIR}" pull --ff-only
else
  echo "[MemIR-MCP] Cloning ${REPO_URL} -> ${TARGET_DIR} ..."
  git clone "${REPO_URL}" "${TARGET_DIR}"
fi

PY_BIN="python3"
if ! command -v "${PY_BIN}" >/dev/null 2>&1; then
  PY_BIN="python"
fi

"${PY_BIN}" -u "${TARGET_DIR}/install_antigravity.py" --write "$@"
"${PY_BIN}" -u "${TARGET_DIR}/install_antigravity.py" --doctor
