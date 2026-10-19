# IMPORTS #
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
torch.set_float32_matmul_precision('high')
app = FastAPI()
DEVICE = torch.device('mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu')
modality_num_bands = None
datamodule = None
model = None
modality_performance = None
sam2_segmenter = None
training_queue = queue.Queue()

def get_batch_patch_ids(active_learning_strategy, unlabeled_patch_ids, unlabeled_patch_ranks=None, model=None, datamodule=None):
    batch_size = min(8, len(unlabeled_patch_ids))

    if active_learning_strategy == 'Random':
        return random.sample(unlabeled_patch_ids, batch_size) # random sampling
    elif active_learning_strategy == 'Heuristic':
        pairs = list(zip(unlabeled_patch_ids, unlabeled_patch_ranks))
        pairs.sort(key=lambda x: x[1]) # sorting by ranks
        return [patch_id for patch_id, _ in pairs[:batch_size]]
    elif active_learning_strategy in ['Uncertainty', 'Certainty']:
        device = next(model.parameters()).device

        def generate():
            predictions = {}
            num_processed_patches = 0
            num_unlabeled_patches = len(datamodule.unlabeled_ids)
            model.eval()

            with torch.no_grad():
                for patch_ids, patch_dict, _ in datamodule.unlabeled_dataloader():
                    patch_dict = {modality: modality_patches.to(device) for modality, modality_patches in patch_dict.items()}
                    logits = model(patch_dict)

                    for patch_id, logit in zip(patch_ids, logits):
                        predictions[patch_id.item()] = logit.item()
                        num_processed_patches += 1
                        yield json.dumps({'progress': round(num_processed_patches / num_unlabeled_patches * 100)}) + '\n'

            if active_learning_strategy == 'Uncertainty':
                ranked = sorted(predictions.items(), key=lambda x: abs(x[1])) # sorts logits from lowest magnitude (most uncertain) to highest magnitude (least uncertain)
            else:
                ranked = sorted(predictions.items(), key=lambda x: x[1], reverse=True) # sorts logits from highest to lowest

            batch_patch_ids = [patch_id for patch_id, _ in ranked[:batch_size]]
            yield json.dumps({'batch_patch_ids': batch_patch_ids}) + '\n'

        return generate()
    elif active_learning_strategy == 'MultimodAL':
        device = next(model.parameters()).device

        def generate():
            pairs = list(zip(unlabeled_patch_ids, unlabeled_patch_ranks))
            pairs.sort(key=lambda x: x[1]) # sorting by ranks
            i = 0
            batch_patch_ids = []
            model.eval()

            while len(batch_patch_ids) < batch_size:
                patch_id = pairs[i][0]

                with torch.no_grad():
                    _, patch_dict, _ = datamodule.dataset[patch_id]
                    patch_dict_tensor = default_collate([patch_dict])
                    patch_dict = {modality: modality_patches.to(device) for modality, modality_patches in patch_dict_tensor.items()}
                    logit = model(patch_dict)
                    prediction = torch.sigmoid(logit).item()

                classification = np.random.binomial(1, prediction)
                i += 1

                if classification == 1:
                    batch_patch_ids.append(patch_id)
                    yield json.dumps({'progress': round(len(batch_patch_ids) / batch_size * 100)}) + '\n'

                if i == len(pairs):
                    break

            yield json.dumps({'batch_patch_ids': batch_patch_ids}) + '\n'

        return generate()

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
    trainer = Trainer(max_epochs=10, log_every_n_steps=1, callbacks=[TrainingProgressCallback()], logger=False, enable_checkpointing=False, accelerator='mps' if DEVICE.type == 'mps' else 'auto', devices=1) # resets trainer
    model = Model(modality_num_bands, modality_weights).to(DEVICE) # resets model
    threading.Thread(target=trainer.fit, args=(model, datamodule.labeled_dataloader())).start()

    while True:
        progress = training_queue.get()

        if progress:
            yield json.dumps(progress) + '\n'
        else:
            break

    yield json.dumps({'status': 'Model trained'}) + '\n'  # trains model on labeled patches

class TrainingProgressCallback(Callback):
    def on_train_batch_end(self, trainer, pl_module, outputs, batch, batch_idx):
        training_queue.put({'epoch': trainer.current_epoch, 'batch': batch_idx + 1, 'num_epochs': trainer.max_epochs, 'num_batches': trainer.num_training_batches})

    def on_train_end(self, trainer, pl_module):
        training_queue.put(None)

# ENDPOINTS #

@app.get('/')
def root():
    return {'status': 'The backend is online!'}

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

    async def run_get_batch():
        result = get_batch_patch_ids(data['active_learning_strategy'], data['unlabeled_patch_ids'], data.get('unlabeled_patch_ranks'), model, datamodule)

        if isinstance(result, list):
            yield json.dumps({'batch_patch_ids': result}) + '\n'
        else:
            for line in result:
                yield line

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
    try:
        global sam2_segmenter

        if sam2_segmenter is None:
            sam2_segmenter = SAM2ImagePredictor.from_pretrained('facebook/sam2-hiera-tiny', device=str(DEVICE))

        data = await request.json()
        image = Image.open(BytesIO(base64.b64decode(data['image'])))
        point = np.array([data['point']], dtype=np.float32) # [x, y]

        if image.mode == 'L':
            normalized = np.array(image, dtype=np.uint8).astype(np.float32) / 255
            rgba = cm.turbo(normalized)
            image = (rgba[..., :3] * 255).astype(np.uint8)
        else:
            image = np.array(image.convert('RGB'))

        print(f'[segment] dtype={image.dtype} shape={image.shape} min={image.min()} max={image.max()} mean={image.mean():.1f} point={point.tolist()}')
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
    except Exception as e:
        traceback.print_exc()
        from fastapi.responses import JSONResponse
        return JSONResponse(
            status_code=500,
            content={'detail': f'{type(e).__name__}: {e}', 'traceback': traceback.format_exc()},
        )