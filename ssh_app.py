"""
SSH gateway for GeoLABEL Remote mode.
Handles login, file upload, job submission, and the tunnel to the compute node. Also runs raster tasks on the HPC (/hpc/task), e.g. statistics and patches of remote TIFFs.
Remote TIFFs are browsed, copied and shown by the RemoteRaster plugin, whose gateway is mounted here at /remoteraster and uses this login (see the end of this file).
Run: uvicorn ssh_app:app --host 127.0.0.1 --port 9000
"""

# IMPORTS #
from collections import deque
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from request_check import RequestCheck
import concurrent.futures
import io
import json
import os
import paramiko
import posixpath
import queue
import re
import requests
import select
import shlex
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid

# GLOBAL #
app = FastAPI()
TOKEN = os.environ.get('GEOLABEL_TOKEN', '') # the plugin's token for this session (see request_check.py), also the backend's on the cluster (see write_backend_token)
# RemoteRaster's gateway, mounted at /remoteraster (see the end of this file), checks its own token
app.add_middleware(RequestCheck, token=TOKEN, open_prefixes=('/remoteraster/',))
BACKEND_TOKEN_FILE = '.backend_token' # backend_app.TOKEN_FILE
remote_session = None
remote_login_data = None
awaiting_remote_base_dir = False
default_remote_base_dir = None
job_id = None
BACKEND_APP_PORT = 8000  # local tunnel port + remote container port
ANSWER_TIMEOUT = 300
REMOTE_KEY_PREFIX = 'remoteraster:' # a remote TIFF's key in the plugin's metadata: this prefix and its path on the HPC
TASKS_VENV_PYTHON = '~/.geolabel_runtime/tasks_venv/bin/python'
# Each task's Slurm job: statistics and ROI crops are single-threaded, patchify uses TASK_CPUS_BY_TASK threads; buffers stay under ~0.5 GB, and remote_tasks.py caps GDAL's cache at 512 MB
TASK_CPUS = 1
TASK_CPUS_BY_TASK = {'patchify': 32} # patchify reads blocks of each TIFF in parallel threads, one per CPU (see raster_operations._scan_blocks), each at most its share of a fixed memory budget
TASK_MEMORY = '4G'
TASK_TIME = '0-00:30'
TASK_RESOURCES = f'-n 1 -c {TASK_CPUS} --mem {TASK_MEMORY}'

def task_resources(task):
    """A task's Slurm resource options: TASK_RESOURCES, with the task's own CPUs if it has more (TASK_CPUS_BY_TASK)."""

    return f'-n 1 -c {TASK_CPUS_BY_TASK.get(task, TASK_CPUS)} --mem {TASK_MEMORY}'
TASK_SCRIPTS = ['raster_operations.py', 'remote_tasks.py', 'remote_runtime.sh', 'setup_remote_tasks_env.sh'] # uploaded to the remote project folder for tasks
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
prepared = {} # {'session', 'remote_dir', 'files', 'uploads'}: the task environment prepared on this login, so later tasks skip it
prepare_lock = threading.Lock() # one preparation at a time (e.g. the warm-up after login, and a task)
preparation_step = None # (step, done) of the preparation under way, shown by a task that waits for it
slurm = {} # {'session', 'partitions', 'places', 'left_out'}: what was learned about the cluster's partitions on this login (see slurm_places)
slurm_lock = threading.Lock() # one partition check at a time (e.g. the warm-up after login, and the backend setup)
SLURM_CHECK_JOB_NAME = 'geolabel_check' # sbatch --test-only submits nothing
PENDING_PATIENCE = 10 # seconds the backend job may wait in a partition before it's moved to the next one (only when they're tried one by one)
# sbatch's reasons for refusing a job because the user has too many submitted (e.g. "error: AssocMaxSubmitJobLimit"): only for now, so not a refusal by the partition
LIMIT_REFUSAL = 'AssocMaxSubmitJobLimit|QOSMaxSubmitJobPerUserLimit|MaxSubmitJobs|AssocGrpSubmitJobsLimit|QOSGrpSubmitJobsLimit'
# sbatch's last line when a partition refuses a job, whatever the reason
SUBMIT_REFUSAL = 'sbatch: error: (Unable to allocate resources|Batch job submission failed)'

