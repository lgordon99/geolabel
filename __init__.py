import importlib
import subprocess
import sys
from pathlib import Path

from . import server

# User-writable install dir for the uv fallback (no sudo / no QGIS site-packages write)
USER_PKGS = Path.home() / '.geolabel_qgis_pkgs'

def _qgis_python():
    """Return the QGIS Python interpreter path used for pip/uv --python."""

    if sys.platform != 'win32':
        return sys.executable

    # On Windows, sys.executable is often qgis-bin.exe; prefer apps/Python*/python.exe
    candidate = Path(sys.prefix) / 'python.exe'

    if candidate.is_file():
        return str(candidate)

    exe = Path(sys.executable)

    for parent in exe.parents:
        matches = list(parent.glob('apps/Python*/python.exe'))

        if matches:
            return str(matches[0])

    return None

def _run(cmd):
    """Run a subprocess, reusing server.py kwargs to hide the Windows console."""

    kwargs = dict(capture_output=True, text=True)
    kwargs.update(server._get_subprocess_kwargs())
    return subprocess.run(cmd, **kwargs)

def _try_import():
    """Clear import caches and import rasterio (after a fresh install)."""

    importlib.invalidate_caches()
    importlib.import_module('rasterio')

def _fmt(result, cmd, label):
    """Format subprocess stdout/stderr for error dialogs and the message log."""

    return (
        f'{label} (exit {result.returncode})\n'
        f'cmd={cmd}\n'
        f'stdout:\n{result.stdout or "(empty)"}\n'
        f'stderr:\n{result.stderr or "(empty)"}'
    )

def _ensure_rasterio():
    """Ensure rasterio is importable. Returns (ok, detail); detail is empty on success.

    Order: already installed → pip into QGIS Python → uv --target USER_PKGS (no sudo).
    """

    # So a previous uv --target install is visible on later loads
    sys.path.insert(0, str(USER_PKGS))

    try:
        importlib.import_module('rasterio')
        return True, ''
    except ImportError:
        pass

    python = _qgis_python()

    if not python:
        return False, (
            f'Could not find QGIS Python.\n'
            f'sys.executable={sys.executable!r}\n'
            f'sys.prefix={sys.prefix!r}\n'
            f'sys.version={sys.version!r}'
        )

    # Primary path (works for typical Windows QGIS installs that ship pip)
    pip_cmd = [python, '-m', 'pip', 'install', 'rasterio']
    pip_detail = ''

    try:
        result = _run(pip_cmd)

        if result.returncode == 0:
            try:
                _try_import()
                return True, ''
            except Exception as e:
                pip_detail = f'pip succeeded but import rasterio failed:\n{type(e).__name__}: {e}'
        else:
            pip_detail = _fmt(result, pip_cmd, 'pip failed')
    except Exception as e:
        # e.g. Linux where QGIS Python has no pip module
        pip_detail = f'Failed to run pip:\ncmd={pip_cmd}\n{type(e).__name__}: {e}'

    # Fallback: reuse server.py uv download/cache under ~/.geolabel_runtime/uv
    ok, uv_msg = server.download_uv(lambda *_: None)  # no UI progress at plugin load

    if not ok:
        return False, f'{pip_detail}\n\nuv fallback failed:\n{uv_msg}'

    USER_PKGS.mkdir(parents=True, exist_ok=True)
    uv_cmd = [
        server.UV_EXECUTABLE_PATH, 'pip', 'install',
        '--python', python, '--target', str(USER_PKGS), 'rasterio',
    ]

    try:
        uv_result = _run(uv_cmd)
    except Exception as e:
        return False, f'{pip_detail}\n\nFailed to run uv:\ncmd={uv_cmd}\n{type(e).__name__}: {e}'

    if uv_result.returncode != 0:
        return False, f'{pip_detail}\n\n{_fmt(uv_result, uv_cmd, "uv pip failed")}'

    try:
        _try_import()
        return True, ''
    except Exception as e:
        return False, (
            f'{pip_detail}\n\n'
            f'uv pip succeeded but import rasterio failed:\n'
            f'{type(e).__name__}: {e}\n'
            f'stdout:\n{uv_result.stdout or "(empty)"}\n'
            f'stderr:\n{uv_result.stderr or "(empty)"}'
        )

def classFactory(iface):
    """QGIS plugin entry point: require rasterio, then load GeoLABEL."""

    ok, detail = _ensure_rasterio()

    if not ok:
        print(detail)  # QGIS Python Console

        try:
            from qgis.core import QgsMessageLog, Qgis
            QgsMessageLog.logMessage(detail, 'GeoLABEL', Qgis.Critical)
        except Exception:
            pass

        from qgis.PyQt.QtWidgets import QMessageBox

        py = _qgis_python() or r'<QGIS>\apps\Python3x\python.exe'
        # Keep dialog readable; full text is in the log / print
        short = detail if len(detail) < 1500 else detail[:1500] + '\n\n...(truncated; see GeoLABEL message log)'
        QMessageBox.critical(
            None,
            'GeoLABEL',
            'Could not install rasterio into QGIS Python.\n\n'
            f'Manual install:\n  "{py}" -m pip install rasterio\n\n'
            f'Or (no sudo):\n  uv pip install --python "{py}" --target "{USER_PKGS}" rasterio\n\n'
            f'{short}'
        )
        raise ImportError(f'Missing dependency: rasterio\n{detail}')

    from .geolabel import GeoLABEL

    return GeoLABEL(iface)
