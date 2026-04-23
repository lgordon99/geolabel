#!/bin/bash
#SBATCH -n 1
#SBATCH -p gpu,gpu_h200
#SBATCH -t 10
#SBATCH --mem 500
#SBATCH --gres gpu:1
#SBATCH -o output.out
#SBATCH --account gajos_lab

COMPUTE_NODE=$(hostname)
echo "App is running on compute node: $COMPUTE_NODE"

podman system migrate
podman build -f RemoteDockerfile -t geolabel .
podman run --rm --device nvidia.com/gpu=all --name geolabel -p 8000:8000 geolabel
