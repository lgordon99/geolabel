"""
Manages backend + SSH uvicorn processes for GeoLABEL.
Creates a virtual environment with the standalone Python runtime that matches the QGIS Python version.
Downloads and manages the uv binary for fast dependency installation.
Installs dependencies with uv.
Runs the FastAPI server (uvicorn).
Runs the app with the managed venv Python.

Adapted from the python_manager, uv_manager, and venv_manager in the QGIS plugins GeoAI & AI-Segmentation
Source: https://github.com/TerraLabAI/QGIS_AI-Segmentation
"""

# IMPORTS #
from qgis.core import Qgis, QgsBlockingNetworkRequest, QgsMessageLog
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
from typing import Optional, Tuple
import os
import platform
import requests
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

# GLOBAL VARIABLES #
CACHE_DIR = os.environ.get('GEOLABEL_CACHE_DIR') or os.path.expanduser('~/.geolabel_runtime')
PYTHON_DIR = os.path.join(CACHE_DIR, 'python')
RELEASE_TAG = '20241219' # release tag from python-build-standalone
PYTHON_VERSION_MAJOR = sys.version_info.major
PYTHON_VERSION_MINOR = sys.version_info.minor
version_tuple = (PYTHON_VERSION_MAJOR, PYTHON_VERSION_MINOR) # QGIS Python version
PYTHON_VERSIONS = {
    (3, 9): '3.9.21',
    (3, 10): '3.10.16',
    (3, 11): '3.11.11',
    (3, 12): '3.12.8',
    (3, 13): '3.13.1'
} # maps Python minor versions to their latest patch versions in the release from python-build-standalone
PYTHON_FULL_VERSION = PYTHON_VERSIONS.get(version_tuple, PYTHON_VERSIONS[(3, 13)])
STANDALONE_PYTHON_EXECUTABLE_PATH = os.path.join(PYTHON_DIR, 'python', 'python.exe') if sys.platform == 'win32' else os.path.join(PYTHON_DIR, 'python', 'bin', 'python3')
UV_DIR = os.path.join(CACHE_DIR, 'uv')
UV_VERSION = '0.10.6'
UV_EXECUTABLE_PATH = os.path.join(UV_DIR, 'uv.exe') if sys.platform == 'win32' else os.path.join(UV_DIR, 'uv')
_INSTALL_LOGIC_VERSION = '1'
HOST = '127.0.0.1'
SERVERS = {
    'backend': {
        'venv_dir': os.path.join(CACHE_DIR, 'backend_venv'),
        'packages': ['fastapi', 'lightning', 'rasterio', 'requests', 'timm', 'uvicorn', 'huggingface_hub', 'scipy', 'matplotlib', 'setuptools', 'wheel'],
        'verify_imports': ['fastapi', 'lightning', 'torch', 'rasterio', 'timm', 'uvicorn', 'sam2'],
        'port': 8000,
        'app': 'backend_app:app',
        'label': 'backend',
        'server': None
    },
    'ssh': {
        'venv_dir': os.path.join(CACHE_DIR, 'ssh_venv'),
        'packages': ['fastapi', 'uvicorn', 'paramiko', 'requests'],
        'verify_imports': ['fastapi', 'uvicorn', 'paramiko', 'requests'],
        'port': 9000,
        'app': 'ssh_app:app',
        'label': 'SSH',
        'server': None
    }
}

# FUNCTIONS #
def download_url_to_temp(url, suffix, not_found_message):
    """Download a URL to a temporary file.
    Returns:
        (True, temp_path) on success, or (False, error_message) on failure.
        Caller must delete temp_path when done.
    """

    file_descriptor_num, temp_path = tempfile.mkstemp(suffix=suffix)  # creates an empty temporary file with a unique name
    os.close(file_descriptor_num)

    try:
        request = QgsBlockingNetworkRequest()
        err = request.get(QNetworkRequest(QUrl(url)))

        if err != QgsBlockingNetworkRequest.NoError:
            error_msg = request.errorMessage()

            if '404' in error_msg or 'Not Found' in error_msg:
                error_msg = not_found_message
            else:
                error_msg = f'Download failed: {error_msg}'

            log(error_msg, Qgis.Critical)
            os.remove(temp_path)
            return False, error_msg

        content = request.reply().content()

        with open(temp_path, 'wb') as f:
            f.write(content.data())

        log(f'Download complete ({len(content) / (1024 * 1024):.1f} MB)', Qgis.Info)
        return True, temp_path
    except Exception as e:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

        error_msg = f'Download failed: {e}'
        log(error_msg, Qgis.Critical)
        return False, error_msg

