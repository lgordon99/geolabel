import importlib
import subprocess
import sys

def _ensure_rasterio():
    try:
        importlib.import_module('rasterio')
        return True
    except ImportError:
        pass

    cmd = [sys.executable, '-m', 'pip', 'install', '--user', 'rasterio']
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
        QMessageBox.critical(
            None,
            'GeoLABEL',
            'Could not install "rasterio" into QGIS Python.\n\n'
            'In the OSGeo4W Shell or QGIS Python, run:\n'
            '  python -m pip install rasterio',
        )
        raise ImportError('Missing dependency: rasterio')

    from .geolabel import GeoLABEL

    return GeoLABEL(iface)