# CLASSES #
class RemoteSession:
    def __init__(self, username, remote_host, port=22):
        self.username = username
        self.remote_host = remote_host
        self.port = port
        self.transport = None
        self.events = queue.Queue()
        self.answers = queue.Queue()
        self.forward_servers = {} # local port -> listening socket (the backend on 8000)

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
        password = self._ask('Password:', echo=False)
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

    def run_stream(self, command, data=None):
        """Runs `command`, with `data` (bytes) as its input if given, and yields its output (stdout and stderr combined) line by line as it arrives."""

        channel = self.transport.open_session()
        channel.set_combine_stderr(True)
        channel.exec_command(command)

        try:
            if data is not None:
                channel.sendall(data)
                channel.shutdown_write() # end of input

            for line in channel.makefile('rb'):
                yield line.decode(errors='replace').rstrip('\r\n')

            status = channel.recv_exit_status()
        finally:
            channel.close() # also when the caller stops reading early

        if status != 0:
            raise RuntimeError(f'{command!r} exited with status {status}')

    def upload(self, local_path, remote_path):
        """Uploads a file unless the HPC copy has the same size and modification time (copies get the local file's modification time). Returns whether it uploaded."""

        sftp = paramiko.SFTPClient.from_transport(self.transport)
        local_stat = os.stat(local_path)

        try:
            try:
                remote_stat = sftp.stat(remote_path)

                if remote_stat.st_size == local_stat.st_size and int(remote_stat.st_mtime) == int(local_stat.st_mtime):
                    return False # unchanged since the last upload
            except FileNotFoundError:
                pass

            sftp.put(local_path, remote_path)
            sftp.utime(remote_path, (int(local_stat.st_atime), int(local_stat.st_mtime)))

            return True
        finally:
            sftp.close()

    # PORT FORWARDING #
    def forward(self, local_port, dest_host, dest_port):
        """Forwards connections to 127.0.0.1:local_port through the SSH session to dest_host:dest_port, replacing any earlier forward of that local port."""

        old_server = self.forward_servers.pop(local_port, None)

        if old_server is not None:
            try:
                old_server.close()
            except OSError:
                pass

        free_local_port(local_port)
        server = socket.create_server(('127.0.0.1', local_port))
        self.forward_servers[local_port] = server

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
        for server in self.forward_servers.values():
            server.close()

        self.forward_servers.clear()

        if self.transport:
            self.transport.close()

def hpc_path_from_source(source):
    """Maps a TIFF's key in the plugin's metadata to its path on the HPC for a remote TIFF (None for a local TIFF, whose key is its file)."""

    return source[len(REMOTE_KEY_PREFIX):] if source.startswith(REMOTE_KEY_PREFIX) else None

# ROUTES #
@app.get('/')
def root():
    return {'status': 'The SSH gateway is online!'}

@app.on_event('shutdown')
def close_remote_session():
    unshare_connection()
    cancel_job()

    if remote_session is not None:
        remote_session.close()

def share_connection():
    """Lends the logged-in connection to RemoteRaster's gateway, if it's mounted here, so RemoteRaster shows remote rasters without a login of its own."""

    if remoteraster_gateway is not None and remote_session is not None and remote_session.is_active():
        remoteraster_gateway.borrow(remote_session.transport, remote_session.username, remote_session.remote_host)

def unshare_connection():
    """Before the connection closes: RemoteRaster's jobs are cancelled over it, and RemoteRaster stops using it."""

    if remoteraster_gateway is not None:
        try:
            remoteraster_gateway.release()
        except Exception as e:
            print(f'Releasing the connection lent to RemoteRaster failed: {e}', flush=True)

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
            out = subprocess.check_output(['lsof', '-ti', f'tcp:{port}', '-sTCP:LISTEN'], text=True, stderr=subprocess.DEVNULL)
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
        share_connection()
        yield from ask_remote_base_dir()

def ask_remote_base_dir():
    global awaiting_remote_base_dir, default_remote_base_dir

    saved = (remote_login_data.get('remote_base_dir') or '').strip()

    if saved:
        yield from finish_login(remote_login_data)
        return

    default_remote_base_dir = remote_session.run('pwd').strip()
    awaiting_remote_base_dir = True

    yield json.dumps({
        'prompt': 'Base directory for the remote project folder:',
        'echo': True,
        'default_remote_base_dir': default_remote_base_dir
    }) + '\n'

def get_remote_dir(data):
    base_dir = (data.get('remote_base_dir') or '').strip() or default_remote_base_dir or remote_session.run('pwd').strip()

    return base_dir, f"{base_dir}/geolabel_{data['project_name']}"