def log(message: str, level=Qgis.Info):
    QgsMessageLog.logMessage(message, 'GeoLABEL', level=level)

def _safe_extract_tar(tar, dest_dir):
    dest_dir = os.path.realpath(dest_dir)
    use_filter = sys.version_info >= (3, 12)

    for member in tar.getmembers():
        member_path = os.path.realpath(os.path.join(dest_dir, member.name))

        if not member_path.startswith(dest_dir + os.sep) and member_path != dest_dir:
            raise ValueError(f'Attempted path traversal in tar archive: {member.name}')
        if not use_filter and (member.issym() or member.islnk()):
            raise ValueError(f'Refusing symlink/hardlink in tar archive: {member.name}')

        if use_filter:
            tar.extract(member, dest_dir, filter='data')
        else:
            tar.extract(member, dest_dir)

def _safe_extract_zip(zip_file, dest_dir):
    dest_dir = os.path.realpath(dest_dir)

    for member in zip_file.namelist():
        member_path = os.path.realpath(os.path.join(dest_dir, member))

        if not member_path.startswith(dest_dir + os.sep) and member_path != dest_dir:
            raise ValueError(f'Attempted path traversal in zip archive: {member}')

        zip_file.extract(member, dest_dir)

def _get_subprocess_kwargs():
    if sys.platform == 'win32':
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE

        return {'startupinfo': startupinfo}
    else:
        return {}

def _get_clean_env():
    env = os.environ.copy() # copies the current environment

    # remove QGIS/venv environment variables that would hijack the Python interpreter
    for var in ('PYTHONPATH',
                'PYTHONHOME',
                'VIRTUAL_ENV',
                'QGIS_PREFIX_PATH',
                'QGIS_PLUGINPATH',
                'SSL_CERT_DIR',
                'SSL_CERT_FILE',
                'CURL_CA_BUNDLE',
                'REQUESTS_CA_BUNDLE',
                'GDAL_DATA',
                'PROJ_LIB'):
            env.pop(var, None)

    env['PYTHONIOENCODING'] = 'utf-8' # ensures correct encoding for Python
    path_parts = [p for p in env.get('PATH', '').split(os.pathsep) if p]
    path_parts = [p for p in path_parts if 'qgis' not in p.replace('\\', '/').lower()]
    extras = [os.path.dirname(STANDALONE_PYTHON_EXECUTABLE_PATH), UV_DIR]
    env['PATH'] = os.pathsep.join(extras + path_parts)

    return env

def download_standalone_python(progress_callback):
    if os.path.exists(STANDALONE_PYTHON_EXECUTABLE_PATH):
        log('Standalone Python already exists', Qgis.Info)

        return True, 'Standalone Python already installed'
    else:
        system = sys.platform
        machine = platform.machine().lower()

        if system == 'darwin': # MacOS
            if machine in ('arm64', 'aarch64'): # Apple Silicon
                platform_name = 'aarch64-apple-darwin'
            else:
                platform_name = 'x86_64-apple-darwin' # Intel
        elif system == 'win32': # Windows
            platform_name = 'x86_64-pc-windows-msvc'
        elif machine in ('arm64', 'aarch64'): # ARM Linux
            platform_name = 'aarch64-unknown-linux-gnu'
        else: # Intel Linux
            platform_name = 'x86_64-unknown-linux-gnu'

        filename = f'cpython-{PYTHON_FULL_VERSION}+{RELEASE_TAG}-{platform_name}-install_only.tar.gz'
        url = f'https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE_TAG}/{filename}'

        log(f'Downloading Python {PYTHON_FULL_VERSION} from: {url}', Qgis.Info)

        progress_callback(0, f'Downloading Python {PYTHON_FULL_VERSION}...')

        ok, temp_path = download_url_to_temp(url, suffix='.tar.gz', not_found_message=f'Python {PYTHON_FULL_VERSION} not available for this platform.',)

        if not ok:
            return False, temp_path

        try:
            progress_callback(10, f'Extracting Python {PYTHON_FULL_VERSION}...')

            if os.path.exists(PYTHON_DIR):
                shutil.rmtree(PYTHON_DIR)

            os.makedirs(PYTHON_DIR, exist_ok=True)

            with tarfile.open(temp_path, 'r:gz') as tar:
                _safe_extract_tar(tar, PYTHON_DIR)

            progress_callback(20, f'Verifying Python {PYTHON_FULL_VERSION} installation...')

            success, verify_msg = verify_standalone_python()

            if success:
                log('Standalone Python installed successfully', Qgis.Success)
                return True, f'Python {PYTHON_FULL_VERSION} installed successfully'
            else:
                return False, f'Verification failed: {verify_msg}'
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

