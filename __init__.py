import importlib
import subprocess
import sys
from pathlib import Path

def _qgis_python():
    if sys.platform != 'win32':
        return sys.executable

    candidate = Path(sys.prefix) / 'python.exe'

    if candidate.is_file():
        return str(candidate)

    exe = Path(sys.executable)

    for parent in exe.parents:
        matches = list(parent.glob('apps/Python*/python.exe'))

        if matches:
            return str(matches[0])

    return None

def _ensure_rasterio():
    """Returns (ok, detail). detail is empty on success."""

    try:
        importlib.import_module('rasterio')
        return True, ''
    except ImportError:
        pass

    python = _qgis_python()

    if not python:
        return False, (
            f'Could not find QGIS python.exe.\n'
            f'sys.executable={sys.executable!r}\n'
            f'sys.prefix={sys.prefix!r}\n'
            f'sys.version={sys.version!r}'
        )

    cmd = [python, '-m', 'pip', 'install', 'rasterio']
    kwargs = dict(capture_output=True, text=True)

    if sys.platform == 'win32' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

    try:
        result = subprocess.run(cmd, **kwargs)
    except Exception as e:
        return False, f'Failed to run pip:\ncmd={cmd}\n{type(e).__name__}: {e}'

    if result.returncode != 0:
        return False, (
            f'pip failed (exit {result.returncode})\n'
            f'cmd={cmd}\n'
            f'stdout:\n{result.stdout or "(empty)"}\n'
            f'stderr:\n{result.stderr or "(empty)"}'
        )

    try:
        importlib.invalidate_caches()
        importlib.import_module('rasterio')
        return True, ''
    except Exception as e:
        return False, (
            f'pip succeeded but import rasterio failed:\n'
            f'{type(e).__name__}: {e}\n'
            f'stdout:\n{result.stdout or "(empty)"}\n'
            f'stderr:\n{result.stderr or "(empty)"}'
        )

def classFactory(iface):
    ok, detail = _ensure_rasterio()

    if not ok:
        print(detail)  # QGIS Python Console / message log often shows this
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
            f'{short}'
        )
        raise ImportError(f'Missing dependency: rasterio\n{detail}')

    from .geolabel import GeoLABEL

    return GeoLABEL(iface)