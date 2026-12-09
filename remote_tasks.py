"""
Runs a raster_operations task on the HPC for TIFFs that live there.
Run (inside a Slurm job): python remote_tasks.py <task> <args.json>
Prints NDJSON: {"job_id", "compute_node"} first, {"progress", "total", "step"} lines while working, then {"result": ...} or {"error": ...}.
"""

# IMPORTS #
import json
import os
import sys
import traceback

os.environ.setdefault('GDAL_CACHEMAX', '512') # MB; GDAL's default is a share of the node's RAM, which can exceed the job's memory limit

import raster_operations

TASKS = {'compute_statistics', 'patchify', 'crop_to_roi'} # remote TIFFs' copies, mosaics and no data values are RemoteRaster's
PROGRESS_TASKS = {'compute_statistics', 'patchify', 'crop_to_roi'}

def emit(message):
    print(json.dumps(message), flush=True)

def main():
    task, args_path = sys.argv[1], sys.argv[2]

    if task not in TASKS:
        emit({'error': f'Unknown task: {task}'})
        sys.exit(1)

    if os.environ.get('SLURM_JOB_ID'): # logged by the plugin, like the backend job's
        emit({'job_id': os.environ['SLURM_JOB_ID'], 'compute_node': os.environ.get('SLURMD_NODENAME')})

    with open(args_path) as f:
        args = json.load(f)

    try: # not needed once read; deleted now so it doesn't linger if the job or the gateway's SSH connection is killed later (the gateway's rm -f is a backup)
        os.remove(args_path)
    except OSError:
        pass

    if task in PROGRESS_TASKS:
        args['progress'] = lambda done, total, message: emit({'progress': done, 'total': total, 'step': message})

    try:
        emit({'result': getattr(raster_operations, task)(**args)})
    except Exception as e:
        emit({'error': f'{type(e).__name__}: {e}', 'traceback': traceback.format_exc()})
        sys.exit(1)

if __name__ == '__main__':
    main()
