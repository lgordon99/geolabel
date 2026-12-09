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

# --- standalone Python + uv  ---
source "${SLURM_SUBMIT_DIR:-$(pwd)}/remote_runtime.sh"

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