def finish_login(data):
    """After authentication: 'connect' only creates the remote project folder (for HPC tasks on remote TIFFs, e.g. their ROI crops); 'remote_mode' also uploads files and starts the backend job."""

    base_dir, remote_dir = get_remote_dir(data)
    threading.Thread(target=warm_up, args=(remote_dir,), daemon=True).start()

    if data.get('purpose') == 'connect':
        remote_session.run(f'mkdir -p {shlex.quote(remote_dir)}')
        yield json.dumps({'status': 'Connected to the HPC', 'connected': True, 'remote_base_dir': base_dir, 'remote_dir': remote_dir}) + '\n'
    else:
        yield from remote_setup(data)

def remote_setup(data):
    global job_id

    base_dir, remote_dir = get_remote_dir(data)

    yield json.dumps({'step': 'Copying files to the remote server...', 'progress': 0}) + '\n'
    remote_session.run('mkdir -p ' + ' '.join(shlex.quote(f'{remote_dir}/data/{site}') for site in data['patch_paths'])) # create the remote directory
    uploads = [
        (path, f'{remote_dir}/{os.path.basename(path)}')
        for path in [
            data['statistics_path'],
            'backend_app.py',
            'datamodule.py',
            'dataset.py',
            'model.py',
            'remote_runtime.sh',
            'request_check.py',
            'run_remote_backend.sh'
        ]
    ]

    for site in data['patch_paths']:
        uploads.append((data['patch_paths'][site], f'{remote_dir}/data/{site}/{os.path.basename(data["patch_paths"][site])}'))
        uploads.extend((tiff, f'{remote_dir}/data/{site}/{os.path.basename(tiff)}') for tiff in data['tiff_paths'][site] if hpc_path_from_source(tiff) is None) # Remote TIFFs are used in place

    with open(data['metadata_path']) as f:
        metadata = json.load(f)

    remote_metadata = {site: {'tiffs': {(hpc_path_from_source(src) or f'{remote_dir}/data/{site}/{os.path.basename(src)}'): tiff_data for src, tiff_data in site_data['tiffs'].items()}} for site, site_data in metadata.items()}

    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as tmp:
        json.dump(remote_metadata, tmp)

    uploads.append((tmp.name, f'{remote_dir}/metadata.json'))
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
    try:
        write_backend_token(remote_dir)
        places = slurm_places('gpu')
        where = f' on the {places[0]} partition' if len(places) == 1 and ',' not in places[0] else '' # several: Slurm picks, and the log names it once the job starts
        yield json.dumps({'step': f'Submitting the job to the HPC{where}...'}) + '\n'
        job_id = submit_backend(remote_dir, places)
    except RuntimeError as e: # e.g. no GPU partition, or every one refused the job
        yield json.dumps({'error': str(e)}) + '\n'
        return

    yield json.dumps({'step': f'Waiting for job {job_id} to start...', 'job_id': job_id}) + '\n'

    while True:
        compute_node = remote_session.run(f'head -n 1 {shlex.quote(remote_dir)}/remote_backend.out 2>/dev/null || true').strip()

        if compute_node:
            break

        yield json.dumps({'step': f'Waiting for job {job_id} to start...'}) + '\n'
        time.sleep(1)

    yield json.dumps({'step': f'Setting up the remote server on compute node {compute_node}...', 'compute_node': compute_node}) + '\n'
    partition = remote_session.run(f'squeue -h -j {shlex.quote(job_id)} -o %P 2>/dev/null || true').strip()

    if partition:
        yield json.dumps({'step': f'Setting up the remote server on compute node {compute_node}...', 'partition': partition}) + '\n'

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

@app.get('/hpc/status')
def hpc_status():
    return {'connected': remote_session is not None and remote_session.is_active()}