def verify_standalone_python():
    if not os.path.exists(STANDALONE_PYTHON_EXECUTABLE_PATH):
        return False, f'Python executable not found at {STANDALONE_PYTHON_EXECUTABLE_PATH}'

    if sys.platform != 'win32':
        try:
            os.chmod(STANDALONE_PYTHON_EXECUTABLE_PATH, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        except OSError:
            pass

    result = subprocess.run(
        [STANDALONE_PYTHON_EXECUTABLE_PATH, '-c', 'import sys; print(sys.version)'],
        capture_output=True,
        text=True,
        timeout=30,
        env=_get_clean_env(),
        **_get_subprocess_kwargs()
    )

    if result.returncode == 0:
        version_output = result.stdout.strip().split()[0]
        expected_prefix = '.'.join(PYTHON_FULL_VERSION.split('.')[:2])

        if not version_output.startswith(expected_prefix):
            msg = f'Version mismatch: downloaded {version_output}, expected {PYTHON_FULL_VERSION}'
            log(msg, Qgis.Warning)
            return False, msg

        log(f'Verified standalone Python: {version_output}', Qgis.Success)

        return True, f'standalone Python {version_output} verified'
    else:
        error = result.stderr or 'Unknown error'
        log(f'Python verification failed: {error}', Qgis.Warning)

        return False, f'Verification failed: {error[:100]}'

def uv_exists():
    return os.path.exists(UV_EXECUTABLE_PATH)

def download_uv(progress_callback):
    if uv_exists():
        log('uv already exists')
        return True, 'uv already installed'

    system = sys.platform
    machine = platform.machine().lower()

    if system == 'darwin': # MacOS
        if machine in ('arm64', 'aarch64'): # Apple Silicon
            platform_name = 'aarch64-apple-darwin'
            extension = '.tar.gz'
        else: # Intel
            platform_name = 'x86_64-apple-darwin'
            extension = '.tar.gz'
    elif system == 'win32': # Windows
        platform_name = 'x86_64-pc-windows-msvc'
        extension = '.zip'
    elif machine in ('arm64', 'aarch64'): # ARM Linux
        platform_name = 'aarch64-unknown-linux-gnu'
        extension = '.tar.gz'
    else: # Intel Linux
        platform_name = 'x86_64-unknown-linux-gnu'
        extension = '.tar.gz'

    url = f'https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-{platform_name}{extension}'
    log(f'Downloading uv {UV_VERSION} from {url}')

    progress_callback(30, f'Downloading uv {UV_VERSION}...')

    ok, temp_path = download_url_to_temp(url, suffix=extension, not_found_message=f'uv {UV_VERSION} not available for this platform.')

    if not ok:
        return False, temp_path

    progress_callback(40, 'Extracting uv...')

    if os.path.exists(UV_DIR):
        shutil.rmtree(UV_DIR)

    os.makedirs(UV_DIR, exist_ok=True)
    extract_dir = tempfile.mkdtemp()

    try:
        if temp_path.endswith('.zip'):
            with zipfile.ZipFile(temp_path, 'r') as z:
                _safe_extract_zip(z, extract_dir)
        else:
            with tarfile.open(temp_path, 'r:gz') as tar:
                _safe_extract_tar(tar, extract_dir)

        uv_binary_name = 'uv.exe' if sys.platform == 'win32' else 'uv'
        uv_binary = _find_file_in_dir(extract_dir, uv_binary_name)

        if uv_binary is None:
            return False, 'uv binary not found in archive'

        shutil.copy2(uv_binary, UV_EXECUTABLE_PATH)

        if sys.platform != 'win32':
            os.chmod(UV_EXECUTABLE_PATH, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)

        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

    progress_callback(50, 'Verifying uv installation...')

    success, verify_msg = verify_uv()

    if success:
        log('uv installed successfully', Qgis.Success)

        return True, f'uv {UV_VERSION} installed successfully'

    shutil.rmtree(UV_DIR, ignore_errors=True)

    return False, f'Verification failed: {verify_msg}'

def _find_file_in_dir(directory, filename):
    for root, _dirs, files in os.walk(directory):
        if filename in files:
            return os.path.join(root, filename)

    return None

def verify_uv():
    if not os.path.exists(UV_EXECUTABLE_PATH):
        return False, f'uv not found at {UV_EXECUTABLE_PATH}'

    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    kwargs = {}

    if sys.platform == 'win32':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

    result = subprocess.run(
        [UV_EXECUTABLE_PATH, '--version'],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        **kwargs
    )

    if result.returncode == 0:
        version_output = result.stdout.strip()
        log(f'Verified uv: {version_output}', Qgis.Success)
        return True, version_output

    error = result.stderr or 'Unknown error'
    log(f'uv verification failed: {error}', Qgis.Warning)

    return False, f'Verification failed: {error[:100]}'

def get_venv_python_executable_path(server_type):
    if sys.platform == 'win32':
        return os.path.join(SERVERS[server_type]['venv_dir'], 'Scripts', 'python.exe')
    else:
        return os.path.join(SERVERS[server_type]['venv_dir'], 'bin', 'python3')

def venv_exists(server_type):
    return os.path.exists(get_venv_python_executable_path(server_type))

def create_venv(server_type, progress_callback):
    if not os.path.exists(STANDALONE_PYTHON_EXECUTABLE_PATH):
        return False, 'Standalone Python is not installed'

    if not uv_exists():
        return False, 'uv is not installed'

    if venv_exists(server_type):
        log('Virtual environment already exists', Qgis.Info)
        return True, 'Virtual environment already exists'

    progress_callback(60, 'Creating virtual environment...')

    log(f'Creating venv at {SERVERS[server_type]["venv_dir"]} with {STANDALONE_PYTHON_EXECUTABLE_PATH}', Qgis.Info)
    os.makedirs(CACHE_DIR, exist_ok=True)
    result = subprocess.run(
        [UV_EXECUTABLE_PATH, 'venv', '--python', STANDALONE_PYTHON_EXECUTABLE_PATH, SERVERS[server_type]['venv_dir']],
        capture_output=True,
        text=True,
        timeout=120,
        env=_get_clean_env(),
        **_get_subprocess_kwargs()
    )

    if result.returncode != 0:
        error = (result.stderr or result.stdout or 'Unknown error').strip()
        log(f'Failed to create venv: {error}', Qgis.Critical)
        shutil.rmtree(SERVERS[server_type]['venv_dir'], ignore_errors=True)
        return False, f'Failed to create venv: {error[:300]}'

    if not venv_exists(server_type):
        return False, 'Venv created but Python executable not found'

    log('Virtual environment created', Qgis.Success)

    return True, 'Virtual environment created'

def _run_uv_pip_install(server_type, args, progress_callback, progress, label):
    cmd = [UV_EXECUTABLE_PATH, 'pip', 'install', '--python', get_venv_python_executable_path(server_type), *args]
    log(f'Running {" ".join(cmd)}', Qgis.Info)
    progress_callback(progress, label)
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=3600,
        env=_get_clean_env(),
        **_get_subprocess_kwargs()
    )

    if result.returncode != 0:
        error = (result.stderr or result.stdout or 'Unknown error').strip()
        log(f'uv pip install failed: {error}', Qgis.Critical)
        return False, error[:500]

    return True, 'ok'

