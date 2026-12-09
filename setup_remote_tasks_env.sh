#!/bin/bash
# Builds the venv used by remote_tasks.py (rasterio + numpy) in ~/.geolabel_runtime/tasks_venv.
# Run from the remote project folder on the login node: bash setup_remote_tasks_env.sh

set -euo pipefail

source "$(pwd)/remote_runtime.sh"

TASKS_VENV_DIR="${RUNTIME_DIR}/tasks_venv"
TASKS_DEPS_VERSION='1'
TASKS_DEPS_FILE="${RUNTIME_DIR}/tasks_venv.deps_version"

if ! { [[ -x "${TASKS_VENV_DIR}/bin/python" ]] && [[ -f "${TASKS_DEPS_FILE}" ]] && [[ "$(cat "${TASKS_DEPS_FILE}")" == "${TASKS_DEPS_VERSION}" ]]; }; then
  echo "Building the HPC task environment..."
  rm -rf "${TASKS_VENV_DIR}"
  "${UV_BIN}" venv --quiet --python "${PYTHON_BIN}" "${TASKS_VENV_DIR}"
  UV_CACHE_DIR="/tmp/uv-cache-${USER}" "${UV_BIN}" pip install --quiet --python "${TASKS_VENV_DIR}/bin/python" numpy rasterio
  echo "${TASKS_DEPS_VERSION}" > "${TASKS_DEPS_FILE}"
  echo "HPC task environment ready"
fi
