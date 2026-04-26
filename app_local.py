from fastapi import FastAPI, Request
import random
import subprocess

app = FastAPI()

# ENDPOINTS #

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
    socket_path = f'/tmp/ssh_mux_{remote_host}_22_{username}'
    remote_dir = f'geolabel_{project_name}'

    # Run the Expect script to establish the master SSH socket
    subprocess.run(['./ssh.exp', username, remote_host, password, two_fa_code, project_name], check=True)

    # Rsync files
    subprocess.run(['rsync', '-avz', '-e', f'ssh -S {socket_path}', 'app_remote.py', 'RemoteDockerfile', 'run_remote_container.sh', f'{username}@{remote_host}:~/{remote_dir}/'], check=True)

    # Submit job
    sbatch_script = f'cd {remote_dir} && sbatch run_remote_container.sh && while [ ! -s remote_container.out ]; do sleep 1; done && head -n 1 remote_container.out'
    sbatch_result = subprocess.run(['ssh', '-S', socket_path, f'{username}@{remote_host}', sbatch_script], capture_output=True, text=True, check=True).stdout.strip().split('\n')
    job_id = sbatch_result[0].split()[-1]
    compute_node = sbatch_result[1].strip()

    # Open SSH tunnel to the compute node
    subprocess.run(['ssh', '-S', socket_path, '-O', 'forward', '-L', f'9000:{compute_node}:8000', f'{username}@{remote_host}'], check=True)

    return {'status': 'SSH login successful!', 'result': f'Tunnel opened to compute node {compute_node}', 'job_id': job_id}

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
