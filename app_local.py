# IMPORTS #
from app_utils import get_batch_patch_ids
from datamodule import GeoLABELDataModule
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from io import BytesIO
from lightning.pytorch import Trainer
from lightning.pytorch.callbacks import Callback
from matplotlib import cm
from model import Model
from PIL import Image, ImageDraw
from rasterio import features
from sam2.sam2_image_predictor import SAM2ImagePredictor
from scipy import ndimage
from scipy.ndimage import binary_fill_holes
from torch.utils.data import DataLoader, default_collate, Subset
import base64
import concurrent.futures
import json
import numpy as np
import random
import requests
import subprocess
import sys
import threading
import time
import torch
import traceback
import queue

# GLOBAL #
sys.stdout.reconfigure(line_buffering=True)
app = FastAPI()
DEVICE = torch.device('mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu')
modality_num_bands = None
datamodule = None
model = None
modality_performance = None
sam2_segmenter = None
training_queue = queue.Queue()

def get_modality_weights(modality_performance):
    modality_accuracies = {modality: stats['correct'] / stats['total'] if stats['total'] else 0 for modality, stats in modality_performance.items()}
    accuracy_sum = sum(modality_accuracies.values())

    if accuracy_sum > 0:
        modality_weights = {modality: accuracy / accuracy_sum for modality, accuracy in modality_accuracies.items()}
    else:
        modality_weights = {modality: 1 / len(modality_accuracies) for modality in modality_accuracies}

    return modality_weights

async def run_train(data):
    global model

    mode = data['mode']

    if mode in ['Local', 'Docker']:
        # update patch labels
        patch_labels = {int(k): v for k, v in data['patch_labels'].items()}
        datamodule.update_labels(patch_labels)

        # update modality weights
        current_batch_patch_ids = [int(patch_id) for patch_id in data['current_batch_patch_ids']]
        labeled_batch_patch_ids = [patch_id for patch_id in current_batch_patch_ids if patch_labels[patch_id] != -1]

        if labeled_batch_patch_ids:
            last_batch_dataloader = DataLoader(Subset(datamodule.dataset, labeled_batch_patch_ids), batch_size=len(labeled_batch_patch_ids))
            model.to(DEVICE).eval()

            with torch.no_grad():
                for patch_ids, patch_dict, labels in last_batch_dataloader:
                    for modality in modality_performance:
                        modality_patches = patch_dict[modality]
                        valid = modality_patches.any(dim=(1,2,3))

                        if valid.any():
                            valid_patches = modality_patches[valid].to(DEVICE)
                            valid_labels = labels[valid].to(DEVICE)
                            logits = model.model.decoders.decoders[modality](model.model.encoders.encoders[modality](valid_patches))
                            predictions = (logits > 0).long()
                            modality_performance[modality]['correct'] += (predictions == valid_labels).sum().item()
                            modality_performance[modality]['total'] += valid.sum().item()

        modality_weights = get_modality_weights(modality_performance)
        yield json.dumps({'modality_performance': modality_performance, 'modality_weights': modality_weights}) + '\n'

        # train model
        trainer = Trainer(max_epochs=10, log_every_n_steps=1, callbacks=[TrainingProgressCallback()], accelerator='mps' if DEVICE.type == 'mps' else 'auto', devices=1) # resets trainer
        model = Model(modality_num_bands, modality_weights).to(DEVICE) # resets model
        threading.Thread(target=trainer.fit, args=(model, datamodule.labeled_dataloader())).start()

        while True:
            progress = training_queue.get()

            if progress:
                yield json.dumps(progress) + '\n'
            else:
                break

        yield json.dumps({'status': 'Model trained'}) + '\n'  # trains model on labeled patches
    elif mode == 'Remote':
        response = requests.post('http://localhost:9000/train', json=data)