def cuda_available():
    """True if we should install the CUDA torch wheel (not macOS)."""
    if sys.platform == 'darwin':
        return False

    try:
        response = subprocess.run(['nvidia-smi'], capture_output=True, text=True, timeout=5, **_get_subprocess_kwargs())
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False

    return response.returncode == 0

def install_dependencies(server_type, progress_callback):
    if not venv_exists(server_type):
        return False, 'Virtual environment does not exist'

    if not uv_exists():
        return False, 'uv is not installed'

    if server_type == 'ssh':
        ok, msg = _run_uv_pip_install(server_type, SERVERS[server_type]['packages'], progress_callback, progress=70, label='Installing SSH packages...')

        if not ok:
            return False, f'SSH packages install failed: {msg}'
    else:
        if cuda_available():
            ok, msg = _run_uv_pip_install(
                server_type,
                ['torch', '--index-url', 'https://download.pytorch.org/whl/cu128'],
                progress_callback,
                progress=70,
                label='Installing PyTorch (CUDA)...'
            )
        else:
            ok, msg = _run_uv_pip_install(
                server_type,
                ['torch'],
                progress_callback,
                progress=70,
                label='Installing PyTorch...'
            )

        if not ok:
            return False, f'PyTorch install failed: {msg}'

        # 2) Core packages
        ok, msg = _run_uv_pip_install(server_type, SERVERS[server_type]['packages'], progress_callback, progress=80, label='Installing GeoLABEL packages...')

        if not ok:
            return False, f'Package install failed: {msg}'

        # 3) SAM2 from GitHub
        # ok, msg = _run_uv_pip_install(
        #     server_type,
        #     ['--no-build-isolation', 'git+https://github.com/facebookresearch/sam2.git'],
        #     progress_callback,
        #     progress=90,
        #     label='Installing SAM2...'
        # )
        python_path = get_venv_python_executable_path(server_type)

        result = subprocess.run(
            [
                python_path,
                '-c',
                'import sys; '
                'print("executable:", sys.executable); '
                'print("prefix:", sys.prefix); '
                'print("base_prefix:", sys.base_prefix); '
                'print("path:", sys.path)'
            ],
            capture_output=True,
            text=True,
            env=_get_clean_env(),
            **_get_subprocess_kwargs()
        )

        log(f'VENV DEBUG:\n{result.stdout}\n{result.stderr}', Qgis.Warning)

        for exe in ('python', 'python3'):
            log(f'{exe} -> {shutil.which(exe, path=_get_clean_env()["PATH"])}', Qgis.Warning)

        ok, msg = _run_uv_pip_install(
            server_type,
            ['--no-build-isolation', 'https://github.com/facebookresearch/sam2/archive/refs/heads/main.zip'],
            progress_callback,
            progress=90,
            label='Installing SAM2...'
        )

        if not ok:
            return False, f'SAM2 install failed: {msg}'

    with open(os.path.join(SERVERS[server_type]['venv_dir'], 'deps_hash.txt'), 'w') as f:
        f.write(_INSTALL_LOGIC_VERSION)

    return True, 'Dependencies installed'

