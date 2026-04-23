from fastapi import FastAPI, Request
import random
import subprocess

app = FastAPI()

@app.get('/')
def root():
    return {'status': 'The local backend is online!'}

@app.post('/ssh_login')
async def ssh_login(request: Request):
    data = await request.json()
    username = data['username']
    remote_host = data['remote_host']
    password = data['password']
    two_fa_code = data['two_fa_code']
    project_name = data['project_name']
    result = subprocess.run(['./ssh.exp', username, remote_host, password, two_fa_code, project_name], capture_output=True, text=True, check=True)

    return {'status': 'SSH login successful!', 'result': result.stdout}

@app.post('/get_batch')
async def get_batch(request: Request):
    data = await request.json()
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

    return {'batch_patch_ids': batch_patch_ids, 'unlabeled_patch_ids_length': len(unlabeled_patch_ids)} # returns the batch patch IDs in a JSON response
