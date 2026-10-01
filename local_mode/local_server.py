"""
Sets up the local server for GeoLABEL Local mode.
Creates a virtual environment with the standalone Python runtime that matches the QGIS Python version.
Downloads and manages the uv binary for fast dependency installation in the Local mode virtual environment.
Installs backend dependencies with uv.
Runs the local mode FastAPI server (uvicorn).
Runs app_local.py with the managed venv Python.

Adapted from the python_manager, uv_manager, and venv_manager in the QGIS plugins GeoAI & AI-Segmentation.
Source: https://github.com/TerraLabAI/QGIS_AI-Segmentation
"""

# IMPORTS #
from qgis.core import Qgis, QgsBlockingNetworkRequest, QgsMessageLog
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
from typing import Callable, List, Optional, Tuple
import os
import platform
import requests
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

# GLOBAL VARIABLES #
CACHE_DIR = os.environ.get('GEOLABEL_CACHE_DIR') or os.path.expanduser('~/.geolabel_local')
PYTHON_DIR = os.path.join(CACHE_DIR, 'python')
RELEASE_TAG = '20241219' # release tag from python-build-standalone
PYTHON_VERSION_MAJOR = sys.version_info.major
PYTHON_VERSION_MINOR = sys.version_info.minor
VENV_DIR = os.path.join(CACHE_DIR, f'venv_python{PYTHON_VERSION_MAJOR}.{PYTHON_VERSION_MINOR}')
version_tuple = (PYTHON_VERSION_MAJOR, PYTHON_VERSION_MINOR) # QGIS Python version
PYTHON_VERSIONS = {
    (3, 9): '3.9.21',
    (3, 10): '3.10.16',
    (3, 11): '3.11.11',
    (3, 12): '3.12.8',
    (3, 13): '3.13.1'
} # maps Python minor versions to their latest patch versions in the release from python-build-standalone
PYTHON_FULL_VERSION = PYTHON_VERSIONS[version_tuple] if version_tuple in PYTHON_VERSIONS else f'{version_tuple[0]}.{version_tuple[1]}.0' # fallback to latest patch version
python_dir = os.path.join(PYTHON_DIR, 'python')
PYTHON_EXECUTABLE_PATH = os.path.join(python_dir, 'python.exe') if sys.platform == 'win32' else os.path.join(python_dir, 'bin', 'python3')
UV_DIR = os.path.join(CACHE_DIR, 'uv')
UV_VERSION = '0.10.6'
UV_EXECUTABLE_PATH = os.path.join(UV_DIR, 'uv.exe') if sys.platform == 'win32' else os.path.join(UV_DIR, 'uv')
DEPS_HASH_FILE = os.path.join(VENV_DIR, 'deps_hash.txt')
_INSTALL_LOGIC_VERSION = '1'
BASE_PACKAGES = [
    'fastapi',
    'lightning',
    'rasterio',
    'requests',
    'timm',
    'uvicorn',
    'huggingface_hub',
    'scipy',
    'matplotlib'
]

# Import names used to verify the venv is ready for app_local.py
VERIFY_IMPORTS = [
    'fastapi',
    'lightning',
    'torch',
    'rasterio',
    'timm',
    'uvicorn',
    'sam2'
]
HOST = '127.0.0.1'
PORT = 8000
BASE_URL = f'http://{HOST}:{PORT}'
_server = None


# FUNCTIONS #
def download_url_to_temp(
    url: str,
    suffix: str,
    not_found_message: str,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_connect: int = 5,
    progress_saved: int = 50,
) -> Tuple[bool, str]:
    """Download a URL to a temporary file.
    Returns:
        (True, temp_path) on success, or (False, error_message) on failure.
        Caller must delete temp_path when done.
    """
    file_descriptor_num, temp_path = tempfile.mkstemp(suffix=suffix)  # creates an empty temporary file with a unique name
    os.close(file_descriptor_num)

    try:
        if cancel_check and cancel_check():
            os.remove(temp_path)
            return False, 'Download canceled'

        if progress_callback:
            progress_callback(progress_connect, 'Connecting to download server...')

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
        if cancel_check and cancel_check():
            os.remove(temp_path)
            return False, 'Download canceled'
        content = request.reply().content()
        with open(temp_path, 'wb') as f:
            f.write(content.data())
        total_mb = len(content) / (1024 * 1024)
        log(f'Download complete ({len(content)} bytes)', Qgis.Info)
        if progress_callback:
            progress_callback(progress_saved, f'Downloaded {total_mb:.1f} MB')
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