def slurm_places(kind, resources=None):
    """
    Where GeoLABEL's Slurm jobs of this kind go, like RemoteRaster's: 'cpu' for the HPC tasks (TASK_TIME, and resources: TASK_RESOURCES unless
    given, e.g. a task's own CPUs, since a partition may refuse more), 'gpu' for the backend
    (run_remote_backend.sh's #SBATCH options). The candidates are the partitions whose time limit allows the job's, leaving out preemptible
    (requeue) ones: for 'cpu', those with nodes without GPUs (and the default); for 'gpu', those with GPU nodes; the default first. Normally one
    place, every candidate that accepts the job ('a,b,c', checked with sbatch --test-only, see _accepting), so Slurm starts it in whichever has room
    first. If the check doesn't work, every candidate, one place each, to try in order (not remembered, so the next job checks again). Partitions
    are read once per login, and each kind (and resources) checked once. Raises if no partition fits.
    """

    with slurm_lock:
        if slurm.get('session') is not remote_session:
            slurm.clear()
            slurm.update({'session': remote_session, 'partitions': None, 'places': {}, 'left_out': set()})

        if slurm['partitions'] is None:
            slurm['partitions'] = read_partitions(remote_session.run('sinfo -h -o "%P|%l|%G" 2>/dev/null || true'))

        time_limit, resources = (TASK_TIME, resources or TASK_RESOURCES) if kind == 'cpu' else backend_job_options()
        key = (kind, resources)

        if key in slurm['places']:
            return slurm['places'][key]

        nodes = 'gpu_nodes' if kind == 'gpu' else 'cpu_nodes'
        usable = [partition for partition in slurm['partitions']
                  if 'requeue' not in partition['name'] and (partition[nodes] or (kind == 'cpu' and partition['default']))]

        if not usable:
            raise RuntimeError('No Slurm partition with GPUs found' if kind == 'gpu' else 'No Slurm partition found for CPU jobs')

        needed = parse_slurm_duration(time_limit) or 0
        fitting = [partition['name'] for partition in usable if partition['limit_s'] is None or partition['limit_s'] >= needed]

        if not fitting:
            raise RuntimeError(f'No Slurm partition{" with GPUs" if kind == "gpu" else ""} allows a time limit of {time_limit}')

        places = _accepting(fitting, time_limit, resources)

        if not places: # not remembered: the check itself may have failed for now
            return fitting

        slurm['places'][key] = places

        return places

def read_partitions(sinfo_output):
    """The partitions in sinfo's '%P|%l|%G' output (one line per partition and kind of node): [{'name', 'limit_s', 'default', 'cpu_nodes', 'gpu_nodes'}], the default first."""

    partitions = {}

    for line in sinfo_output.splitlines():
        fields = line.strip().split('|')

        if len(fields) != 3:
            continue

        name, limit, gres = fields
        default = name.endswith('*')
        name = name.rstrip('*')
        partition = partitions.setdefault(name, {'name': name, 'limit_s': parse_slurm_duration(limit), 'default': default, 'cpu_nodes': False, 'gpu_nodes': False})

        if 'gpu' in gres.lower():
            partition['gpu_nodes'] = True
        else: # (null), or another kind of resource
            partition['cpu_nodes'] = True

    return sorted(partitions.values(), key=lambda partition: not partition['default']) # the default first, then sinfo's order

def backend_job_options():
    """The backend job's time limit and the rest of its resources, from run_remote_backend.sh's #SBATCH lines (all but its output file), for the partition check."""

    time_limit, options = '0-01:00', []

    with open(os.path.join(PLUGIN_DIR, 'run_remote_backend.sh')) as f:
        for line in f:
            fields = shlex.split(line[len('#SBATCH'):]) if line.startswith('#SBATCH ') else []

            if fields[:1] in (['-t'], ['--time']) and len(fields) > 1:
                time_limit = fields[1]
            elif fields and fields[0] not in ('-o', '--output', '-e', '--error'):
                options += fields

    return time_limit, ' '.join(shlex.quote(option) for option in options)

