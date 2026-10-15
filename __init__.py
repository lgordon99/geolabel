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
    try:
        importlib.import_module('rasterio')
        return True
    except ImportError:
        pass

    python = _qgis_python()
    if not python:
        return False

    cmd = [python, '-m', 'pip', 'install', 'rasterio']
    kwargs = {}
    if sys.platform == 'win32' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    try:
        subprocess.check_call(cmd, **kwargs)
        importlib.invalidate_caches()
        importlib.import_module('rasterio')
        return True
    except Exception:
        return False

def classFactory(iface):
    if not _ensure_rasterio():
        from qgis.PyQt.QtWidgets import QMessageBox
        py = _qgis_python() or r'<QGIS>\apps\Python3x\python.exe'
        QMessageBox.critical(
            None,
            'GeoLABEL',
            'Could not install rasterio into QGIS Python.\n\n'
            f'Run this in a terminal (not inside QGIS):\n'
            f'  "{py}" -m pip install rasterio',
        )
        raise ImportError('Missing dependency: rasterio')
    from .geolabel import GeoLABEL
    return GeoLABEL(iface)