def _safe_extract_tar(tar: tarfile.TarFile, dest_dir: str) -> None:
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

def _safe_extract_zip(zip_file: zipfile.ZipFile, dest_dir: str) -> None:
    dest_dir = os.path.realpath(dest_dir)

    for member in zip_file.namelist():
        member_path = os.path.realpath(os.path.join(dest_dir, member))

        if not member_path.startswith(dest_dir + os.sep) and member_path != dest_dir:
            raise ValueError(f'Attempted path traversal in zip archive: {member}')

        zip_file.extract(member, dest_dir)


def _get_subprocess_kwargs() -> dict:
    if sys.platform == 'win32':
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE

        return {'startupinfo': startupinfo}
    else:
        return {}

def _get_clean_env() -> dict:
    env = os.environ.copy() # copies the current environment

    # removes QGIS/venv environment variables that would hijack the Python interpreter
    for var in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'QGIS_PREFIX_PATH', 'QGIS_PLUGINPATH'):
        env.pop(var, None)

    env['PYTHONIOENCODING'] = 'utf-8' # ensures correct encoding for Python

    return env

def download_standalone_python(progress_callback=None, cancel_check=None) -> Tuple[bool, str]:
    if os.path.exists(PYTHON_EXECUTABLE_PATH):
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

        if progress_callback:
            progress_callback(0, f'Downloading Python {PYTHON_FULL_VERSION}...')

        ok, temp_path = download_url_to_temp(
            url,
            suffix='.tar.gz',
            not_found_message=f'Python {PYTHON_FULL_VERSION} not available for this platform. URL: {url}',
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            progress_connect=2,
            progress_saved=5,
        )
        if not ok:
            return False, temp_path

        try:
            if progress_callback:
                progress_callback(6, 'Extracting Python...')

            if os.path.exists(PYTHON_DIR):
                shutil.rmtree(PYTHON_DIR)

            os.makedirs(PYTHON_DIR, exist_ok=True)

            with tarfile.open(temp_path, 'r:gz') as tar:
                _safe_extract_tar(tar, PYTHON_DIR)

            if progress_callback:
                progress_callback(9, 'Verifying Python installation...')

            success, verify_msg = verify_standalone_python()

            if success:
                if progress_callback:
                    progress_callback(10, f'Python {PYTHON_FULL_VERSION} installed')

                log('Standalone Python installed successfully', Qgis.Success)
                return True, f'Python {PYTHON_FULL_VERSION} installed successfully'
            return False, f'Verification failed: {verify_msg}'

        except InterruptedError:
            return False, 'Download canceled'
        except Exception as e:
            error_msg = f'Installation failed: {str(e)}'
            log(error_msg, Qgis.Critical)
            if sys.platform == 'win32':
                error_lower = str(e).lower()
                if any(w in error_lower for w in ('denied', 'access', 'permission')):
                    antivirus_help = (
                        'This may be caused by antivirus software blocking '
                        'the extraction.\nPlease try:\n'
                        '  1. Temporarily disable your antivirus\n'
                        f'  2. Add an exclusion for: {PYTHON_DIR}\n'
                        '  3. Try the installation again'
                    )
                    log(antivirus_help, Qgis.Warning)
                    error_msg = f'{error_msg}\n\n{antivirus_help}'
            return False, error_msg
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