class TrainingProgressCallback(Callback):
    def on_train_batch_end(self, trainer, pl_module, outputs, batch, batch_idx):
        training_queue.put({'epoch': trainer.current_epoch, 'batch': batch_idx + 1, 'num_epochs': trainer.max_epochs, 'num_batches': trainer.num_training_batches})

    def on_train_end(self, trainer, pl_module):
        training_queue.put(None)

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

        socket_path = f'/tmp/ssh_mux_{remote_host}_22_{username}'
        remote_dir = f'geolabel_{project_name}'
        ssh_command = ['ssh', '-S', socket_path, f'{username}@{remote_host}']
        rsync_command = ['rsync', '-avz', '-e', f'ssh -S {socket_path}']

        # Run the Expect script to establish the master SSH socket
        yield json.dumps({'step': 'Logging into the remote server...'}) + '\n'
        subprocess.run(['./ssh.exp', username, remote_host, password, two_fa_code, project_name], check=True)

        # Create the remote directory
        yield json.dumps({'step': 'Creating the remote directory...'}) + '\n'
        subprocess.run(ssh_command + ['mkdir', '-p'] + [f'{remote_dir}/data/{site}' for site in data['patch_paths']], check=True)

        # Rsync files
        yield json.dumps({'step': 'Copying files to the remote server...'}) + '\n'

        paths_to_copy = [data['metadata_path'], data['statistics_path'], 'app_remote.py', 'app_utils.py', 'RemoteDockerfile', 'run_remote_container.sh']

        for site in data['patch_paths']:
            paths_to_copy.extend([data['patch_paths'][site]] + data['tiff_paths'][site])

        print(paths_to_copy)

        def copy_site_data(site):
            site_files = [data['patch_paths'][site]] + data['tiff_paths'][site]
            subprocess.run(rsync_command + site_files + [f'{username}@{remote_host}:{remote_dir}/data/{site}'], check=True)

        with concurrent.futures.ThreadPoolExecutor() as executor:
            futures = [executor.submit(subprocess.run, rsync_command + [data['metadata_path'], data['statistics_path'], 'app_remote.py', 'app_utils.py', 'RemoteDockerfile', 'run_remote_container.sh', f'{username}@{remote_host}:~/{remote_dir}/'], check=True),
                       *[executor.submit(copy_site_data, site) for site in data['patch_paths']]]

            for future in concurrent.futures.as_completed(futures):
                future.result()  # re-raises any subprocess errors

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

@app.post('/setup')
async def setup(request: Request):
    global datamodule, modality_num_bands, modality_performance, model, sam2_segmenter

    data = await request.json()
    datamodule = GeoLABELDataModule(data['metadata_path'], data['patch_paths'], data['statistics'])
    metadata = json.load(open(data['metadata_path']))
    modality_num_bands = {tiff_data['modality']: len(tiff_data['selected_bands']) for tiff_data in metadata[list(metadata.keys())[0]]['tiffs'].values()}

    if 'modality_performance' in data:
        modality_performance = data['modality_performance']
        modality_weights = get_modality_weights(modality_performance)
    else:
        modality_performance = {modality: {'correct': 0, 'total': 0} for modality in modality_num_bands}
        modality_weights = {modality: 1 / len(modality_num_bands) for modality in modality_num_bands}

    model = Model(modality_num_bands, modality_weights).to(DEVICE) # initializes model
    sam2_segmenter = SAM2ImagePredictor.from_pretrained('facebook/sam2-hiera-tiny', device=str(DEVICE))

    return {'status': 'Setup complete'}

@app.post('/get_batch')
async def get_batch(request: Request):
    data = await request.json()
    mode = data['mode']

    async def run_get_batch():
        if mode in ['Local', 'Docker']:
            result = get_batch_patch_ids(data['active_learning_strategy'], data['unlabeled_patch_ids'], data.get('unlabeled_patch_ranks'), model, datamodule)

            if isinstance(result, list):
                yield json.dumps({'batch_patch_ids': result}) + '\n'
            else:
                for line in result:
                    yield line
        elif mode == 'Remote':
            response = requests.post('http://localhost:9000/get_batch', json=data, stream=True)

            for line in response.iter_lines():
                if line:
                    result = json.loads(line.decode('utf-8'))

                    # if 'batch_patch_ids' in data:
                    #     yield json.dumps({'batch_patch_ids': data['batch_patch_ids']}) + '\n'
            # batch_patch_ids = response.json()['batch_patch_ids']
            # yield json.dumps({'batch_patch_ids': response.json()['batch_patch_ids']}) + '\n'

    return StreamingResponse(run_get_batch(), media_type='application/x-ndjson')