def _accepting(partitions, time_limit, resources):
    """
    The place for a job (see slurm_places), from sbatch --test-only: Slurm's checks, and the cluster's own, without submitting anything. The whole
    list is checked; when it's refused, the partition the refusal names first is left out and the rest checked again (e.g. FASRC's "You must
    request more than 1000GB per node for jobs in bigmem partition", "test cannot be included in multipartition submissions"). Partitions left out
    are remembered for the login, so later checks usually take one call. If a refusal names no partition, the list is built in order instead, a
    check per partition. A refusal for a limit on jobs at once counts as accepting, since it's only for now. One SSH command; [] if none passed.
    """

    check = f'sbatch --test-only -p "$1" {resources} -t {shlex.quote(time_limit)} -J {SLURM_CHECK_JOB_NAME} --wrap true'
    candidates = [partition for partition in partitions if partition not in slurm['left_out']] or partitions
    script = '\n'.join([
        f'check() {{ out=$({check} 2>&1) || echo "$out" | grep -qE {shlex.quote(LIMIT_REFUSAL)}; }}',
        f'candidates=({" ".join(shlex.quote(partition) for partition in candidates)})',
        'while [ ${#candidates[@]} -gt 0 ]; do',
        '  list=$(IFS=,; echo "${candidates[*]}")',
        '  if check "$list"; then echo "GEOLABEL_PLACES $list"; exit 0; fi',
        # The first partition the refusal names (whole words, in the order they appear: the others may be suggestions)
        '  named=$(printf "%s\\n" "$out" | grep -owF -f <(printf "%s\\n" "${candidates[@]}") | head -n 1)',
        '  [ -n "$named" ] || break',
        '  echo "GEOLABEL_LEFT_OUT $named"',
        '  kept=()',
        '  for partition in "${candidates[@]}"; do [ "$partition" = "$named" ] || kept+=("$partition"); done',
        '  candidates=("${kept[@]}")',
        'done',
        # The refusal named none (or all were left out): every partition, in order, each check with the ones already in the list
        f'partitions=({" ".join(shlex.quote(partition) for partition in partitions)})',
        'group=""',
        'for partition in "${partitions[@]}"; do',
        '  if [ -z "$group" ]; then check "$partition" && group=$partition',
        '  elif check "$group,$partition"; then group="$group,$partition"',
        '  fi',
        'done',
        'echo "GEOLABEL_PLACES $group"'])
    output = remote_session.run(f'bash -c {shlex.quote(script)} || true')
    lines = [line.split() for line in output.splitlines()]
    slurm['left_out'].update(fields[1] for fields in lines if len(fields) == 2 and fields[0] == 'GEOLABEL_LEFT_OUT')

    return next((fields[1:2] for fields in lines if fields and fields[0] == 'GEOLABEL_PLACES'), [])

def write_backend_token(remote_dir):
    """
    Writes the session's token beside backend_app.py on the cluster, readable only by the user, for the backend to check (see request_check.py).
    Sent as the command's input, not in it, since other users on the login node can see a command's arguments. A new file each time, as an old
    one would keep its permissions.
    """

    if not TOKEN: # e.g. the gateway was started by hand
        raise RuntimeError('The gateway has no token for the model server: reload GeoLABEL')

    path = shlex.quote(f'{remote_dir}/{BACKEND_TOKEN_FILE}')
    output = list(remote_session.run_stream(f'rm -f {path} && umask 077 && cat > {path} && echo GEOLABEL_TOKEN_WRITTEN', TOKEN.encode()))

    if 'GEOLABEL_TOKEN_WRITTEN' not in output:
        raise RuntimeError('Could not write the model server\'s token on the HPC' + (f': {output[-1]}' if output else ''))

def submit_backend(remote_dir, places):
    """
    Submits run_remote_backend.sh to the places from slurm_places('gpu') and returns the job ID. Normally one place (every partition that accepts
    it); when they're tried one by one: the first that accepts it and starts it within PENDING_PATIENCE seconds, a job still waiting then being
    cancelled and the next partition tried. The last one is waited for. The wait happens on the cluster, in the same command.
    """

    for index, place in enumerate(places):
        last = index == len(places) - 1
        # Prints the job ID, or "PENDING <id>" if it was still waiting after PENDING_PATIENCE seconds (and has been cancelled)
        wait = '' if last else (f'for i in $(seq {PENDING_PATIENCE}); do [ "$(squeue -h -j "$job" -o %T 2>/dev/null)" = PENDING ] || break; sleep 1; done; '
                                f'if [ "$(squeue -h -j "$job" -o %T 2>/dev/null)" = PENDING ]; then scancel "$job" >/dev/null 2>&1; echo "PENDING $job"; exit 0; fi; ')

        try:
            output = remote_session.run(f'cd {shlex.quote(remote_dir)} && rm -f remote_backend.out && job=$(sbatch --parsable -p {shlex.quote(place)} run_remote_backend.sh) '
                                        f'&& job=${{job%%;*}} && {{ {wait}echo "$job"; }}').strip()
        except RuntimeError as e:
            if last or not (re.search(LIMIT_REFUSAL, str(e)) or re.search(SUBMIT_REFUSAL, str(e))): # refused: the next partition may take it
                raise

            continue

        last_line = output.splitlines()[-1] if output else ''

        if not last_line.startswith('PENDING'):
            return last_line