def verify_standalone_python() -> Tuple[bool, str]:
    if not os.path.exists(PYTHON_EXECUTABLE_PATH):
        return False, f'Python executable not found at {PYTHON_EXECUTABLE_PATH}'

    if sys.platform != 'win32':
        try:
            os.chmod(PYTHON_EXECUTABLE_PATH, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        except OSError:
            pass

    try:
        result = subprocess.run(
            [PYTHON_EXECUTABLE_PATH, '-c', 'import sys; print(sys.version)'],
            capture_output=True,
            text=True,
            timeout=30,
            env=_get_clean_env(),
            **_get_subprocess_kwargs(),
        )

        if result.returncode == 0:
            version_output = result.stdout.strip().split()[0]
            expected_prefix = f'{PYTHON_VERSION_MAJOR}.{PYTHON_VERSION_MINOR}'
            if not version_output.startswith(expected_prefix):
                msg = f'Version mismatch: downloaded {version_output}, expected {PYTHON_FULL_VERSION}'
                log(msg, Qgis.Warning)
                return False, msg

            log(f'Verified standalone Python: {version_output}', Qgis.Success)

            return True, f'standalone Python {version_output} verified'

        error = result.stderr or 'Unknown error'
        log(f'Python verification failed: {error}', Qgis.Warning)

        return False, f'Verification failed: {error[:100]}'
    except subprocess.TimeoutExpired:
        return False, 'Python verification timed out'
    except Exception as e:
        return False, f'Verification error: {str(e)[:100]}'

def remove_standalone_python() -> Tuple[bool, str]:
    if not os.path.exists(PYTHON_DIR):
        return True, 'Standalone Python not installed'

    try:
        shutil.rmtree(PYTHON_DIR)
        log('Removed standalone Python installation', Qgis.Success)

        return True, 'Standalone Python removed'
    except Exception as e:
        error_msg = f'Failed to remove: {str(e)}'
        log(error_msg, Qgis.Warning)
        return False, error_msg

def uv_exists() -> bool:
    return os.path.exists(UV_EXECUTABLE_PATH)

def download_uv(progress_callback=None, cancel_check=None) -> Tuple[bool, str]:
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
    log(f'Downloading uv {UV_VERSION} from: {url}')

    if progress_callback:
        progress_callback(0, f'Downloading uv {UV_VERSION}...')

    ok, temp_path = download_url_to_temp(
        url,
        suffix=extension,
        not_found_message=f'uv {UV_VERSION} not available for this platform. URL: {url}',
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        progress_connect=5,
        progress_saved=50
    )
    if not ok:
        return False, temp_path

    try:
        if progress_callback:
            progress_callback(60, 'Extracting uv...')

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

        if progress_callback:
            progress_callback(80, 'Verifying uv installation...')

        success, verify_msg = verify_uv()

        if success:
            if progress_callback:
                progress_callback(100, f'uv {UV_VERSION} installed')

            log('uv installed successfully', Qgis.Success)

            return True, f'uv {UV_VERSION} installed successfully'

        shutil.rmtree(UV_DIR, ignore_errors=True)

        return False, f'Verification failed: {verify_msg}'

    except InterruptedError:
        shutil.rmtree(UV_DIR, ignore_errors=True)

        return False, 'Download cancelled'
    except Exception as e:
        shutil.rmtree(UV_DIR, ignore_errors=True)
        error_msg = f'uv installation failed: {str(e)}'
        log(error_msg, Qgis.Critical)

        return False, error_msg
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

def _find_file_in_dir(directory: str, filename: str) -> Optional[str]:
    for root, _dirs, files in os.walk(directory):
        if filename in files:
            return os.path.join(root, filename)

    return None

def verify_uv() -> Tuple[bool, str]:
    if not os.path.exists(UV_EXECUTABLE_PATH):
        return False, f'uv not found at {UV_EXECUTABLE_PATH}'

    try:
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
            **kwargs,
        )

        if result.returncode == 0:
            version_output = result.stdout.strip()
            log(f'Verified uv: {version_output}', Qgis.Success)
            return True, version_output

        error = result.stderr or 'Unknown error'
        log(f'uv verification failed: {error}', Qgis.Warning)

        return False, f'Verification failed: {error[:100]}'

    except subprocess.TimeoutExpired:
        return False, 'uv verification timed out'
    except Exception as e:
        return False, f'Verification error: {str(e)[:100]}'

def remove_uv() -> Tuple[bool, str]:
    if not os.path.exists(UV_DIR):
        return True, 'uv not installed'

    try:
        shutil.rmtree(UV_DIR)
        log('Removed uv installation', Qgis.Success)
        return True, 'uv removed'
    except Exception as e:
        error_msg = f'Failed to remove uv: {str(e)}'
        log(error_msg, Qgis.Warning)
        return False, error_msg

