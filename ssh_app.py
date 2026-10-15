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
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

# GLOBAL #
app = FastAPI()
remote_session = None
remote_login_data = None
awaiting_remote_base_dir = False
default_remote_base_dir = None
job_id = None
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

    def _auth_publickey(self):
        # SSH agent
        try:
            agent = paramiko.Agent()
            for key in agent.get_keys():
                try:
                    self.transport.auth_publickey(self.username, key)
                    if self.transport.is_authenticated():
                        return
                except paramiko.AuthenticationException:
                    continue
        except Exception:
            pass
        # Default key files
        key_loaders = [
            (paramiko.Ed25519Key, os.path.expanduser('~/.ssh/id_ed25519')),
            (paramiko.RSAKey, os.path.expanduser('~/.ssh/id_rsa')),
            (paramiko.ECDSAKey, os.path.expanduser('~/.ssh/id_ecdsa')),
        ]
        for key_cls, path in key_loaders:
            if not os.path.isfile(path):
                continue
            try:
                key = key_cls.from_private_key_file(path)
            except paramiko.PasswordRequiredException:
                passphrase = self._ask(f'Passphrase for {path}:', echo=False)
                try:
                    key = key_cls.from_private_key_file(path, password=passphrase)
                except Exception:
                    continue
            except Exception:
                continue
            try:
                self.transport.auth_publickey(self.username, key)
                if self.transport.is_authenticated():
                    return
            except paramiko.AuthenticationException:
                continue

    def _auth_password(self):
        password = self._ask(f'Password:', echo=False)
        self.transport.auth_password(self.username, password)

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

            allowed = []

            try:
                self.transport.auth_none(self.username)
            except paramiko.BadAuthenticationType as e:
                allowed = list(e.allowed_types or [])
            except paramiko.AuthenticationException:
                pass

            # Prefer the same order as OpenSSH: publickey → keyboard-interactive → password
            if not self.transport.is_authenticated() and 'publickey' in allowed:
                try:
                    self._auth_publickey()
                except Exception:
                    pass
            if not self.transport.is_authenticated() and 'keyboard-interactive' in allowed:
                try:
                    remaining = self.transport.auth_interactive(self.username, self._interactive_handler)
                    while not self.transport.is_authenticated() and 'keyboard-interactive' in remaining:
                        remaining = self.transport.auth_interactive(self.username, self._interactive_handler)
                except Exception:
                    pass
            if not self.transport.is_authenticated() and 'password' in allowed:
                self._auth_password()
            if not self.transport.is_authenticated():
                raise paramiko.AuthenticationException(f'Authentication failed (server allows: {allowed or "unknown"})')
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
        for server in self.forward_servers:
            try:
                server.close()
            except OSError:
                pass

        self.forward_servers.clear()
        free_local_port(local_port)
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

@app.on_event('shutdown')
def close_remote_session():
    cancel_job()

    if remote_session is not None:
        remote_session.close()

def cancel_job():
    global job_id

    if job_id and remote_session is not None and remote_session.is_active():
        remote_session.run(f'scancel {shlex.quote(str(job_id))}')
        job_id = None