def verify_venv_packages(server_type):
    if not venv_exists(server_type):
        return False, 'Virtual environment does not exist'

    imports = ', '.join(SERVERS[server_type]['verify_imports'])
    code = f'import {imports}; print("ok")'
    result = subprocess.run(
        [get_venv_python_executable_path(server_type), '-c', code],
        capture_output=True,
        text=True,
        timeout=120,
        env=_get_clean_env(),
        **_get_subprocess_kwargs()
    )

    if result.returncode != 0:
        error = (result.stderr or result.stdout or 'Unknown error').strip()
        return False, f'Verification failed: {error[:300]}'

    return True, 'Virtual environment packages verified'

def get_venv_status(server_type):
    if not os.path.exists(STANDALONE_PYTHON_EXECUTABLE_PATH):
        return False, 'Standalone Python not installed'

    if not uv_exists():
        return False, 'uv not installed'

    if not venv_exists(server_type):
        return False, 'Virtual environment not installed'

    if not os.path.exists(os.path.join(SERVERS[server_type]['venv_dir'], 'deps_hash.txt')):
        return False, 'Dependencies not installed'

    with open(os.path.join(SERVERS[server_type]['venv_dir'], 'deps_hash.txt')) as f:
        if f.read().strip() != _INSTALL_LOGIC_VERSION:
            return False, 'Dependencies outdated'

    return verify_venv_packages(server_type)

def create_venv_and_install(server_type, progress_callback):
    ok, msg = download_standalone_python(progress_callback)

    if not ok:
        return False, msg

    ok, msg = download_uv(progress_callback)

    if not ok:
        return False, msg

    ok, msg = create_venv(server_type, progress_callback)

    if not ok:
        return False, msg

    ok, msg = install_dependencies(server_type, progress_callback)

    if not ok:
        return False, msg

    log(f'Verifying venv packages', Qgis.Info)
    progress_callback(95, 'Verifying installation...')

    ok, msg = verify_venv_packages(server_type)

    if not ok:
        return False, msg

    progress_callback(100, f'{server_type} server ready')

    return True, f'{server_type} server environment ready'