def get_venv_python_executable_path(venv_dir: str = None) -> str:
    if venv_dir is None:
        venv_dir = VENV_DIR

    if sys.platform == 'win32':
        return os.path.join(venv_dir, 'Scripts', 'python.exe')
    else:
        return os.path.join(venv_dir, 'bin', 'python3')

def venv_exists(venv_dir: str = None) -> bool:
    return os.path.exists(get_venv_python_executable_path(venv_dir))

def create_venv(progress_callback=None) -> Tuple[bool, str]:
    if not os.path.exists(PYTHON_EXECUTABLE_PATH):
        return False, 'Standalone Python is not installed'

    if not uv_exists():
        return False, 'uv is not installed'

    if venv_exists():
        log('Virtual environment already exists', Qgis.Info)
        return True, 'Virtual environment already exists'

    if progress_callback:
        progress_callback(15, 'Creating virtual environment...')

    log(f'Creating venv at {VENV_DIR} with {PYTHON_EXECUTABLE_PATH}', Qgis.Info)
    os.makedirs(CACHE_DIR, exist_ok=True)

    if os.path.exists(VENV_DIR):
        shutil.rmtree(VENV_DIR)

    result = subprocess.run(
        [UV_EXECUTABLE_PATH, 'venv', '--python', PYTHON_EXECUTABLE_PATH, VENV_DIR],
        capture_output=True,
        text=True,
        timeout=120,
        env=_get_clean_env(),
        **_get_subprocess_kwargs()
    )

    if result.returncode != 0:
        error = (result.stderr or result.stdout or 'Unknown error').strip()
        log(f'Failed to create venv: {error}', Qgis.Critical)
        shutil.rmtree(VENV_DIR, ignore_errors=True)
        return False, f'Failed to create venv: {error[:300]}'

    if not venv_exists():
        return False, 'Venv created but Python executable not found'

    log('Virtual environment created', Qgis.Success)
    return True, 'Virtual environment created'

def _run_uv_pip_install(args: List[str], progress_callback=None, progress=50, label='Installing packages...') -> Tuple[bool, str]:
    if progress_callback:
        progress_callback(progress, label)

    cmd = [UV_EXECUTABLE_PATH, 'pip', 'install', '--python', get_venv_python_executable_path(), *args]
    log(f'Running: {" ".join(cmd)}', Qgis.Info)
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

def install_dependencies(progress_callback=None, cancel_check=None, cuda_enabled=False) -> Tuple[bool, str]:
    if not venv_exists():
        return False, 'Virtual environment does not exist'

    if not uv_exists():
        return False, 'uv is not installed'

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    # 1) PyTorch
    if cuda_enabled and sys.platform != 'darwin':
        ok, msg = _run_uv_pip_install(
            ['torch', '--index-url', 'https://download.pytorch.org/whl/cu128'],
            progress_callback,
            progress=30,
            label='Installing PyTorch (CUDA)...'
        )
    else:
        ok, msg = _run_uv_pip_install(
            ['torch'],
            progress_callback,
            progress=30,
            label='Installing PyTorch...'
        )

    if not ok:
        return False, f'PyTorch install failed: {msg}'

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    # 2) Core packages
    ok, msg = _run_uv_pip_install(BASE_PACKAGES, progress_callback, progress=55, label='Installing GeoLABEL packages...')

    if not ok:
        return False, f'Package install failed: {msg}'

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    # 3) SAM2 from GitHub
    ok, msg = _run_uv_pip_install(
        ['git+https://github.com/facebookresearch/sam2.git'],
        progress_callback,
        progress=80,
        label='Installing SAM2...'
    )

    if not ok:
        return False, f'SAM2 install failed: {msg}'

    with open(DEPS_HASH_FILE, 'w') as f:
        f.write(_INSTALL_LOGIC_VERSION)

    return True, 'Dependencies installed'

