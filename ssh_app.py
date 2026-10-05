"""
SSH gateway for GeoLABEL Remote mode.
Handles login, file upload, job submission, and the tunnel to the compute node.
Run: uvicorn ssh_app:app --host 127.0.0.1 --port 9000
"""

# IMPORTS #
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
import concurrent.futures
import json
import os
import paramiko
import queue
import requests
import select
import shlex
import socket
import threading
import time

# GLOBAL #
app = FastAPI()
remote_session = None
remote_login_data = None
awaiting_remote_base_dir = False
default_remote_base_dir = None
BACKEND_APP_PORT = 8000  # local tunnel port + remote container port
ANSWER_TIMEOUT = 300

# CLASSES #
class RemoteSession:
    def __init__(self, username, remote_host, port=22):
        self.username = username
        self.remote_host = remote_host
        self.port = port
        self.transport = None
        self.events = queue.Queue()
        self.answers = queue.Queue()
        self.forward_servers = []

    # AUTHENTICATION #
    def start(self):
        threading.Thread(target=self._connect, daemon=True).start()

    def next_event(self):
        return self.events.get(timeout=ANSWER_TIMEOUT + 60)

    def respond(self, text):
        self.answers.put(text)

    def _ask(self, text, echo=False):
        self.events.put({'prompt': text, 'echo': echo})

        try:
            return self.answers.get(timeout=ANSWER_TIMEOUT)
        except queue.Empty:
            raise TimeoutError('Timed out waiting for a response')

    def _interactive_handler(self, title, instructions, prompt_list):
        header = '\n'.join(s.strip() for s in (title, instructions) if s and s.strip())
        replies = []

        for i, (prompt, echo) in enumerate(prompt_list):
            text = f'{header}\n{prompt}' if header and i == 0 else prompt
            replies.append(self._ask(text.strip(), echo))

        return replies

    def _connect(self):
        try:
            self.transport = paramiko.Transport((self.remote_host, self.port))
            self.transport.set_keepalive(60)
            self.transport.auth_timeout = ANSWER_TIMEOUT
            self.transport.start_client(timeout=30)

            remaining = self.transport.auth_interactive(self.username, self._interactive_handler)

            while not self.transport.is_authenticated() and 'keyboard-interactive' in remaining:
                remaining = self.transport.auth_interactive(self.username, self._interactive_handler)

            if not self.transport.is_authenticated():
                raise paramiko.AuthenticationException('Authentication failed')

            self.events.put({'ok': True})
        except Exception as e:
            self.close()
            self.events.put({'error': str(e) or type(e).__name__})

    def is_active(self):
        return self.transport is not None and self.transport.is_active() and self.transport.is_authenticated()

    # COMMANDS #
    def run(self, command):
        channel = self.transport.open_session()
        channel.exec_command(command)
        stdout = channel.makefile('rb').read().decode()
        stderr = channel.makefile_stderr('rb').read().decode()
        status = channel.recv_exit_status()
        channel.close()

        if status != 0:
            raise RuntimeError(f'{command!r} failed ({status}): {stderr.strip() or stdout.strip()}')

        return stdout

    def upload(self, local_path, remote_path, skip_if_same_size=False):
        sftp = paramiko.SFTPClient.from_transport(self.transport)

        try:
            if skip_if_same_size:
                try:
                    if sftp.stat(remote_path).st_size == os.path.getsize(local_path):
                        return
                except FileNotFoundError:
                    pass

            sftp.put(local_path, remote_path)
        finally:
            sftp.close()

    # PORT FORWARDING #
    def forward(self, local_port, dest_host, dest_port):
        server = socket.create_server(('127.0.0.1', local_port))
        self.forward_servers.append(server)

        def accept_loop():
            while True:
                try:
                    client, addr = server.accept()
                except OSError:
                    return
                threading.Thread(target=self._pipe, args=(client, addr, dest_host, dest_port), daemon=True).start()

        threading.Thread(target=accept_loop, daemon=True).start()

    def _pipe(self, client, addr, dest_host, dest_port):
        try:
            channel = self.transport.open_channel('direct-tcpip', (dest_host, dest_port), addr)
        except Exception:
            client.close()
            return

        with client, channel:
            while True:
                readable, _, _ = select.select([client, channel], [], [])

                if client in readable:
                    data = client.recv(65536)
                    if not data:
                        break
                    channel.sendall(data)

                if channel in readable:
                    data = channel.recv(65536)
                    if not data:
                        break
                    client.sendall(data)

    def close(self):
        for server in self.forward_servers:
            server.close()

        self.forward_servers.clear()

        if self.transport:
            self.transport.close()

# ROUTES #
@app.get('/')
def root():
    return {'status': 'The SSH gateway is online!'}

def coordinate_login():
    event = remote_session.next_event()

    if 'prompt' in event:
        yield json.dumps({'prompt': event['prompt'], 'echo': event['echo']}) + '\n'
    elif 'error' in event:
        yield json.dumps({'error': event['error']}) + '\n'
    else:
        yield from ask_remote_base_dir()

def ask_remote_base_dir():
    global awaiting_remote_base_dir, default_remote_base_dir

    saved = (remote_login_data.get('remote_base_dir') or '').strip()
    default_remote_base_dir = saved or remote_session.run('pwd').strip()
    awaiting_remote_base_dir = True

    yield json.dumps({
        'prompt': 'Base directory for the project folder on the remote server:',
        'echo': True,
        'default_remote_base_dir': default_remote_base_dir
    }) + '\n'