def parse_slurm_duration(text):
    """
    Seconds in a Slurm duration, by Slurm's rules: 'minutes', 'minutes:seconds', 'hours:minutes:seconds', 'days-hours', 'days-hours:minutes' or
    'days-hours:minutes:seconds'. So a requested '0-02:00' is 2 hours, while sinfo's '45:10' is 45 minutes. None for 'infinite' and the like.
    """

    days, _, clock = text.strip().rpartition('-')

    try:
        days = int(days) if days else 0
        parts = [int(part) for part in clock.split(':')]
    except ValueError:
        return None

    if len(parts) > 3:
        return None

    if days or text.strip().count('-'): # days-hours[:minutes[:seconds]]
        hours, minutes, seconds = (parts + [0, 0])[:3]
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else: # minutes[:seconds]
        hours, (minutes, seconds) = 0, (parts + [0])[:2]

    return days * 86400 + hours * 3600 + minutes * 60 + seconds

def warm_up(remote_dir):
    """
    Prepares the task environment right after login, in the background, so the first task usually doesn't wait for it (the first time, the Python
    environment takes minutes to build). A failure is only logged: the task that needs the environment prepares it again and reports it.
    """

    try:
        for _ in prepare_environment(remote_dir):
            pass

        print(f'{time.strftime("%H:%M:%S")} task environment ready', flush=True)
    except Exception as e:
        print(f'{time.strftime("%H:%M:%S")} preparing the task environment failed: {e}', flush=True)

    try: # the partitions for the backend's GPU job, so starting it doesn't wait for the check
        print(f'{time.strftime("%H:%M:%S")} GPU partitions: {",".join(slurm_places("gpu"))}', flush=True)
    except Exception as e:
        print(f'{time.strftime("%H:%M:%S")} choosing the GPU partitions failed: {e}', flush=True)

def preparing(step, done, total):
    return json.dumps({'step': f'Preparing the HPC task environment: {step}', 'progress': done, 'total': total}) + '\n'

def prepare_environment(remote_dir, local_uploads=()):
    """
    Prepares the remote project folder for HPC tasks: the scripts, the Python environment, the CPU partitions and local TIFFs to upload. Done once
    per login (see _prepare_environment); waits for a preparation already under way (e.g. the warm-up after login), showing its progress as its own.
    Yields progress messages like the backend setup's (use with `yield from`).
    """

    global preparation_step

    if not prepare_lock.acquire(blocking=False):
        shown = None

        while True:
            step = preparation_step or ('waiting for the preparation under way', 0, 3)

            if shown != step:
                shown = step
                yield preparing(*step)

            if prepare_lock.acquire(timeout=0.5):
                break

    try:
        return (yield from _prepare_environment(remote_dir, local_uploads))
    finally:
        preparation_step = None
        prepare_lock.release()

def _prepare_environment(remote_dir, local_uploads):
    """
    prepare_environment's work, while it holds prepare_lock. The scripts go in one compressed archive, unpacked in the same command that builds the
    Python environment (first time only): one round trip, where an SFTP session per script cost about 10 each (over 5 s in
    all on FASRC). Skipped for the rest of the login unless a local script changed (e.g. while editing the plugin); hpc_task forgets it when a job
    fails without a result, in case the scripts or the environment are gone from the HPC.
    """

    global prepared

    def progress(step, done, total=3):
        global preparation_step

        preparation_step = (step, done, total)

        return preparing(step, done, total)

    files = sorted((script, os.stat(os.path.join(PLUGIN_DIR, script)).st_size, os.stat(os.path.join(PLUGIN_DIR, script)).st_mtime) for script in TASK_SCRIPTS)

    if not (prepared.get('session') is remote_session and prepared.get('remote_dir') == remote_dir and prepared.get('files') == files):
        prepared = {}
        archive = io.BytesIO()

        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            for script in TASK_SCRIPTS:
                tar.add(os.path.join(PLUGIN_DIR, script), arcname=script)

        quoted_dir = shlex.quote(remote_dir)
        script = f'mkdir -p {quoted_dir} && cd {quoted_dir} && tar -xzf - && echo GEOLABEL_UNPACKED && bash setup_remote_tasks_env.sh'
        yield progress('uploading the scripts', 0)

        for line in remote_session.run_stream(f'bash -c {shlex.quote(script)}', archive.getvalue()):
            if line == 'GEOLABEL_UNPACKED':
                yield progress('setting up Python', 1)
            elif line.strip(): # first time only, e.g. downloads and package installs
                yield progress(line.strip().rstrip('.'), 1)

        yield progress('choosing the CPU partitions', 2)
        for resources in {task_resources(task) for task in ('', *TASK_CPUS_BY_TASK)}: # each task's resources checked once per login; raises if none fits
            slurm_places('cpu', resources)
        prepared = {'session': remote_session, 'remote_dir': remote_dir, 'files': files, 'uploads': {}}

    # Local TIFFs in a project that also has remote TIFFs (upload skips those unchanged on the HPC); each checked once per login
    to_upload = [(local_path, remote_path) for local_path, remote_path in local_uploads
                 if prepared['uploads'].get(remote_path) != (os.stat(local_path).st_size, os.stat(local_path).st_mtime)]

    if to_upload:
        remote_session.run(' '.join(['mkdir -p', *sorted({shlex.quote(posixpath.dirname(remote_path)) for _, remote_path in to_upload})]))

        for done, (local_path, remote_path) in enumerate(to_upload):
            yield progress(f'uploading {os.path.basename(local_path)}', done, len(to_upload))
            remote_session.upload(local_path, remote_path)
            prepared['uploads'][remote_path] = (os.stat(local_path).st_size, os.stat(local_path).st_mtime)

    yield progress('done', 3)