def remove_venv(server_type):
    if not os.path.exists(SERVERS[server_type]['venv_dir']):
        return True, 'Virtual environment not installed'
    try:
        shutil.rmtree(SERVERS[server_type]['venv_dir'])
        log('Removed virtual environment', Qgis.Success)
        return True, 'Virtual environment removed'
    except Exception as e:
        return False, f'Failed to remove venv: {str(e)}'

def is_server_running(server_type):
    if SERVERS[server_type]['server'] is None:
        return False
    else:
        return SERVERS[server_type]['server'].poll() is None

def wait_until_online(server_type, timeout_s=120.0):
    deadline = time.time() + timeout_s
    last_error = 'Server did not come online'

    while time.time() < deadline:
        if SERVERS[server_type]['server'] is not None and SERVERS[server_type]['server'].poll() is not None:
            return False, f'{server_type} server exited early.'

        try:
            response = requests.get(f'http://{HOST}:{SERVERS[server_type]["port"]}', timeout=2)

            if response.ok:
                return True, f'{server_type} server online'
        except Exception as e:
            last_error = str(e)

        time.sleep(0.5)

    return False, f'Timed out waiting for local server: {last_error}'

def free_local_port(port):
    """Stop whatever is listening on `port` (cross-platform)."""

    pids = set()

    if sys.platform == 'win32':
        try:
            kwargs = {}
            if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            out = subprocess.check_output(
                ['netstat', '-ano', '-p', 'tcp'],
                text=True,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )
        except (subprocess.CalledProcessError, FileNotFoundError):
            return

        suffix = f':{port}'
        for line in out.splitlines():
            parts = line.split()
            if (
                len(parts) >= 5
                and parts[0].upper() == 'TCP'
                and parts[3].upper() == 'LISTENING'
                and (parts[1].endswith(suffix) or parts[1].endswith(']' + suffix))
            ):
                pids.add(parts[-1])

        for pid in pids:
            kwargs = {}
            if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            subprocess.run(
                ['taskkill', '/PID', str(pid), '/F'],
                capture_output=True,
                **kwargs,
            )
    else:
        try:
            out = subprocess.check_output(
                ['lsof', '-ti', f'tcp:{port}', f'-sTCP:LISTEN'],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            pids.update(p.strip() for p in out.splitlines() if p.strip())
        except (subprocess.CalledProcessError, FileNotFoundError):
            try:
                out = subprocess.check_output(
                    ['fuser', f'{port}/tcp'],
                    text=True,
                    stderr=subprocess.STDOUT,
                )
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

def start_server(server_type, wait=True):
    """Start uvicorn for SERVERS[server_type]['app'] using the venv."""

    global SERVERS

    if is_server_running(server_type):
        log(f'{server_type} server already running', Qgis.Info)
        return True, f'{server_type} server already running'

    # SSH tunnel binds local 8000 — stop local backend first
    if server_type == 'ssh':
        stop_server('backend')
        free_local_port(SERVERS['backend']['port'])

    free_local_port(SERVERS[server_type]['port'])

    ready, status_msg = get_venv_status(server_type)

    if not ready:
        return False, f'{server_type} environment not ready: {status_msg}'

    python_path = get_venv_python_executable_path(server_type)
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    cmd = [python_path, '-m', 'uvicorn', SERVERS[server_type]['app'], '--host', HOST, '--port', str(SERVERS[server_type]['port'])]
    log(f'Starting {server_type} server: {" ".join(cmd)} (cwd={plugin_dir})', Qgis.Info)
    popen_kwargs = dict(_get_subprocess_kwargs())
    SERVERS[server_type]['server'] = subprocess.Popen(cmd, cwd=plugin_dir, env=_get_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **popen_kwargs)

    if not wait:
        return True, f'{server_type} server starting'

    ok, msg = wait_until_online(server_type)

    if not ok:
        stop_server(server_type)
        return False, msg

    return True, msg

def stop_server(server_type):
    """Terminate the local uvicorn process if it is running."""

    global SERVERS

    if SERVERS[server_type]['server'] is not None:
        if SERVERS[server_type]['server'].poll() is None:
            log(f'Stopping {server_type} server', Qgis.Info)
            SERVERS[server_type]['server'].terminate()

            try:
                SERVERS[server_type]['server'].wait(timeout=10)
            except subprocess.TimeoutExpired:
                SERVERS[server_type]['server'].kill()
                SERVERS[server_type]['server'].wait(timeout=5)

        SERVERS[server_type]['server'] = None