@app.post('/train')
async def train(request: Request):
    data = await request.json()

    async def stream():
        async for msg in run_train(data):
            yield msg if isinstance(msg, str) else json.dumps(msg) + '\n'

    return StreamingResponse(stream(), media_type='application/x-ndjson')

@app.post('/classify')
async def classify(request: Request):
    global model

    data = await request.json()

    async def stream():
        global model

        async for msg in run_train(data):
            yield msg if isinstance(msg, str) else json.dumps(msg) + '\n'

        predictions = {}
        num_processed_patches = 0
        num_unlabeled_patches = len(datamodule.unlabeled_ids)
        model.eval()

        with torch.no_grad():
            for patch_ids, patch_dict, _ in datamodule.unlabeled_dataloader():
                patch_dict = {modality: modality_patches.to(DEVICE) for modality, modality_patches in patch_dict.items()}
                probabilities = torch.sigmoid(model(patch_dict))

                for patch_id, probability in zip(patch_ids, probabilities):
                    predictions[patch_id.item()] = probability.item()
                    num_processed_patches += 1
                    yield json.dumps({'progress': round(num_processed_patches / num_unlabeled_patches * 100)}) + '\n'

        yield json.dumps({'predictions': predictions}) + '\n'

    return StreamingResponse(stream(), media_type='application/x-ndjson')

@app.post('/segment')
async def segment(request: Request):
    global sam2_segmenter

    data = await request.json()
    image = Image.open(BytesIO(base64.b64decode(data['image'])))
    point = np.array([data['point']], dtype=np.float32) # [x, y]

    if image.mode == 'L':
        normalized = np.array(image, dtype=np.uint8).astype(np.float32) / 255
        rgba = cm.turbo(normalized)
        image = (rgba[..., :3] * 255).astype(np.uint8)
    else:
        image = np.array(image.convert('RGB'))

    print(
            f"[segment] dtype={image.dtype} shape={image.shape} "
            f"min={image.min()} max={image.max()} mean={image.mean():.1f} point={point.tolist()}"
        )
    # What SAM actually sees (compare to your QGIS debug PNG)
    Image.fromarray(image).save('/tmp/sam_received.png')
    debug = Image.fromarray(image)
    draw = ImageDraw.Draw(debug)
    x, y = float(point[0, 0]), float(point[0, 1])
    r = 6
    draw.ellipse((x - r, y - r, x + r, y + r), outline=(255, 0, 255), width=2)
    draw.line((x - r - 2, y, x + r + 2, y), fill=(255, 0, 255), width=2)
    draw.line((x, y - r - 2, x, y + r + 2), fill=(255, 0, 255), width=2)
    debug.save('/tmp/sam_received_with_point.png')
    # END OF DEBUG

    with torch.inference_mode():
        sam2_segmenter.set_image(image)
        masks, scores, _ = sam2_segmenter.predict(point_coords=point, point_labels=np.array([1]), multimask_output=False)

    mask = masks[0].astype(bool)


    # Overlay mask + prompt on the image SAM used
    overlay = image.astype(np.float32).copy()
    color = np.array([255, 0, 255], dtype=np.float32)  # magenta
    alpha = 0.45
    overlay[mask] = (1.0 - alpha) * overlay[mask] + alpha * color
    debug = Image.fromarray(overlay.astype(np.uint8))
    draw = ImageDraw.Draw(debug)
    x, y = float(point[0, 0]), float(point[0, 1])
    r = 6
    draw.ellipse((x - r, y - r, x + r, y + r), outline=(0, 255, 255), width=2)
    draw.line((x - r - 2, y, x + r + 2, y), fill=(0, 255, 255), width=2)
    draw.line((x, y - r - 2, x, y + r + 2), fill=(0, 255, 255), width=2)
    debug.save('/tmp/sam_received_with_mask.png')

    polygons, n = ndimage.label(mask)
    mask = polygons == polygons[int(round(point[0, 1])), int(round(point[0, 0]))]
    mask = binary_fill_holes(mask)
    polygon = next(geometry for geometry, value in features.shapes(mask.astype(np.uint8), mask=mask) if value == 1)

    return {'polygon': polygon, 'score': scores[0].item()}
