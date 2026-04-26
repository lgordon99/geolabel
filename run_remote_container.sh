#!/bin/bash
#SBATCH -n 1
#SBATCH -p gpu,gpu_h200
#SBATCH -t 10
#SBATCH --mem 500
#SBATCH --gres gpu:1
#SBATCH -o remote_container.out
#SBATCH --account gajos_lab

hostname
podman build -f RemoteDockerfile -t geolabel_remote .
podman run --rm --replace --device nvidia.com/gpu=all --name geolabel_remote -p 8000:8000 -v ./data:/backend/data/ geolabel_remote