def remote_setup(data):
    base_dir = data['remote_base_dir'].strip() or default_remote_base_dir
    remote_dir = f"{base_dir}/geolabel_{data['project_name']}"

    yield json.dumps({'step': 'Copying files to the remote server...', 'progress': 0}) + '\n'
    remote_session.run('mkdir -p ' + ' '.join(shlex.quote(f'{remote_dir}/data/{site}') for site in data['patch_paths'])) # create the remote directory
    uploads = [
        (path, f'{remote_dir}/{os.path.basename(path)}', False)
        for path in [
            data['metadata_path'],
            data['statistics_path'],
            'backend_app.py',
            'datamodule.py',
            'dataset.py',
            'model.py',
            'app_utils.py',
            'run_remote_backend.sh',
        ]
    ]

    for site in data['patch_paths']:
        uploads.append((data['patch_paths'][site], f'{remote_dir}/data/{site}/{os.path.basename(data["patch_paths"][site])}', False))
        uploads.extend((tiff, f'{remote_dir}/data/{site}/{os.path.basename(tiff)}', True) for tiff in data['tiff_paths'][site])

    total = len(uploads)
    done = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(remote_session.upload, *upload) for upload in uploads]

        for future in concurrent.futures.as_completed(futures):
            future.result()
            done += 1
            percent = int(done / total * 100)
            yield json.dumps({'step': 'Copying files to the remote server...', 'progress': percent}) + '\n'

    partitions = remote_session.run(r'''sinfo -h -o "%P %G" | awk '$2 != "(null)" {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) print $1}' | sort -u | paste -sd, -''').strip()
    yield json.dumps({'step': f'GPU partitions', 'partitions': partitions}) + '\n'

    if not partitions:
        yield json.dumps({'error': 'No GPU partitions found'}) + '\n'
        return

    yield json.dumps({'step': 'Submitting job to the remote server...'}) + '\n'
    try:
        sbatch_script = (
            f'cd {shlex.quote(remote_dir)} && rm -f remote_backend.out && '
            f'sbatch -p {shlex.quote(partitions)} run_remote_backend.sh && '
            f'while [ ! -s remote_backend.out ]; do sleep 1; done && '
            f'head -n 1 remote_backend.out'
        )
        sbatch_result = remote_session.run(sbatch_script).strip().split('\n')
        job_id = sbatch_result[0].split()[-1]
        compute_node = sbatch_result[1].strip()
    except Exception as e:
        yield json.dumps({'error': str(e)}) + '\n'
        return

    yield json.dumps({'step': 'Opening tunnel to the compute node...'}) + '\n'
    remote_session.forward(BACKEND_APP_PORT, compute_node, BACKEND_APP_PORT)

    yield json.dumps({'step': 'Setting up the remote server...'}) + '\n'

    while True:
        try:
            if requests.get(f'http://localhost:{BACKEND_APP_PORT}/', timeout=5).ok:
                break
        except Exception:
            pass
        time.sleep(1)

    yield json.dumps({
        'status': 'SSH login successful!',
        'job_id': job_id,
        'compute_node': compute_node,
        'remote_base_dir': base_dir
    }) + '\n'

@app.post('/ssh_login')
async def ssh_login(request: Request):
    global remote_login_data

    remote_login_data = await request.json()

    def run_login():
        global remote_session

        # Check if the remote session is already authenticated and active
        if remote_session is not None and remote_session.username == remote_login_data['username'] and remote_session.remote_host == remote_login_data['remote_host'] and remote_session.is_active():
            yield from remote_setup(remote_login_data)
            return

        # Close the remote session if it is already active
        if remote_session:
            remote_session.close()

        yield json.dumps({'step': 'Logging into the remote server...'}) + '\n'

        remote_session = RemoteSession(remote_login_data['username'], remote_login_data['remote_host'])
        remote_session.start()

        yield from coordinate_login()

    return StreamingResponse(run_login(), media_type='application/x-ndjson')

@app.post('/ssh_respond')
async def ssh_respond(request: Request):
    global awaiting_remote_base_dir, remote_login_data

    data = await request.json()

    def run_respond():
        global awaiting_remote_base_dir

        if awaiting_remote_base_dir:
            awaiting_remote_base_dir = False
            chosen = (data.get('response') or '').strip() or default_remote_base_dir
            remote_login_data['remote_base_dir'] = chosen
            yield from remote_setup(remote_login_data)
            return

        if remote_session is None:
            yield json.dumps({'error': 'No pending SSH login. Click Login again.'}) + '\n'
            return

        try:
            remote_session.respond(data['response'])

            yield from coordinate_login()
        except Exception as e:
            yield json.dumps({'error': str(e)}) + '\n'

    return StreamingResponse(run_respond(), media_type='application/x-ndjson')

@app.post('/ssh_cancel')
async def ssh_cancel(request: Request):
    global remote_session

    data = await request.json()

    if remote_session and remote_session.is_active():
        if data.get('job_id'):
            remote_session.run(f"scancel {shlex.quote(str(data['job_id']))}")

        remote_session.close()

    remote_session = None

    return {'status': 'ok'}
