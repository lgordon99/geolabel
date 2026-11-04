#!/bin/bash
#SBATCH -n 1
#SBATCH -c 1
#SBATCH -t 0-08:00
#SBATCH --mem 4G
#SBATCH -J geolabel_tile_server
#SBATCH -o tile_server.out
# Display tile server for remote TIFFs (tile_server.py)
# Run: sbatch -p <PARTITION> run_tile_server.sh

set -euo pipefail

exec "${HOME}/.geolabel_runtime/tasks_venv/bin/python" -u tile_server.py
