#!/bin/bash
# Shared HPC runtime: downloads a standalone Python and uv into ~/.geolabel_runtime if missing
# Sourced by run_remote_backend.sh and setup_remote_tasks_env.sh

# --- versions aligned with server.py ---
RELEASE_TAG='20241219'
PYTHON_FULL_VERSION='3.11.11'
UV_VERSION='0.10.6'
INSTALL_LOGIC_VERSION='1'
RUNTIME_DIR="${HOME}/.geolabel_runtime"
PYTHON_DIR="${RUNTIME_DIR}/python"
UV_DIR="${RUNTIME_DIR}/uv"
PYTHON_BIN="${PYTHON_DIR}/python/bin/python3"
UV_BIN="${UV_DIR}/uv"
DEPS_HASH_FILE="${RUNTIME_DIR}/backend_venv.deps_hash"

mkdir -p "${RUNTIME_DIR}"

arch="$(uname -m)"
case "${arch}" in
  x86_64|amd64)  PY_PLATFORM='x86_64-unknown-linux-gnu'; UV_PLATFORM='x86_64-unknown-linux-gnu' ;;
  aarch64|arm64) PY_PLATFORM='aarch64-unknown-linux-gnu'; UV_PLATFORM='aarch64-unknown-linux-gnu' ;;
  *) echo "Unsupported arch: ${arch}" >&2; exit 1 ;;
esac

download() {
  local url="$1" dest="$2"
  local attempt max_attempts=5 delay=5

  for attempt in $(seq 1 "${max_attempts}"); do
    echo "Download attempt ${attempt}/${max_attempts}: ${url}"
    if command -v curl >/dev/null 2>&1; then
      if curl -fsSL --retry 3 --retry-delay 2 -o "${dest}" "${url}"; then
        return 0
      fi
    elif command -v wget >/dev/null 2>&1; then
      if wget -q -O "${dest}" "${url}"; then
        return 0
      fi
    else
      echo "Need curl or wget to download ${url}" >&2
      exit 1
    fi
    rm -f "${dest}"
    if [[ "${attempt}" -lt "${max_attempts}" ]]; then
      echo "Download failed; retrying in ${delay}s..." >&2
      sleep "${delay}"
      delay=$((delay * 2))
    fi
  done

  echo "Failed to download after ${max_attempts} attempts: ${url}" >&2
  exit 1
}

# --- standalone Python ---
if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "Downloading standalone Python ${PYTHON_FULL_VERSION}..."
  py_url="https://github.com/astral-sh/python-build-standalone/releases/download/${RELEASE_TAG}/cpython-${PYTHON_FULL_VERSION}+${RELEASE_TAG}-${PY_PLATFORM}-install_only.tar.gz"
  py_tar="$(mktemp)"
  download "${py_url}" "${py_tar}"
  rm -rf "${PYTHON_DIR}"
  mkdir -p "${PYTHON_DIR}"
  tar -xzf "${py_tar}" -C "${PYTHON_DIR}"
  rm -f "${py_tar}"
  chmod +x "${PYTHON_BIN}"
fi

# --- uv ---
if [[ ! -x "${UV_BIN}" ]]; then
  echo "Downloading uv ${UV_VERSION}..."
  uv_url="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_PLATFORM}.tar.gz"
  uv_tar="$(mktemp)"
  extract_dir="$(mktemp -d)"
  download "${uv_url}" "${uv_tar}"
  tar -xzf "${uv_tar}" -C "${extract_dir}"
  mkdir -p "${UV_DIR}"
  found="$(find "${extract_dir}" -type f -name uv | head -n 1)"
  if [[ -z "${found}" ]]; then
    echo "uv binary not found in archive" >&2
    exit 1
  fi
  cp "${found}" "${UV_BIN}"
  chmod +x "${UV_BIN}"
  rm -rf "${uv_tar}" "${extract_dir}"
fi