@app.post('/hpc/task')
async def hpc_task(request: Request):
    """
    Runs a raster_operations task on the HPC: one short Slurm CPU job per entry of args_list, all in parallel, after preparing the environment once.
    Relays NDJSON: preparation messages, then each job's messages tagged with its 'index' (ending in its 'result' or 'error'), then {'done': true}.
    """

    data = await request.json()
    args_list = data['args_list'] if 'args_list' in data else [data['args']]

    def job_script(quoted_dir, partition, args_paths):
        """
        One shell command that unpacks the jobs' argument files (sent as its input, see args_archive), starts every job's srun in the background
        and waits for them all, so all the jobs share one SSH channel (an SSH server allows only about 10 per connection; one per job would refuse
        the rest). Each output line is prefixed with the job's index and a tab; after a job ends, '<index>\\tGEOLABEL_EXIT <status>' gives its exit status.
        """

        # Each job first prints the partition Slurm started it in (from a list, it may be any of them)
        srun = (f'srun -p {shlex.quote(partition)} {task_resources(data["task"])} -t {TASK_TIME} --job-name geolabel_{shlex.quote(data["task"])} '
                f'bash -c \'echo "GEOLABEL_PARTITION $SLURM_JOB_PARTITION"; exec "$@"\' bash {TASKS_VENV_PYTHON} -u remote_tasks.py {shlex.quote(data["task"])}')
        jobs = [f'( {srun} {shlex.quote(args_path)} 2>&1; status=$?; rm -f {shlex.quote(args_path)}; echo "GEOLABEL_EXIT $status" ) | sed -u "s/^/{index}\t/" &'
                for index, args_path in enumerate(args_paths)]

        return f'cd {quoted_dir} || exit 1\ntar -xzf - || exit 1\n' + '\n'.join(jobs) + '\nwait\n'

    def args_archive(args_paths):
        """The jobs' argument files, as a compressed archive for job_script to unpack: sent with its command, where an SFTP session cost several round trips."""

        archive = io.BytesIO()

        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            for args, args_path in zip(args_list, args_paths):
                content = json.dumps(args).encode()
                info = tarfile.TarInfo(posixpath.basename(args_path))
                info.size = len(content)
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(content))

        return archive.getvalue()

    def run():
        try:
            if remote_session is None or not remote_session.is_active():
                raise ConnectionError('Not connected to the HPC. Log in again.')

            remote_dir = data['remote_dir']
            quoted_dir = shlex.quote(remote_dir)
            yield from prepare_environment(remote_dir, data.get('uploads', [])) # local TIFFs in a project that also has remote TIFFs
            # Every partition that accepts the jobs (a,b,c: each starts in whichever has room first), or, if that couldn't be checked, the default
            partition = slurm_places('cpu', task_resources(data['task']))[0]
            args_paths = [f'{remote_dir}/task_{uuid.uuid4().hex}.json' for _ in args_list]

            jobs = 'a CPU job' if len(args_list) == 1 else f'{len(args_list)} CPU jobs'
            where = '' if ',' in partition else f' on the {partition} partition'
            yield json.dumps({'step': f'Waiting for {jobs}{where}...'}) + '\n'
            finished = [False] * len(args_list)
            ran_in = set() # the partitions the jobs started in, logged once at the end
            output = [deque(maxlen=10) for _ in args_list] # each job's last lines that aren't messages, e.g. Slurm's "oom_kill event", for errors

            for line in remote_session.run_stream(job_script(quoted_dir, partition, args_paths), args_archive(args_paths)):
                index_text, _, line = line.partition('\t')

                if not index_text.isdigit() or int(index_text) >= len(args_list):
                    continue

                index = int(index_text)

                if line.startswith('GEOLABEL_PARTITION'):
                    ran_in.add(line[len('GEOLABEL_PARTITION'):].strip())
                    continue

                if line.startswith('GEOLABEL_EXIT '):
                    if not finished[index]: # ended without a result or error message, e.g. killed for using too much memory or time
                        finished[index] = True
                        prepared.clear() # or its script or Python environment is gone from the HPC, so the next task prepares it again
                        status = line.split()[-1]
                        details = '\n'.join(output[index])
                        yield json.dumps({'index': index, 'error': f'The HPC job ended without a result (exit status {status})' + (f':\n{details}' if details else '')}) + '\n'

                    continue

                try:
                    message = json.loads(line)
                except ValueError:
                    text = line.strip()

                    if text.startswith('srun:'): # srun's status lines, e.g. "srun: job 123 queued and waiting for resources", without its name
                        text = text[len('srun:'):].strip()
                        text = text[:1].upper() + text[1:]

                    if text:
                        output[index].append(text)
                        yield json.dumps({'index': index, 'step': text}) + '\n'

                    continue

                if 'result' in message or 'error' in message:
                    finished[index] = True

                yield json.dumps({**message, 'index': index}) + '\n'

            for index in range(len(args_list)): # the connection ended before a job reported
                if not finished[index]:
                    prepared.clear()
                    yield json.dumps({'index': index, 'error': 'The HPC task ended without a result'}) + '\n'

            if ran_in - {''}:
                yield json.dumps({'partition': ', '.join(sorted(ran_in - {''}))}) + '\n'

            yield json.dumps({'done': True}) + '\n'
        except Exception as e: # before the jobs started, so it applies to all of them
            yield json.dumps({'error': str(e) or type(e).__name__}) + '\n'

    return StreamingResponse(run(), media_type='application/x-ndjson')