def free_local_port(port):
    """Stop whatever is listening on a `port` (cross-platform)."""

    pids = set()

    if sys.platform == 'win32':
        try:
            out = subprocess.check_output(['netstat', '-ano', '-p', 'tcp'], text=True, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except (subprocess.CalledProcessError, FileNotFoundError):
            return

        suffix = f':{port}'

        for line in out.splitlines():
            parts = line.split()

            if (len(parts) >= 5 and parts[0].upper() == 'TCP' and parts[3].upper() == 'LISTENING' and (parts[1].endswith(suffix) or parts[1].endswith(']' + suffix))):
                pids.add(parts[-1])

        for pid in pids:
            subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        # macOS / Linux
        try:
            out = subprocess.check_output(['lsof', '-ti', f'tcp:{port}', f'-sTCP:LISTEN'], text=True, stderr=subprocess.DEVNULL)
            pids.update(p.strip() for p in out.splitlines() if p.strip())
        except (subprocess.CalledProcessError, FileNotFoundError):
            try:
                # Linux fallback when lsof is missing
                out = subprocess.check_output(['fuser', f'{port}/tcp'], text=True, stderr=subprocess.STDOUT)
                pids.update(p for p in out.replace(':', ' ').split() if p.isdigit())
            except (subprocess.CalledProcessError, FileNotFoundError):
                return

        me = os.getpid()
        targets = []
        for pid in pids:
            try:
                pid_i = int(pid)
            except ValueError:
                continue
            if pid_i != me:
                targets.append(pid_i)
        def alive(pid_i):
            try:
                os.kill(pid_i, 0)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
        for pid_i in targets:
            try:
                os.kill(pid_i, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.time() + 3
        while time.time() < deadline and any(alive(p) for p in targets):
            time.sleep(0.1)
        for pid_i in targets:
            if alive(pid_i):
                try:
                    os.kill(pid_i, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    time.sleep(0.3)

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

    if saved:
        yield from remote_setup(remote_login_data)
        return

    default_remote_base_dir = remote_session.run('pwd').strip()
    awaiting_remote_base_dir = True

    yield json.dumps({
        'prompt': 'Base directory for the remote project folder:',
        'echo': True,
        'default_remote_base_dir': default_remote_base_dir
    }) + '\n'

def remote_setup(data):
    global job_id

    base_dir = data['remote_base_dir'].strip() or default_remote_base_dir
    remote_dir = f"{base_dir}/geolabel_{data['project_name']}"

    yield json.dumps({'step': 'Copying files to the remote server...', 'progress': 0}) + '\n'
    remote_session.run('mkdir -p ' + ' '.join(shlex.quote(f'{remote_dir}/data/{site}') for site in data['patch_paths'])) # create the remote directory
    uploads = [
        (path, f'{remote_dir}/{os.path.basename(path)}', False)
        for path in [
            data['statistics_path'],
            'backend_app.py',
            'datamodule.py',
            'dataset.py',
            'model.py',
            'run_remote_backend.sh'
        ]
    ]

    for site in data['patch_paths']:
        uploads.append((data['patch_paths'][site], f'{remote_dir}/data/{site}/{os.path.basename(data["patch_paths"][site])}', False))
        uploads.extend((tiff, f'{remote_dir}/data/{site}/{os.path.basename(tiff)}', True) for tiff in data['tiff_paths'][site])

    with open(data['metadata_path']) as f:
        metadata = json.load(f)

    remote_metadata = {site: {'tiffs': {f'{remote_dir}/data/{site}/{os.path.basename(src)}': tiff_data for src, tiff_data in site_data['tiffs'].items()}} for site, site_data in metadata.items()}

    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as tmp:
        json.dump(remote_metadata, tmp)

    uploads.append((tmp.name, f'{remote_dir}/metadata.json', False))
    total = len(uploads)
    done = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(remote_session.upload, *upload) for upload in uploads]

        for future in concurrent.futures.as_completed(futures):
            future.result()
            done += 1
            percent = int(done / total * 100)
            yield json.dumps({'step': 'Copying files to the remote server...', 'progress': percent}) + '\n'

    os.remove(tmp.name)
    partition = remote_session.run(r'''
    # Prefer default (*) GPU partition (ignore idle count)
    PART=$(sinfo -h -o "%P %G" | awk '$2 != "(null)" && $1 ~ /\*$/ {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) {print $1; exit}}')
    # Else: first idle GPU partition (%A alone — avoid mixing with %a)
    [ -n "$PART" ] || PART=$(sinfo -h -o "%P %G %A" | awk '$2 != "(null)" {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) {split($3,a,"/"); if (a[2]+0 > 0) print $1}}' | sort -u | head -n1)
    # Else: any GPU partition
    [ -n "$PART" ] || PART=$(sinfo -h -o "%P %G" | awk '$2 != "(null)" {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) print $1}' | sort -u | head -n1)
    printf '%s' "$PART"
    ''').strip()
    # partition = remote_session.run(r'''
    # PART=$(sinfo -h -o "%P %G %a %A" | awk '$2 != "(null)" && $3 == "up" {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) {split($4,a,"/"); if (a[2]+0 > 0) print $1}}' | sort -u | head -n1)
    # [ -n "$PART" ] || PART=$(sinfo -h -o "%P %G" | awk '$2 != "(null)" {gsub(/\*$/,"",$1); if ($1 !~ /requeue/) print $1}' | sort -u | head -n1)
    # printf '%s' "$PART"
    # ''').strip() # gets the first idle GPU partition if there is one, otherwise gets the first partition

    if not partition:
        yield json.dumps({'error': 'No GPU partitions found'}) + '\n'
        return

    yield json.dumps({'step': f'Submitting job to the {partition} partition on the remote machine...', 'partition': partition}) + '\n'
    job_id = remote_session.run(f'cd {shlex.quote(remote_dir)} && rm -f remote_backend.out && sbatch --parsable -p {shlex.quote(partition)} run_remote_backend.sh').strip().split(';')[0]
    yield json.dumps({'step': f'Waiting for job {job_id} to start...', 'job_id': job_id}) + '\n'
    # compute_node = remote_session.run(
    #     f'while :; do '
    #     f'line=$(squeue -j {shlex.quote(job_id)} -h -o "%T %N"); '
    #     f'[ -z "$line" ] && exit 1; '
    #     f'state=${{line%% *}}; node=${{line#* }}; '
    #     f'if [ "$state" = RUNNING ] && [ -n "$node" ] && [ "$node" != "(null)" ]; then '
    #     f'printf "%s" "${{node%%,*}}"; exit 0; fi; '
    #     f'sleep 1; done'
    # ).strip()
    # compute_node = remote_session.run(f'cd {shlex.quote(remote_dir)} && while [ ! -s remote_backend.out ]; do sleep 1; done && head -n 1 remote_backend.out').strip()

    while True:
        # line = remote_session.run(f'squeue -j {shlex.quote(job_id)} -h -o "%T %N"').strip()
        # if not line:
        #     yield json.dumps({'error': f'Job {job_id} left the queue before a compute node was known'}) + '\n'
        #     return

        # state, _, node = line.partition(' ')
        # node = node.strip()
        # if state == 'RUNNING' and node and node != '(null)':
        #     compute_node = node.split(',')[0]
        #     break
        compute_node = remote_session.run(f'head -n 1 {shlex.quote(remote_dir)}/remote_backend.out 2>/dev/null || true').strip()

        if compute_node:
            break

        yield json.dumps({'step': f'Waiting for job {job_id} to start...'}) + '\n'
        time.sleep(1)

    yield json.dumps({'step': f'Setting up the remote server on compute node {compute_node}...', 'compute_node': compute_node}) + '\n'

    remote_session.forward(BACKEND_APP_PORT, compute_node, BACKEND_APP_PORT)

    while True:
        try:
            if requests.get(f'http://localhost:{BACKEND_APP_PORT}/', timeout=5).ok:
                break
        except Exception:
            pass

        yield json.dumps({'step': f'Setting up the remote server on compute node {compute_node}...'}) + '\n'
        time.sleep(1)

    yield json.dumps({'status': 'SSH tunnel successful!', 'remote_base_dir': base_dir, 'remote_dir': remote_dir}) + '\n'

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

        # yield json.dumps({'step': 'Logging into the remote server...'}) + '\n'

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