def verify_venv_packages() -> Tuple[bool, str]:
    if not venv_exists():
        return False, 'Virtual environment does not exist'

    imports = ', '.join(VERIFY_IMPORTS)
    code = f'import {imports}; print("ok")'
    result = subprocess.run(
        [get_venv_python_executable_path(), '-c', code],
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

def get_venv_status() -> Tuple[bool, str]:
    if not os.path.exists(PYTHON_EXECUTABLE_PATH):
        return False, 'Standalone Python not installed'

    if not uv_exists():
        return False, 'uv not installed'

    if not venv_exists():
        return False, 'Virtual environment not installed'

    if not os.path.exists(DEPS_HASH_FILE):
        return False, 'Dependencies not installed'

    return verify_venv_packages()

def create_venv_and_install(progress_callback=None, cancel_check=None, cuda_enabled=False) -> Tuple[bool, str]:
    """Full Local-mode bootstrap: Python → uv → venv → packages."""

    if progress_callback:
        progress_callback(0, 'Downloading Python runtime...')

    ok, msg = download_standalone_python(progress_callback, cancel_check)

    if not ok:
        return False, msg

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    if progress_callback:
        progress_callback(12, 'Downloading uv...')

    ok, msg = download_uv(progress_callback, cancel_check)

    if not ok:
        return False, msg

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    ok, msg = create_venv(progress_callback)

    if not ok:
        return False, msg

    if cancel_check and cancel_check():
        return False, 'Installation canceled'

    ok, msg = install_dependencies(progress_callback, cancel_check, cuda_enabled)

    if not ok:
        return False, msg

    if progress_callback:
        progress_callback(95, 'Verifying installation...')

    ok, msg = verify_venv_packages()

    if not ok:
        return False, msg

    if progress_callback:
        progress_callback(100, 'Local mode ready')

    log('Local-mode environment ready', Qgis.Success)
    return True, 'Local-mode environment ready'

def remove_venv() -> Tuple[bool, str]:
    if not os.path.exists(VENV_DIR):
        return True, 'Virtual environment not installed'
    try:
        shutil.rmtree(VENV_DIR)
        log('Removed virtual environment', Qgis.Success)
        return True, 'Virtual environment removed'
    except Exception as e:
        return False, f'Failed to remove venv: {e}'

def is_local_server_running():
    if _server is None:
        return False
    else:
        return _server.poll() is None

def wait_until_online(timeout_s=120.0):
    deadline = time.time() + timeout_s
    last_error = 'Server did not come online'

    while time.time() < deadline:
        if _server is not None and _server.poll() is not None:
            stderr = ''

            if _server.stderr:
                try:
                    stderr = _server.stderr.read().decode('utf-8', errors='replace')[:500]
                except Exception:
                    pass
            return False, f'Local server exited early. {stderr}'.strip()

        try:
            response = requests.get(f'{BASE_URL}/', timeout=2)

            if response.ok:
                log('Local server online', Qgis.Info)
                return True, 'Local server online'
        except Exception as e:
            last_error = str(e)

        time.sleep(0.5)

    return False, f'Timed out waiting for local server: {last_error}'

def start_local_server(wait=True):
    """Start uvicorn for app_local:app using the Local-mode venv."""

    global _server

    if is_local_server_running():
        log('Local server already running', Qgis.Info)
        return True, 'Local server already running'

    ready, status_msg = get_venv_status()

    if not ready:
        return False, f'Local environment not ready: {status_msg}'

    python_path = get_venv_python_executable_path()
    plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cmd = [python_path, '-m', 'uvicorn', 'app_local:app', '--host', HOST, '--port', str(PORT)]
    log(f'Starting local server: {" ".join(cmd)} (cwd={plugin_dir})', Qgis.Info)
    popen_kwargs = dict(_get_subprocess_kwargs())
    _server = subprocess.Popen(cmd, cwd=plugin_dir, env=_get_clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **popen_kwargs)

    if not wait:
        return True, 'Local server starting'

    ok, msg = wait_until_online()

    if not ok:
        stop_local_server()
        return False, msg

    return True, msg

def stop_local_server():
    """Terminate the local uvicorn process if it is running."""

    global _server

    if _server is not None:
        if _server.poll() is None:
            log('Stopping local server', Qgis.Info)
            _server.terminate()

            try:
                _server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _server.kill()
                _server.wait(timeout=5)

        _server = None
