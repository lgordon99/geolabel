# IMPORTS #
from datamodule import GeoLABELDataModule
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from lightning.pytorch import Trainer
from model import Model
import json
import random
import requests
import subprocess
import time
import torch
import traceback

app = FastAPI()
modality_num_bands = None
datamodule = None
model = None
trainer = Trainer(max_epochs=10, log_every_n_steps=1)

# ENDPOINTS #

@app.get('/')
def root():
    return {'status': 'The local backend is online!'}

@app.post('/ssh_login')
async def ssh_login(request: Request):
    data = await request.json()

    async def run_login():
        username = data['username']
        remote_host = data['remote_host']
        password = data['password']
        two_fa_code = data['two_fa_code']
        project_name = data['project_name']
        patch_paths = data['patch_paths']
        tiff_paths = data['tiff_paths']
        # PASS METADATA PATH OR PROJECT FOLDER PATH TO READ METADATA AND RSYNC METADATA JSON TO HPC

        socket_path = f'/tmp/ssh_mux_{remote_host}_22_{username}'
        remote_dir = f'geolabel_{project_name}'
        ssh_command = ['ssh', '-S', socket_path, f'{username}@{remote_host}']
        rsync_command = ['rsync', '-avz', '-e', f'ssh -S {socket_path}']

        # Run the Expect script to establish the master SSH socket
        yield json.dumps({'step': 'Logging into the remote server...'}) + '\n'
        subprocess.run(['./ssh.exp', username, remote_host, password, two_fa_code, project_name], check=True)

        # Create the remote directory
        yield json.dumps({'step': 'Creating the remote directory...'}) + '\n'
        subprocess.run(ssh_command + ['mkdir', '-p', remote_dir], check=True)

        # Rsync code files
        yield json.dumps({'step': 'Copying code files to the remote server...'}) + '\n'
        subprocess.run(rsync_command + ['app_remote.py', 'RemoteDockerfile', 'run_remote_container.sh', f'{username}@{remote_host}:~/{remote_dir}/'], check=True)

        # Rsync patch GeoJSONs
        yield json.dumps({'step': 'Copying patch GeoJSONs to the remote server...'}) + '\n'

        for site, path in patch_paths.items():
            subprocess.run(ssh_command + ['mkdir', '-p', f'{remote_dir}/data/{site}'], check=True)
            subprocess.run(rsync_command + [path, f'{username}@{remote_host}:{remote_dir}/data/{site}'], check=True)

        # Rsync TIFFs
        for site, paths in tiff_paths.items():
            yield json.dumps({'step': f'Copying {site} TIFFs to the remote server...'}) + '\n'

            for path in paths:
                subprocess.run(rsync_command + [path, f'{username}@{remote_host}:{remote_dir}/data/{site}'], check=True)

        # Submit job and record the job ID and compute node
        yield json.dumps({'step': 'Submitting job to the remote server...'}) + '\n'
        sbatch_script = f'cd {remote_dir} && rm -f remote_container.out && sbatch run_remote_container.sh && while [ ! -s remote_container.out ]; do sleep 1; done && head -n 1 remote_container.out'
        sbatch_result = subprocess.run(ssh_command + [sbatch_script], capture_output=True, text=True, check=True).stdout.strip().split('\n')
        job_id = sbatch_result[0].split()[-1]
        compute_node = sbatch_result[1].strip()

        # Open SSH tunnel to the compute node
        yield json.dumps({'step': 'Opening tunnel to the compute node...'}) + '\n'
        subprocess.run(['ssh', '-S', socket_path, '-O', 'forward', '-L', f'9000:{compute_node}:8000', f'{username}@{remote_host}'], check=True)

        # Check if the remote container is online
        yield json.dumps({'step': 'Starting the remote container...'}) + '\n'
        remote_container_online = False

        while not remote_container_online:
            try:
                response = requests.get('http://localhost:9000/')

                if response.ok:
                    remote_container_online = True
            except Exception:
                time.sleep(1)

        yield json.dumps({'status': 'SSH login successful!', 'job_id': job_id, 'compute_node': compute_node}) + '\n'

    return StreamingResponse(run_login(), media_type='application/x-ndjson') # returns the response as a stream of JSON objects

# @app.post('/calculate_statistics')
# async def calculate_statistics(request: Request):
#     data = await request.json()
#     modalities = data['modalities']
#     tiff_paths = data['tiff_paths']
#     metadata_path = data['metadata_path']

#     modality_pixels = {modality: [] for modality in modalities}
#     for 

@app.post('/setup')
async def setup(request: Request):
    global datamodule, modality_num_bands
    data = await request.json()
    datamodule = GeoLABELDataModule(data['metadata_path'], data['patch_paths'], data['statistics'])
    metadata = json.load(open(data['metadata_path']))
    modality_num_bands = {tiff_data['modality']: len(tiff_data['selected_bands']) for tiff_data in metadata[list(metadata.keys())[0]]['tiffs'].values()}

    return {'status': 'Setup complete'}

@app.post('/get_batch')
async def get_batch(request: Request):
    data = await request.json()
    mode = data['mode']

    async def run_get_batch():
        if mode == 'Local':
            active_learning_strategy = data['active_learning_strategy']
            unlabeled_patch_ids = data['unlabeled_patch_ids']
            batch_size = min(8, len(unlabeled_patch_ids))

            if active_learning_strategy == 'Random':
                batch_patch_ids = random.sample(unlabeled_patch_ids, batch_size) # random sampling
            elif active_learning_strategy == 'Heuristic':
                unlabeled_patch_ranks = data['unlabeled_patch_ranks']
                pairs = list(zip(unlabeled_patch_ids, unlabeled_patch_ranks))
                pairs.sort(key=lambda x: x[1]) # sorting by ranks
                batch_patch_ids = [patch_id for patch_id, _ in pairs[:batch_size]]
            elif active_learning_strategy in ['Uncertainty', 'Certainty']:
                predictions = {}
                num_processed_patches = 0
                num_unlabeled_patches = len(datamodule.unlabeled_ids)
                model.eval()

                with torch.no_grad():
                    for patch_ids, patch_dict, _ in datamodule.unlabeled_dataloader():
                        logits = model(patch_dict)

                        for patch_id, logit in zip(patch_ids, logits):
                            predictions[patch_id.item()] = logit.item()
                            num_processed_patches += 1
                            yield json.dumps({'progress': round(100 * num_processed_patches / num_unlabeled_patches)}) + '\n'

                if active_learning_strategy == 'Uncertainty':
                    ranked = sorted(predictions.items(), key=lambda x: x[1], reverse=False)
                elif active_learning_strategy == 'Certainty':
                    ranked = sorted(predictions.items(), key=lambda x: x[1], reverse=True)

                batch_patch_ids = [patch_id for patch_id, _ in ranked[:batch_size]]
        elif mode == 'Remote':
            response = requests.post('http://localhost:9000/get_batch', json=data)
            batch_patch_ids = response.json()['batch_patch_ids']

        yield json.dumps({'batch_patch_ids': batch_patch_ids}) + '\n'

    return StreamingResponse(run_get_batch(), media_type='application/x-ndjson')

@app.post('/update_labels')
async def update_labels(request: Request):
    global model
    data = await request.json()
    datamodule.update_labels({int(patch_id): label for patch_id, label in data['labels'].items()})
    model = Model(modality_num_bands)
    trainer.fit(model, datamodule.labeled_dataloader())

    return {'status': 'Model trained'}