@app.post('/ssh_login')
async def ssh_login(request: Request):
    global remote_login_data

    remote_login_data = await request.json()

    def run_login():
        global remote_session

        # Check if the remote session is already authenticated and active
        if remote_session is not None and remote_session.username == remote_login_data['username'] and remote_session.remote_host == remote_login_data['remote_host'] and remote_session.is_active():
            share_connection()

            if not (remote_login_data.get('remote_base_dir') or '').strip():
                yield from ask_remote_base_dir()
            else:
                yield from finish_login(remote_login_data)

            return

        # Close the remote session if it is already active
        if remote_session:
            unshare_connection()
            remote_session.close()

        remote_session = RemoteSession(remote_login_data['username'], remote_login_data['remote_host'])
        remote_session.start()

        yield from coordinate_login()

    return StreamingResponse(run_login(), media_type='application/x-ndjson')

@app.post('/ssh_respond')
async def ssh_respond(request: Request):
    data = await request.json()

    def run_respond():
        global awaiting_remote_base_dir

        if awaiting_remote_base_dir:
            awaiting_remote_base_dir = False
            chosen = (data.get('response') or '').strip() or default_remote_base_dir
            remote_login_data['remote_base_dir'] = chosen
            yield from finish_login(remote_login_data)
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
        unshare_connection()

        if data.get('job_id'):
            remote_session.run(f"scancel {shlex.quote(str(data['job_id']))}")

        remote_session.close()

    remote_session = None

    return {'status': 'ok'}

# REMOTERASTER #
# When the RemoteRaster plugin is installed, the plugin passes its gateway's folder: that gateway is mounted at /remoteraster and lent this connection
# (share_connection), so RemoteRaster shows GeoLABEL's remote TIFFs with GeoLABEL's login. Its own work (copies, mosaics, its tile server) stays its own.
remoteraster_gateway = None

if os.environ.get('REMOTERASTER_GATEWAY_DIR'):
    try:
        sys.path.insert(0, os.environ['REMOTERASTER_GATEWAY_DIR'])
        import gateway as remoteraster_gateway

        remoteraster_gateway.host()
        app.mount('/remoteraster', remoteraster_gateway.app)
    except Exception as e: # GeoLABEL works without it
        print(f'RemoteRaster\'s gateway could not be mounted: {e}', flush=True)
        remoteraster_gateway = None
