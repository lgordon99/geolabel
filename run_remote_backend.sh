#!/bin/bash
#SBATCH -n 1
#SBATCH -t 0-01:00
#SBATCH --mem 16G
#SBATCH --gres gpu:1
#SBATCH -o remote_backend.out
# Partition: sbatch -p <PARTITION> run_remote_backend.sh

set -euo pipefail
START_TS=$(date +%s)

# Compute node for SSH tunnel
hostname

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
      if curl -fL --retry 3 --retry-delay 2 -o "${dest}" "${url}"; then
        return 0
      fi
    elif command -v wget >/dev/null 2>&1; then
      if wget -O "${dest}" "${url}"; then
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

# --- venv (built on node-local disk, cached in home as one archive) ---
export UV_CACHE_DIR="/tmp/uv-cache-${USER}"
export SAM2_BUILD_CUDA=0
export UV_LINK_MODE=copy

VENV_DIR="/tmp/geolabel_venv_${USER}"
VENV_ARCHIVE="${RUNTIME_DIR}/backend_venv.tar"

need_rebuild=0

if [[ ! -f "${VENV_ARCHIVE}" ]] || [[ ! -f "${DEPS_HASH_FILE}" ]] || [[ "$(cat "${DEPS_HASH_FILE}")" != "${INSTALL_LOGIC_VERSION}" ]]; then
  need_rebuild=1
fi

if [[ ! -x "${VENV_DIR}/bin/python" ]] || [[ "${need_rebuild}" -eq 1 ]]; then
  rm -rf "${VENV_DIR}"
  if [[ "${need_rebuild}" -eq 0 ]]; then
    echo "Unpacking cached venv..."
    mkdir -p "${VENV_DIR}"
    tar -xf "${VENV_ARCHIVE}" -C "${VENV_DIR}"
  else
    echo "Building venv..."
    "${UV_BIN}" venv --python "${PYTHON_BIN}" "${VENV_DIR}"

    echo "Installing torch..."
    "${UV_BIN}" pip install --python "${VENV_DIR}/bin/python" torch --index-url https://download.pytorch.org/whl/cu128

    echo "Installing packages..."
    "${UV_BIN}" pip install --python "${VENV_DIR}/bin/python" \
      fastapi lightning rasterio requests timm uvicorn huggingface_hub scipy matplotlib setuptools wheel

    echo "Installing SAM2..."
    "${UV_BIN}" pip install --python "${VENV_DIR}/bin/python" --no-build-isolation \
      'https://github.com/facebookresearch/sam2/archive/refs/heads/main.zip'

    echo "Saving venv archive..."
    tar -cf "${VENV_ARCHIVE}.partial" -C "${VENV_DIR}" .
    mv "${VENV_ARCHIVE}.partial" "${VENV_ARCHIVE}"
    echo "${INSTALL_LOGIC_VERSION}" > "${DEPS_HASH_FILE}"
  fi
fi

ELAPSED=$(( $(date +%s) - START_TS ))
echo "GeoLABEL remote backend setup finished in ${ELAPSED}s"
echo "Starting GeoLABEL remote backend..."
exec "${VENV_DIR}/bin/python" -m uvicorn backend_app:app --host 0.0.0.0 --port 8000
