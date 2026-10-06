# IMPORTS #

from app_utils import get_batch_patch_ids
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
import json

# GLOBAL #
app = FastAPI()
datamodule = None
model = None

# ENDPOINTS #

@app.get('/')
def root():
    return {'status': 'The remote backend is online!', 'torch': torch.__version__, 'cuda': torch.version.cuda, 'cuda_available': torch.cuda.is_available(), 'device_count': torch.cuda.device_count()}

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
