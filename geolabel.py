# imports
from . import raster_operations, server
from qgis.core import (
    Qgis,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsFeature,
    QgsGeometry,
    QgsRectangle,
    QgsFields,
    QgsField,
    QgsVectorFileWriter,
    QgsCoordinateTransformContext,
    QgsSymbol,
    QgsMessageLog,
    QgsExpressionContextUtils,
    QgsProperty,
    QgsRuleBasedRenderer,
    QgsRasterRange,
    QgsLayerTreeGroup,
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsPointXY
)
from qgis.gui import QgsMapToolIdentifyFeature, QgsMapToolEmitPoint, QgsMapToolPan
from qgis.PyQt.QtCore import Qt, QMetaType, QTimer, QEvent, QEventLoop, QObject, QBuffer, QIODevice, QSize, pyqtSignal
from qgis.PyQt.QtGui import QIcon, QColor, QKeySequence, QImage
from qgis.PyQt.QtWidgets import (
    QAction,
    QLabel,
    QVBoxLayout,
    QWidget,
    QDockWidget,
    QPushButton,
    QFileDialog,
    QComboBox,
    QHBoxLayout,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QGroupBox,
    QSizePolicy,
    QAbstractItemView,
    QCheckBox,
    QScrollArea,
    QApplication,
    QLineEdit,
    QRadioButton,
    QProgressBar,
    QShortcut,
    QAbstractItemDelegate,
    QToolButton,
    QAbstractButton,
    QMessageBox,
    QInputDialog
)
from rasterio.windows import from_bounds, Window
from contextlib import contextmanager
import base64
import functools
import qgis.utils
import configparser
import json
import math
import numpy as np
import os
import rasterio
import rasterio.features
import rasterio.mask
import requests
import secrets
import shutil
import subprocess
import sys
import threading
import time

try:
    from qgis.PyQt import sip
except ImportError:
    import sip

light_red = QColor(255, 200, 200)
light_blue = QColor(200, 200, 255)
no_sites_text = '🗺️ Create a layer group for each site and add the corresponding TIFF(s).'
roi_prompt = 'Select a site if you want to draw a region of interest'
# Remote TIFFs are shown by the RemoteRaster plugin: a tile layer (display tiles rendered on the cluster) above a data layer (the original pixels,
# read through the gateway). GeoLABEL's site tables use the data layer. These are RemoteRaster's layer properties, which it keeps for GeoLABEL
RR_TILE_PROPERTY = 'remoteraster/path' # on a tile layer: the cluster file it shows
RR_DATA_PROPERTY = 'remoteraster/data_for' # on a data layer: the cluster file whose pixels it reads
RR_BANDS_PROPERTY = 'remoteraster/bands' # on a tile layer: the bands it shows, e.g. "4,3,2", or empty for the default
RR_BACKDROP_PROPERTY = 'remoteraster/backdrop_for' # on a backdrop (a small image of the whole raster under its tile layer): not a TIFF of the site
# A remote TIFF's key in the metadata: its path on the cluster, as its data layer's source changes with RemoteRaster's gateway address and token
REMOTE_KEY_PREFIX = 'remoteraster:'
SERVER_TOKEN_HEADER = 'X-GeoLABEL-Token' # request_check.TOKEN_HEADER (that module needs the servers' packages, which QGIS's Python lacks)
PANEL_GRADIENT = 'qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #23cccf, stop: 1 #AFE1AF)'
# RemoteRaster's remote file browser in GeoLABEL's colors (see _browse_for_base_dir): the panel's gradient, pink buttons and a pink selection
BROWSER_STYLES = {
    'background': PANEL_GRADIENT,
    'button': ('QPushButton { border: none; border-radius: 4px; padding: 6px 12px; background-color: #ffccf9; color: #2c3e50; } '
               'QPushButton:hover { background-color: #faa2f4; } '
               'QPushButton:disabled { color: #9aa8b5; background-color: #fbe6f8; }'),
    'secondary_button': ('QPushButton { border: 1px solid #f0a6e8; border-radius: 4px; padding: 5px 12px; background-color: #ffffff; color: #2c3e50; } '
                         'QPushButton:hover { background-color: #ffe6fc; } '
                         'QPushButton:disabled { color: #9aa8b5; border-color: #e8d5e5; background-color: #f8f4f7; }'),
    'input': ('QLineEdit { border: 1px solid #ced4da; border-radius: 4px; padding: 4px 8px; background-color: #ffffff; color: #2c3e50; } '
              'QLineEdit:hover, QLineEdit:focus { border-color: #e879f9; } '
              'QLineEdit:disabled { color: #9aa8b5; background-color: #f4f6f8; }'),
    'list': ('QListWidget { border: 1px solid #ced4da; border-radius: 6px; padding: 4px; background-color: #ffffff; color: #2c3e50; outline: none; } '
             'QListWidget::item { padding: 5px 8px; border-radius: 4px; } '
             'QListWidget::item:hover { background-color: #ffe6fc; } '
             'QListWidget::item:selected { background-color: #faa2f4; color: #2c3e50; }'),
}

def _resolve_docker_path():
    found = shutil.which('docker')

    if found:
        return found

    if sys.platform == 'darwin':
        mac = '/Applications/Docker.app/Contents/Resources/bin/docker'

        if os.path.isfile(mac):
            return mac
    elif sys.platform == 'win32':
        for candidate in (
            os.path.expandvars(r'%ProgramFiles%\Docker\Docker\resources\bin\docker.exe'),
            os.path.expandvars(r'%ProgramFiles%\Docker\Docker\resources\docker.exe')
        ):
            if os.path.isfile(candidate):
                return candidate
    else:
        for candidate in (
            '/usr/bin/docker',
            '/usr/local/bin/docker',
            os.path.expanduser('~/.docker/bin/docker'),
        ):
            if os.path.isfile(candidate):
                return candidate

    return None # returns None if the docker executable is not found

def _is_site_tiff(layer):
    """Whether a layer is a TIFF GeoLABEL works with: a local .tif/.tiff file, or a remote TIFF's RemoteRaster data layer (a COG or a mosaic VRT)."""

    if not isinstance(layer, QgsRasterLayer) or layer.customProperty(RR_BACKDROP_PROPERTY):
        return False

    return bool(layer.customProperty(RR_DATA_PROPERTY)) or layer.source().lower().endswith(('.tif', '.tiff'))

def _tiff_key(layer):
    """A site TIFF's key in the metadata: a local TIFF's source, or a remote TIFF's cluster path (see REMOTE_KEY_PREFIX)."""

    path = layer.customProperty(RR_DATA_PROPERTY)

    return f'{REMOTE_KEY_PREFIX}{path}' if path else layer.source()

class FocusLineEdit(QLineEdit):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)

        # Force the application to recognize this specific window as active
        window = self.window()
        QApplication.setActiveWindow(window) # sets the window as active
        window.raise_() # brings the window to the front
        window.activateWindow() # activates the window

        self.setFocus(Qt.FocusReason.MouseFocusReason) # sets the focus to the window

class _PatchFocusTool(QgsMapToolIdentifyFeature):
    def __init__(self, canvas, on_feature):
        super().__init__(canvas)
        self.featureIdentified.connect(on_feature)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

class _ResizeFilter(QObject):
    def __init__(self, on_resize):
        super().__init__()

        self._on_resize = on_resize

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self._on_resize()

        return False

class _SegmentationPromptTool(QgsMapToolEmitPoint):
    def __init__(self, canvas, on_clicked):
        super().__init__(canvas)

        self._on_clicked = on_clicked

    def canvasReleaseEvent(self, event):
        self._on_clicked(self.toMapCoordinates(event.pos()))

class _NdjsonStream(QObject):
    """POSTs to a gateway endpoint on a background thread and emits each NDJSON line on the main thread, so QGIS stays responsive while it waits."""

    message = pyqtSignal(object)
    failed = pyqtSignal(str)
    finished = pyqtSignal() # after the last message or failure

    def __init__(self, url, payload, headers=None):
        super().__init__()

        self._url = url
        self._payload = payload
        self._headers = headers

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            response = requests.post(self._url, json=self._payload, headers=self._headers, stream=True, timeout=(10, None))

            for line in response.iter_lines():
                if line:
                    self.message.emit(json.loads(line.decode('utf-8')))
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)
        finally:
            self.finished.emit()

class GeoLABEL:
    def __init__(self, interface):
        self.interface = interface
        self.icon_path = os.path.join(os.path.dirname(__file__), 'icon.png')
        self.project = QgsProject.instance() # gets the currently active project in QGIS
        self.root = self.project.layerTreeRoot()
        self.is_open_project = bool(self.project.fileName()) # returns True if a project is currently open (i.e., if the project has a file name), otherwise returns False
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved
        self.signals_connected = False
        self.mode = None
        self.box_style = 'QGroupBox { border: none; font-weight: bold; background-color: rgba(240, 240, 240, 0.8); border-radius: 4px; margin-top: 25px; }' # defines the style for section headers
        self.button_style = "QPushButton { border: none; border-radius: 4px; padding: 6px 12px; background-color: #ffccf9 } QPushButton:hover { background-color: #faa2f4; } QPushButton:disabled { padding: 6px 12px; background-color: #ffccf9; }"
        self.dropdown_style = """
            QComboBox { 
                border: 1px solid #ced4da; 
                border-radius: 4px; 
                padding: 4px 8px; 
                background-color: #ffffff;
                color: #2c3e50;
            } 
            QComboBox:hover { 
                border-color: #3498db; 
            }
            QComboBox QAbstractItemView {
                background-color: #ffffff;
                selection-background-color: #3498db;
                selection-color: #ffffff;
                outline: none;
            }
        """ 
        self.plus_button_style = """
        QPushButton { 
            border-radius: 12px; 
            border: 1px solid #90caf9; 
            background: white; 
            color: #1976d2; 
            font-weight: bold; 
            font-size: 16px;
        }
        QPushButton:hover { 
            background: #e3f2fd; 
        }"""
        self.is_unloaded = False
        self.version_logged = False # logged once, when the panel is first opened (see _show_message_log_tab)
        self._replacing_tiffs = False
        self.remote_dir = None
        self._pending_uploads = {} # local TIFF path -> HPC path, for projects that mix local and remote TIFFs
        # Secret in RemoteRaster's file and tile URLs while its gateway is mounted in GeoLABEL's. Made anew each session and never saved, since
        # those URLs are saved in project files, which get shared; RemoteRaster rebuilds them from its layer properties when a project opens
        self.remoteraster_token = secrets.token_urlsafe(24)
        # Secret that every request to GeoLABEL's own servers (the SSH gateway, the model server) carries, so other programs on this computer,
        # e.g. a web page in a browser, and the cluster's other users can't use them (see request_check.py). Made anew each session, never saved
        self.server_token = secrets.token_urlsafe(32)
        self.remoteraster_hosting = None # (url, token, tile port) RemoteRaster's gateway was mounted with in GeoLABEL's, while that runs (see _keep_remoteraster_hosted)
        self.hosting_timer = QTimer() # checks that RemoteRaster still uses GeoLABEL's gateway, e.g. after RemoteRaster is reloaded on its own
        self.hosting_timer.setInterval(2000)
        self.hosting_timer.timeout.connect(self._remoteraster)
        self.zoom_when_remote_ready = False # a project opened before logging in: zoom to its remote TIFFs once RemoteRaster can read them
        self.docker_path = _resolve_docker_path() # resolves the path to the docker executable

    def initGui(self): # called when the plugin is loaded
        # Remove any leftover actions/docks from previous instances
        for action in self.interface.mainWindow().findChildren(QAction, 'GeoLABELAction'):
            self.interface.removeToolBarIcon(action)
            self.interface.removePluginMenu('&GeoLABEL', action)
            action.deleteLater()

        for dock in self.interface.mainWindow().findChildren(QDockWidget, 'GeoLABELPanel'):
            self.interface.removeDockWidget(dock)
            dock.deleteLater()

        # ICON
        self.icon = QAction(QIcon(self.icon_path), 'GeoLABEL', self.interface.mainWindow()) # creates the toolbar icon
        self.icon.setObjectName('GeoLABELAction')
        self.icon.setCheckable(True) # makes it so that clicking the icon opens and closes the panel
        self.icon.toggled.connect(self._toggle_panel) # connects the icon's toggled signal to the method that handles panel visibility
        self.interface.addToolBarIcon(self.icon) # adds the icon to the toolbar
        self.interface.addPluginToMenu('&GeoLABEL', self.icon) # adds the icon to the plugin menu

        self._create_panel()
        QApplication.instance().aboutToQuit.connect(self._cancel_remote_job_on_quit)

    def _toggle_panel(self, checked):
        self.panel.setVisible(checked)

        if checked:
            self._place_remoteraster_below()
            self._show_message_log_tab()

    def _place_remoteraster_below(self):
        """
        Docks RemoteRaster's panel directly under GeoLABEL's, which uses it for remote TIFFs, when both are docked on the same side and it isn't
        there already (e.g. it loaded first, or was reloaded). Left where it is if the user floated it, tabbed it, or moved it to another side.
        """

        remoteraster = qgis.utils.plugins.get('remoteraster')
        other = getattr(remoteraster, 'panel', None)
        window = self.interface.mainWindow()

        if self.is_unloaded or getattr(self, 'panel', None) is None or other is None or sip.isdeleted(other) or not hasattr(window, 'dockWidgetArea'):
            return

        if other.isFloating() or self.panel.isFloating() or window.dockWidgetArea(other) != window.dockWidgetArea(self.panel) or window.tabifiedDockWidgets(other):
            return

        if other.isVisible() and self.panel.isVisible() and other.geometry().top() >= self.panel.geometry().bottom(): # already below
            return

        window.splitDockWidget(self.panel, other, Qt.Orientation.Vertical)

    def _show_message_log_tab(self):
        """
        Opens the Log Messages panel on the GeoLABEL tab (or just the panel, in older QGIS versions). QGIS makes the tab when the first GeoLABEL
        message is logged, so the versions are logged first (useful in bug reports too).
        """

        if not self.version_logged:
            self.version_logged = True
            from osgeo import gdal # QGIS's GDAL (rasterio may bring its own)

            metadata = configparser.ConfigParser()
            metadata.read(os.path.join(os.path.dirname(__file__), 'metadata.txt'))
            QgsMessageLog.logMessage(f'GeoLABEL {metadata.get("general", "version", fallback="?")}, QGIS {Qgis.version()}, GDAL {gdal.__version__}, '
                                     f'Python {sys.version.split()[0]}, {sys.platform}', 'GeoLABEL', Qgis.Info)

        QTimer.singleShot(0, self._open_message_log) # after the log viewer has made the tab

    def _open_message_log(self):
        if self.is_unloaded:
            return

        try:
            self.interface.openMessageLog('GeoLABEL')
        except TypeError: # older QGIS versions: openMessageLog takes no tab name
            self.interface.openMessageLog()

    def _create_panel(self):
        # PANEL
        self.panel = QDockWidget('GeoLABEL', self.interface.mainWindow()) # creates a dockable panel with the title 'GeoLABEL' and sets the main window as its parent
        self.panel.setObjectName('GeoLABELPanel')
        self.panel.setWindowIcon(QIcon(self.icon_path)) # sets the panel's icon to the plugin's icon
        self.panel.visibilityChanged.connect(self._sync_action_state) # connects the panel's visibility to the icon's checked state so that they stay in sync
        self.resize_filter = _ResizeFilter(self._update_patches_table_max_height)
        self.panel.installEventFilter(self.resize_filter)

        scroll = QScrollArea() # creates a scroll area to hold the panel's content
        scroll.setWidgetResizable(True) # allows the scroll area to resize with the panel
        container = QWidget() # creates a container widget to hold the panel's content
        container.setObjectName('geolabelContainer')
        container.setStyleSheet(f'QWidget#geolabelContainer {{ background: {PANEL_GRADIENT}; }}')
        scroll.setWidget(container) # sets the container widget as the main content of the scroll area
        self.panel.setWidget(scroll) # sets the container widget as the main content of the panel
        self.interface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        QTimer.singleShot(0, self._place_remoteraster_below) # once QGIS has loaded the other plugins and restored the window's layout
        layout = QVBoxLayout(container) # creates a vertical box layout and sets it as the layout for the container widget
        layout.setSpacing(5) # sets the spacing between widgets in the layout

        # PROJECT LABEL #
        self.project_label = QLabel('Open an existing QGIS project or save a new one to get started.')
        font = self.project_label.font()
        font.setBold(True)
        self.project_label.setFont(font)

        # FOLDER #
        self.folder_container = QWidget()
        folder_layout = QHBoxLayout(self.folder_container)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        self.folder_button = QPushButton('')
        self.folder_button.setStyleSheet(self.button_style)
        self.folder_button.clicked.connect(self._select_folder)
        folder_layout.addWidget(QLabel('📁 Folder:'))
        folder_layout.addWidget(self.folder_button)
        folder_layout.addStretch()
        self.folder_container.setVisible(self.is_open_project) # shows the folder button if a project is open, hides it if no project is open

        # SITES HEADER #
        self.sites_section = QWidget()
        sites_section_layout = QVBoxLayout(self.sites_section)
        sites_section_layout.setContentsMargins(0, 0, 0, 0)
        sites_section_layout.setSpacing(2)

        self.sites_header = QWidget()
        sites_header_layout = QHBoxLayout(self.sites_header)
        sites_header_layout.setContentsMargins(0, 0, 0, 0)

        self.sites_label = QLabel('🗺️ 0 sites')
        self.add_site_button = QPushButton('+')
        self.add_site_button.setFixedSize(24, 24)
        self.add_site_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_site_button.setStyleSheet(self.plus_button_style)
        self.add_site_button.clicked.connect(self._show_site_input)

        self.site_input = FocusLineEdit()
        self.site_input.setPlaceholderText('Enter a site name')
        self.site_input.setFixedWidth(self.site_input.fontMetrics().horizontalAdvance(self.site_input.placeholderText()) + 10)
        self.site_input.textChanged.connect(self._update_site_input_width)
        self.site_input.editingFinished.connect(self._on_site_added)
        self.site_input.setVisible(False)

        self.add_hpc_tiffs_button = QPushButton('☁️ Add remote TIFFs')
        self.add_hpc_tiffs_button.setStyleSheet(self.button_style)
        self.add_hpc_tiffs_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_hpc_tiffs_button.setToolTip('Add TIFFs that live on the HPC to a site, without downloading them, with the RemoteRaster plugin.')
        self.add_hpc_tiffs_button.clicked.connect(self._on_add_hpc_tiffs_clicked)
        self.add_hpc_tiffs_button.setVisible(False) # shown by _update_sites_text once there is a site

        self.sites_tip_label = QLabel('Drag TIFF(s) into the site group in the Layers panel, or click ☁️ Add remote TIFFs.')
        self.sites_tip_label.setWordWrap(True)
        self.sites_tip_label.setVisible(False)

        self.hpc_load_label = QLabel('')
        self.hpc_load_label.setWordWrap(True)
        self.hpc_load_label.setVisible(False)

        sites_header_layout.addWidget(self.sites_label)
        sites_header_layout.addWidget(self.add_site_button)
        sites_header_layout.addWidget(self.site_input)
        sites_header_layout.addWidget(self.add_hpc_tiffs_button)
        sites_header_layout.addStretch()

        sites_section_layout.addWidget(self.sites_header)
        sites_section_layout.addWidget(self.sites_tip_label)
        self.sites_section.setVisible(False)

        # HPC SECTION (below the site tables): logging in to add or load remote TIFFs (their copies, mosaics and display are RemoteRaster's, in its panel)
        self.hpc_section = QWidget()
        hpc_section_layout = QVBoxLayout(self.hpc_section)
        hpc_section_layout.setContentsMargins(0, 0, 0, 0)
        hpc_section_layout.setSpacing(2)
        hpc_section_layout.addWidget(self.hpc_load_label)
        self.sites_hpc_layout = QVBoxLayout() # holds the HPC connection form while connecting to add remote TIFFs
        self.sites_hpc_layout.setContentsMargins(0, 0, 0, 0)
        hpc_section_layout.addLayout(self.sites_hpc_layout)

        # MODALITIES #
        self.modality_container = QWidget()
        modalities_layout = QVBoxLayout(self.modality_container)
        modalities_layout.setContentsMargins(0, 0, 0, 0)

        ## MODALITY HEADER ##
        modality_header_layout = QHBoxLayout()
        modality_header_layout.setContentsMargins(0, 0, 0, 0)
        modality_modality_tags_container = QWidget()
        self.modality_tags_layout = QHBoxLayout(modality_modality_tags_container)
        self.modality_tags_layout.setContentsMargins(0, 0, 0, 0)

        self.add_modality_button = QPushButton('+')
        self.add_modality_button.setFixedSize(24, 24)
        self.add_modality_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_modality_button.setStyleSheet(self.plus_button_style)
        self.add_modality_button.clicked.connect(self._show_modality_input)

        modality_header_layout.addWidget(QLabel('🛰️ Modalities:'))
        modality_header_layout.addWidget(modality_modality_tags_container)
        modality_header_layout.addWidget(self.add_modality_button)
        modality_header_layout.addStretch()

        ## MODALITY INPUT ##
        self.modality_input = FocusLineEdit()
        self.modality_input.setPlaceholderText('Enter a modality name (e.g. RGB, thermal, LiDAR)')
        self.modality_input.setFixedWidth(self.modality_input.fontMetrics().horizontalAdvance(self.modality_input.placeholderText()) + 10)
        self.modality_input.textChanged.connect(self._update_modality_input_width)
        self.modality_input.editingFinished.connect(self._on_modality_added)
        self.modality_input.setVisible(False)

        modalities_layout.addLayout(modality_header_layout)
        modalities_layout.addWidget(self.modality_input)
        self.modality_container.setVisible(False)

        # SITES BOX SECTION #
        self.sites_box = QGroupBox('📍 Sites') 
        self.sites_box.setStyleSheet(self.box_style)
        self.sites_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        sites_layout = QVBoxLayout(self.sites_box)
        sites_layout.setContentsMargins(0, 0, 0, 0)
        self.site_tables_layout = QVBoxLayout()

        self.sites_fix_label = QLabel('')
        self.sites_fix_label.setWordWrap(True)
        self.sites_fix_label.setStyleSheet('QLabel {padding: 10px 10px 10px 10px; color: red;}')

        sites_layout.addLayout(self.site_tables_layout)
        sites_layout.addWidget(self.sites_fix_label)
        self.sites_box.setVisible(False)

        # SETUP SECTION #
        self.setup_box = QGroupBox('🛠️ Setup')
        self.setup_box.setStyleSheet(self.box_style)
        self.setup_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        self.setup_layout = QVBoxLayout(self.setup_box)

        ## ROI ##
        self.sites_dropdown_container = QWidget()
        roi_layout = QHBoxLayout(self.sites_dropdown_container)
        roi_layout.setContentsMargins(0, 0, 0, 0)

        self.sites_dropdown = QComboBox()
        self.sites_dropdown.setStyleSheet(self.dropdown_style)
        self.sites_dropdown.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.sites_dropdown.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.sites_dropdown.currentTextChanged.connect(self._on_site_selected)

        roi_done_button = QPushButton('Crop TIFFs to ROIs')
        roi_done_button.setStyleSheet(self.button_style)
        roi_done_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        roi_done_button.clicked.connect(self._on_roi_done_clicked)

        roi_layout.addWidget(self.sites_dropdown)
        roi_layout.addWidget(roi_done_button)
        roi_layout.addStretch()

        ## DOMAIN KNOWLEDGE ##
        self.domain_knowledge_container = QWidget()
        domain_knowledge_layout = QVBoxLayout(self.domain_knowledge_container)
        domain_knowledge_layout.setContentsMargins(0, 0, 0, 0)

        ### DOMAIN KNOWLEDGE HEADER ###
        domain_knowledge_header_layout = QHBoxLayout()
        self.domain_knowledge_yes = QRadioButton('Yes')
        self.domain_knowledge_yes.toggled.connect(self._on_domain_knowledge_yes)
        self.domain_knowledge_no = QRadioButton('No')
        self.domain_knowledge_no.toggled.connect(self._on_domain_knowledge_no)

        domain_knowledge_header_layout.addWidget(QLabel('Domain knowledge:'))
        domain_knowledge_header_layout.addWidget(self.domain_knowledge_yes)
        domain_knowledge_header_layout.addWidget(self.domain_knowledge_no)
        domain_knowledge_header_layout.addStretch()

        ### DOMAIN KNOWLEDGE QUESTION ###
        domain_knowledge_question = QLabel("Are high or low values of any of the modalities associated with the object you're looking for? E.g., high thermal values are associated with warm objects.")
        domain_knowledge_question.setWordWrap(True)

        ### DOMAIN KNOWLEDGE HEURISTIC ###
        self.domain_knowledge_heuristic = QWidget()
        domain_knowledge_heuristic_layout = QHBoxLayout(self.domain_knowledge_heuristic)
        domain_knowledge_heuristic_layout.setContentsMargins(0, 0, 0, 0)

        self.domain_knowledge_modality_dropdown = QComboBox()
        self.domain_knowledge_modality_dropdown.setStyleSheet(self.dropdown_style)
        self.domain_knowledge_modality_dropdown.currentTextChanged.connect(self._on_domain_knowledge_modality_changed)
        self.domain_knowledge_direction_dropdown = QComboBox()
        self.domain_knowledge_direction_dropdown.setStyleSheet(self.dropdown_style)
        self.domain_knowledge_direction_dropdown.addItems(['', 'high', 'low'])
        self.domain_knowledge_direction_dropdown.currentTextChanged.connect(self._on_domain_knowledge_direction_changed)

        domain_knowledge_heuristic_layout.addWidget(QLabel('Prioritize'))
        domain_knowledge_heuristic_layout.addWidget(self.domain_knowledge_modality_dropdown)
        domain_knowledge_heuristic_layout.addWidget(QLabel('values that are'))
        domain_knowledge_heuristic_layout.addWidget(self.domain_knowledge_direction_dropdown)
        domain_knowledge_heuristic_layout.addStretch()
        self.domain_knowledge_heuristic.setVisible(False)

        domain_knowledge_layout.addWidget(domain_knowledge_question)
        domain_knowledge_layout.addLayout(domain_knowledge_header_layout)
        domain_knowledge_layout.addWidget(self.domain_knowledge_heuristic)

        ## PATCH SIZE ##
        self.patch_size_container = QWidget()
        patch_size_layout = QVBoxLayout(self.patch_size_container)
        patch_size_layout.setContentsMargins(0, 0, 0, 0)

        patch_size_instruction_label = QLabel('Try to select a patch size such that no more than one object of interest appears in each patch.')
        patch_size_instruction_label.setWordWrap(True)

        patch_size_input_button_layout = QHBoxLayout()

        self.patch_size_input = FocusLineEdit('')
        self.patch_size_input.setFixedWidth(40)
        self.patch_size_input.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.patchify_button = QPushButton('Patchify')
        self.patchify_button.setStyleSheet(self.button_style)
        self.patchify_button.clicked.connect(self._patchify)

        self.patch_size_error_message = QLabel('')
        self.patch_size_error_message.setStyleSheet('color: red;')
        self.patch_size_error_message.setVisible(False)

        patch_size_layout.addWidget(patch_size_instruction_label)
        patch_size_input_button_layout.addWidget(QLabel('Patch size:'))
        patch_size_input_button_layout.addWidget(self.patch_size_input)
        patch_size_input_button_layout.addWidget(QLabel('m'))
        patch_size_input_button_layout.addWidget(self.patchify_button)
        patch_size_input_button_layout.addWidget(self.patch_size_error_message)
        patch_size_input_button_layout.addStretch()
        patch_size_layout.addLayout(patch_size_input_button_layout)
        patch_size_layout.addStretch()
        self.patch_size_container.setVisible(False)

        ## ACTIVE LEARNING STRATEGY ##
        self.active_learning_strategy_container = QWidget()
        active_learning_strategy_layout = QHBoxLayout(self.active_learning_strategy_container)
        active_learning_strategy_layout.setContentsMargins(0, 0, 0, 0)

        self.active_learning_strategy_dropdown = QComboBox()
        self.active_learning_strategy_dropdown.setStyleSheet(self.dropdown_style)
        self.active_learning_strategy_dropdown.addItems(['Select...', 'Random', 'Heuristic', 'Uncertainty', 'Certainty', 'MultimodAL'])
        self.active_learning_strategy_dropdown.setCurrentIndex(0)
        self.active_learning_strategy_dropdown.currentTextChanged.connect(self._on_active_learning_strategy_changed)

        active_learning_strategy_layout.addWidget(QLabel('Active learning strategy:'))
        active_learning_strategy_layout.addWidget(self.active_learning_strategy_dropdown)
        active_learning_strategy_layout.addStretch()
        self.active_learning_strategy_container.setVisible(False)

        ## MODE ##
        self.mode_container = QWidget()
        mode_layout = QVBoxLayout(self.mode_container)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_header_layout = QHBoxLayout()
        mode_header_layout.setContentsMargins(0, 0, 0, 0)

        self.mode_dropdown = QComboBox()
        self.mode_dropdown.setStyleSheet(self.dropdown_style)
        self.mode_dropdown.addItems(['Select...', 'Local', 'Docker', 'Remote'])
        self.mode_dropdown.setCurrentIndex(0)
        self.mode_dropdown.currentTextChanged.connect(self._on_mode_changed)

        mode_header_layout.addWidget(QLabel('Mode:'))
        mode_header_layout.addWidget(self.mode_dropdown)
        mode_header_layout.addStretch()

        self.remote_container = QWidget()
        remote_container_layout = QVBoxLayout(self.remote_container)
        remote_container_layout.setContentsMargins(0, 0, 0, 0)

        username_layout = QHBoxLayout()
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText('e.g. johndoe')
        self.username_input.textChanged.connect(self._on_username_changed)
        username_layout.addWidget(QLabel('Username:'))
        username_layout.addWidget(self.username_input)

        self.remote_host_container = QWidget()
        remote_host_layout = QHBoxLayout(self.remote_host_container)
        remote_host_layout.setContentsMargins(0, 0, 0, 0)
        self.remote_host_input = QLineEdit()
        self.remote_host_input.setPlaceholderText('e.g. login.rc.fas.harvard.edu')
        self.remote_host_input.textChanged.connect(self._on_remote_host_changed)
        remote_host_layout.addWidget(QLabel('Remote host:'))
        remote_host_layout.addWidget(self.remote_host_input)
        self.remote_host_container.setVisible(False)

        self.ssh_prompt_container = QWidget()
        ssh_prompt_layout = QHBoxLayout(self.ssh_prompt_container)
        ssh_prompt_layout.setContentsMargins(0, 0, 0, 0)
        self.ssh_prompt_label = QLabel('')
        self.ssh_prompt_label.setWordWrap(True)
        self.ssh_response_input = QLineEdit()
        self.browse_base_dir_button = QPushButton('Browse...') # shown with the base directory's prompt
        self.browse_base_dir_button.setToolTip('Choose the base directory in the remote file browser')
        self.browse_base_dir_button.setStyleSheet(self.button_style)
        self.browse_base_dir_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_base_dir_button.clicked.connect(self._browse_for_base_dir)
        self.browse_base_dir_button.setVisible(False)
        ssh_prompt_layout.addWidget(self.ssh_prompt_label)
        ssh_prompt_layout.addWidget(self.ssh_response_input)
        ssh_prompt_layout.addWidget(self.browse_base_dir_button)
        self.ssh_prompt_container.setVisible(False)

        self.login_button = QPushButton('Login')
        self.login_button.setStyleSheet(self.button_style)
        self.login_button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.login_button.setFixedHeight(28)
        self.login_button.clicked.connect(self._on_login_clicked)
        self.login_button.setVisible(False)

        self.hpc_status_label = QLabel('')
        self.hpc_status_label.setWordWrap(True)
        self.hpc_status_label.setVisible(False)

        self.setup_status_label = QLabel('')
        self.setup_status_label.setWordWrap(True)
        self.setup_status_label.setOpenExternalLinks(True)
        self.setup_status_label.setVisible(False)

        self.setup_progress_bar = QProgressBar()
        self.setup_progress_bar.setRange(0, 100)
        self.setup_progress_bar.setValue(0)
        self.setup_progress_bar.setMinimumWidth(320)
        self.setup_progress_bar.setVisible(False)

        remote_container_layout.addWidget(QLabel('Enter your SSH login credentials.'))
        remote_container_layout.addLayout(username_layout)
        remote_container_layout.addWidget(self.remote_host_container)
        remote_container_layout.addWidget(self.ssh_prompt_container)
        remote_container_layout.addWidget(self.login_button)
        remote_container_layout.addWidget(self.hpc_status_label)
        remote_container_layout.addStretch()

        mode_layout.addLayout(mode_header_layout)
        mode_layout.addWidget(self.remote_container)
        self.mode_layout = mode_layout # the HPC connection form moves between here and sites_hpc_layout

        self.mode_container.setVisible(False)
        self.remote_container.setVisible(False)

        self.setup_layout.addWidget(self.sites_dropdown_container)
        self.setup_layout.addWidget(self.domain_knowledge_container)
        self.setup_layout.addWidget(self.patch_size_container)
        self.setup_layout.addWidget(self.active_learning_strategy_container)
        self.setup_layout.addWidget(self.mode_container)
        self.setup_layout.addWidget(self.setup_progress_bar)
        self.setup_layout.addWidget(self.setup_status_label)

        self.setup_box.setVisible(False)

        # LABELING SECTION #
        self.labeling_section = QGroupBox('🏷️ Labeling')
        self.labeling_section.setStyleSheet(self.box_style)
        self.labeling_section.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        labeling_layout = QVBoxLayout(self.labeling_section)

        ## START LABELING BUTTON ##
        self.start_labeling_button = QPushButton('Start labeling')
        self.start_labeling_button.setStyleSheet(self.button_style)
        self.start_labeling_button.clicked.connect(self._start_labeling)

        ## LABELING INSTRUCTIONS LABEL ##
        self.labeling_instructions_label = QLabel('<p style="margin: 0;">Label patches by entering values in the "Label" column below</p><div style="text-align: center;"><span style="color: green;"><b>1 &harr; detection</b></span>, <span style="color: red;"><b>0 &harr; empty</b></span>, <span style="color: gray;"><b>-1 &harr; unlabeled</b></span></div>')
        self.labeling_instructions_label.setVisible(False)

        ## PROGRESS LABEL ##
        self.progress_label = QLabel('')
        self.progress_label.setVisible(False)

        ## ADVANCE LABEL ##
        self.advance_label = QLabel('')
        self.advance_label.setWordWrap(True)
        self.advance_label.setVisible(False)

        ## PROGRESS BAR ##
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setMinimumWidth(320)
        self.progress_bar.setVisible(False)

        ## PATCH FOCUS TOOL ##
        self.focus_patch_button = QToolButton()
        self.focus_patch_button.setIcon(QIcon(os.path.join(os.path.dirname(__file__), 'focus_patch_icon.svg')))
        self.focus_patch_button.setIconSize(QSize(24, 24))
        self.focus_patch_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.focus_patch_button.setCheckable(True)
        self.focus_patch_button.setToolTip('Click patch on map to focus on it')
        self.focus_patch_button.setAttribute(Qt.WidgetAttribute.WA_MacSmallSize, False)
        self.focus_patch_button.setAttribute(Qt.WidgetAttribute.WA_MacNormalSize, True)
        self.focus_patch_button.setFont(self.start_labeling_button.font())
        self.focus_patch_button.setStyleSheet(
            'QToolButton { border: none; border-radius: 4px; padding: 1px 1px; background-color: #ffccf9; font-size: 13px; }'
            'QToolButton:hover { background-color: #faa2f4; }'
            'QToolButton:checked { background-color: #e879f9; border: 1px solid #c026d3; }'
        )
        self.focus_patch_button.toggled.connect(self._on_focus_patch_tool_toggled)

        ## PATCH ID & LABELS TABLE ##
        self.patch_table = QTableWidget()
        self.patch_table.setColumnCount(2)
        self.patch_table.setHorizontalHeaderLabels(['Patch ID', 'Label'])
        self.patch_table.verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
        self.patch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents) # resizes the columns to fit their content
        self.patch_table.horizontalHeader().setStretchLastSection(False) # prevents the second column (label) from stretching to fill the remaining space
        self.patch_table.itemChanged.connect(self._on_patch_label_changed)
        self.patch_table.itemClicked.connect(self._on_patch_cell_clicked)
        self.advance_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Return), self.panel)
        self.advance_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)  # works even when map has focus
        self.advance_shortcut.activated.connect(self._on_enter)
        self.advance_shortcut.setEnabled(False)  # enable only while labeling

        ## PATCH TABLE + FOCUS BUTTON ROW ##
        self.patch_table_container = QWidget()
        patch_table_row = QHBoxLayout(self.patch_table_container)
        patch_table_row.setContentsMargins(0, 0, 0, 0)
        patch_table_row.addWidget(self.patch_table)
        patch_table_row.addWidget(self.focus_patch_button, alignment=Qt.AlignmentFlag.AlignTop)
        patch_table_row.addStretch()
        self.patch_table_container.setVisible(False)

        ## SEGMENTATION CONTROLS ##
        self.segmentation_container = QWidget()
        segmentation_layout = QHBoxLayout(self.segmentation_container)
        segmentation_layout.setContentsMargins(0, 0, 0, 0)
        self.segmentation_label = QLabel('')
        self.segmentation_modality_dropdown = QComboBox()
        self.segmentation_modality_dropdown.setStyleSheet(self.dropdown_style)
        self.segmentation_modality_dropdown.addItem('Select...')
        self.segmentation_modality_dropdown.currentTextChanged.connect(self._on_segmentation_modality_changed)
        self.segment_button = QPushButton('Segment')
        self.segment_button.setStyleSheet(self.button_style)
        self.segment_button.setEnabled(False)
        self.segment_button.clicked.connect(self._on_segment_clicked)

        segmentation_layout.addWidget(self.segmentation_label)
        segmentation_layout.addWidget(self.segmentation_modality_dropdown)
        segmentation_layout.addWidget(self.segment_button)
        segmentation_layout.addStretch()
        self.segmentation_container.setVisible(False)

        ## CLASSIFICATION BUTTON ##
        self.classify_button = QPushButton('Classify all patches')
        self.classify_button.setStyleSheet(self.button_style)
        self.classify_button.clicked.connect(self._classify_all_patches)
        self.classify_button.setVisible(False)

        labeling_layout.addWidget(self.start_labeling_button)
        labeling_layout.addWidget(self.labeling_instructions_label)
        labeling_layout.addWidget(self.progress_label)
        labeling_layout.addWidget(self.progress_bar)
        labeling_layout.addWidget(self.advance_label)
        labeling_layout.addWidget(self.patch_table_container)
        labeling_layout.addWidget(self.segmentation_container)
        labeling_layout.addWidget(self.classify_button)

        self.labeling_section.setVisible(False)

        # HEADER: project name, and Reset (top right)
        self.reset_button = QPushButton('Reset')
        self.reset_button.setStyleSheet(self.button_style)
        self.reset_button.setToolTip('Reloads GeoLABEL, like the Plugin Reloader: cancels its remote jobs (including the tile server), stops its servers and resets the panel. Your project and its layers stay.')
        self.reset_button.clicked.connect(self._on_reset_clicked)
        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        self.project_label.setWordWrap(True)
        header_layout.addWidget(self.project_label, 1)
        header_layout.addWidget(self.reset_button, 0, Qt.AlignmentFlag.AlignTop)

        # ADD ALL SECTIONS TO PANEL LAYOUT
        layout.addWidget(header)
        layout.addWidget(self.folder_container)
        layout.addWidget(self.sites_section)
        layout.addWidget(self.modality_container)
        layout.addWidget(self.sites_box)
        layout.addWidget(self.hpc_section)
        layout.addWidget(self.setup_box)
        layout.addWidget(self.labeling_section)

        layout.addStretch(1) # adds a stretchable space at the bottom of the layout to push the content to the top

        for button in container.findChildren(QPushButton):
            button.setCursor(Qt.CursorShape.PointingHandCursor)

        # EVENTS
        if self.is_open_project:
            self._on_project_loaded() # if a project is already open when the plugin is loaded, calls the method to update the project label and related UI elements accordingly

        self.project.projectSaved.connect(self._on_project_saved) # connects the project's saved signal to the method that updates the project label
        self.project.readProject.connect(self._on_project_loaded) # connects the project's read signal to the method that updates the project label
        self.project.cleared.connect(self._on_project_cleared) # connects the project's cleared signal to the method that updates the project label
        self._update_patches_table_max_height()

    def _update_patches_table_max_height(self):
        if not hasattr(self, 'panel') or self.panel is None or not hasattr(self, 'patch_table') or self.patch_table is None:
            return

        self.patch_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.patch_table.setFixedHeight(round(0.5 * self.panel.height()))

    def _sync_action_state(self, visible):
        if self.icon:
            self.icon.setChecked(visible)

    def _update_advance_label(self):
        focused_patch_id = QgsExpressionContextUtils.projectScope(self.project).variable('focused_patch_id')

        if focused_patch_id is None or not self.patch_table.isVisible():
            self.advance_label.setVisible(False)
            return

        patch_id = int(focused_patch_id)
        label = self.patch_labels[patch_id]

        if label == -1:
            self.advance_label.setVisible(False)
        elif label in [0, 1]:
            self.advance_label.setText('Press Enter to advance')
            self.advance_label.setVisible(True)
        else:
            self.advance_label.setVisible(False)

    def _on_enter(self):
        if self.patch_table.isVisible():
            segmentation_container_visible = self.segmentation_container.isVisible()

            if self.patch_table.state() == QAbstractItemView.State.EditingState:
                editor = QApplication.focusWidget()

                if isinstance(editor, QLineEdit):
                    self.patch_table.commitData(editor)
                    self.patch_table.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)

            QTimer.singleShot(0, lambda: self._enter_step(segmentation_container_visible))

    def _enter_step(self, segmentation_container_visible):
        patch_id = int(QgsExpressionContextUtils.projectScope(self.project).variable('focused_patch_id'))

        if self.patch_labels[patch_id] == 1 and not segmentation_container_visible:
            if not self.segmentation_container.isVisible():
                self._show_segmentation_container(patch_id)
        else:
            self._advance_to_next_patch()

    def _on_project_saved(self): 
        if not self.is_unloaded:           
            if hasattr(self, 'metadata') and self.metadata:
                self._save_metadata()

            was_open = self.is_open_project
            is_now_open = bool(self.project.fileName())

            if not was_open and is_now_open:
                self._on_project_loaded()   # first save only

    def _on_project_loaded(self):
        if self.is_unloaded:
            return

        self.is_open_project = True
        self.scope = QgsExpressionContextUtils.projectScope(self.project)
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved

        if not sip.isdeleted(self.project_label):
            self.project_label.setText(f'💻 Project: {self.project.baseName()}')

        self.folder_button.setText(self.project_folder if self.project_folder else 'Select project folder') # updates the folder button text with the saved folder path or prompts to select a folder if no path is saved
        self.folder_button.adjustSize()
        self.folder_container.setVisible(True) # shows the folder button when a project is loaded

        # LOAD PROJECT VARIABLES
        metadata = self.scope.variable('metadata')
        modalities = self.scope.variable('modalities')
        patch_size = self.scope.variable('patch_size')
        domain_knowledge_enabled = self.scope.variable('domain_knowledge_enabled')
        mode = self.scope.variable('mode')
        patch_ids = self.scope.variable('patch_ids')
        num_patches = self.scope.variable('num_patches')
        num_batches = self.scope.variable('num_batches')
        current_batch = self.scope.variable('current_batch')
        current_batch_patch_ids = self.scope.variable('current_batch_patch_ids')
        current_idx_in_batch = self.scope.variable('current_idx_in_batch')
        patch_labels = self.scope.variable('patch_labels')
        active_learning_strategy = self.scope.variable('active_learning_strategy')
        statistics = self.scope.variable('statistics')
        modality_performance = self.scope.variable('modality_performance')
        username = self.scope.variable('username')
        remote_host = self.scope.variable('remote_host')
        remote_base_dir = self.scope.variable('remote_base_dir')

        self.metadata = json.loads(metadata) if metadata else {}
        QgsMessageLog.logMessage(f'Metadata loaded: {self.metadata}', 'GeoLABEL', Qgis.Info)

        if modalities:
            self.modalities = json.loads(modalities)

            for modality in self.modalities:
                self._create_modality_tag(modality)

            self._update_domain_knowledge_modality_dropdown()
        else:
            self.modalities = []

        if patch_size:
            self.patch_size = patch_size
            self.patch_size_input.setText(patch_size)

        if domain_knowledge_enabled is not None:
            if domain_knowledge_enabled == 'true' or domain_knowledge_enabled == True:
                self.domain_knowledge_yes.setChecked(True)
                domain_knowledge_modality = self.scope.variable('domain_knowledge_modality')
                domain_knowledge_direction = self.scope.variable('domain_knowledge_direction')

                if domain_knowledge_modality:
                    self.domain_knowledge_modality_dropdown.setCurrentText(domain_knowledge_modality)

                if domain_knowledge_direction:
                    self.domain_knowledge_direction_dropdown.setCurrentText(domain_knowledge_direction)

                if domain_knowledge_modality and domain_knowledge_direction:
                    self.patch_size_container.setVisible(True)
            else:
                self.domain_knowledge_no.setChecked(True)

        self._update_active_learning_strategy_options()

        if active_learning_strategy:
            self.active_learning_strategy = active_learning_strategy
            self.active_learning_strategy_dropdown.setCurrentText(active_learning_strategy)
            self.active_learning_strategy_container.setVisible(True)

        if mode:
            self.mode = mode
            self.mode_dropdown.setCurrentIndex(self.mode_dropdown.findText(mode))

        if statistics:
            self.statistics = json.loads(statistics)
        else:
            self.statistics = {}

        if modality_performance:
            self.modality_performance = json.loads(modality_performance)

        if username:
            self.username = username
            self.username_input.setText(username)

        if remote_host:
            self.remote_host = remote_host
            self.remote_host_input.setText(remote_host)

        self.remote_base_dir = remote_base_dir if remote_base_dir else None
        self.num_patches = int(num_patches) if num_patches else 0
        self.num_batches = int(num_batches) if num_batches else 0
        self.current_batch = int(current_batch) if current_batch else 0
        self.current_batch_patch_ids = json.loads(current_batch_patch_ids) if current_batch_patch_ids else []
        self.current_idx_in_batch = int(current_idx_in_batch) if current_idx_in_batch else 0
        self.patch_ids = json.loads(patch_ids) if patch_ids else []
        self.patch_labels = {int(k): v for k, v in json.loads(patch_labels).items()} if patch_labels else {}

        if self.project_folder:
            # LOAD SITES AND TIFFS
            for group in self.root.findGroups():
                site = group.name()

                for layer_node in group.findLayers():
                    layer = layer_node.layer()

                    if _is_site_tiff(layer):
                        key = _tiff_key(layer)

                        if site not in self.metadata:
                            self.metadata[site] = {}

                        if 'tiffs' not in self.metadata[site]:
                            self.metadata[site]['tiffs'] = {}

                        if key not in self.metadata[site]['tiffs']:
                            self.metadata[site]['tiffs'][key] = {}

                        self.metadata[site]['tiffs'][key]['layer'] = layer

                        if 'modality' not in self.metadata[site]['tiffs'][key]:
                            self.metadata[site]['tiffs'][key]['modality'] = None

                            for modality in self.modalities:
                                if modality.lower() in key.lower():
                                    self.metadata[site]['tiffs'][key]['modality'] = modality
                                    break

                        if 'selected_bands' not in self.metadata[site]['tiffs'][key]:
                            self.metadata[site]['tiffs'][key]['selected_bands'] = []

                        if 'resolution' not in self.metadata[site]['tiffs'][key]:
                            self.metadata[site]['tiffs'][key]['resolution'] = round(layer.rasterUnitsPerPixelX(), 2)

                        if layer.isValid(): # stored so the site table can be built while a remote TIFF can't be read (not logged in)
                            self.metadata[site]['tiffs'][key]['band_count'] = layer.bandCount()

                        if 'nan_value' not in self.metadata[site]['tiffs'][key]:
                            self.metadata[site]['tiffs'][key]['nan_value'] = int(layer.dataProvider().sourceNoDataValue(1)) if layer.dataProvider().sourceHasNoDataValue(1) else None

            self.num_sites = len(self.metadata)
            self._update_sites_text()
            self.sites_section.setVisible(True)
            has_empty_group = any(not any(_is_site_tiff(layer_node.layer()) for layer_node in group.findLayers()) for group in self.root.findGroups())
            self.sites_tip_label.setVisible(has_empty_group)

            if self.metadata:
                self.modality_container.setVisible(True)
                self.sites_box.setVisible(True)

                # Remote TIFFs can't be read until RemoteRaster is logged in (through GeoLABEL), so their rows wait for _on_remote_layers_ready
                hpc_tiffs_pending = self._has_hpc_tiffs() and not self._hpc_connected()

                for site in self.metadata:
                    if 'table' not in self.metadata[site]:
                        self._create_site_table(site)

                    for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                        self._create_tiff_row(site, tiff_source) # remote TIFFs from the stored metadata while not logged in

                self._check_all_tiffs_have_modality()
                self._update_roi_dropdown()
                self._check_patches_exist()
                self._zoom_to_first_tiff()
                self._update_mode_options()

                if hpc_tiffs_pending:
                    num_hpc_tiffs = sum(self._is_remote_tiff(tiff_source) for site in self.metadata for tiff_source in self.metadata[site]['tiffs'])
                    self.setup_box.setVisible(False)

                    if self._remoteraster() is None:
                        self.hpc_load_label.setText(f'This project has {num_hpc_tiffs} TIFF(s) on the HPC. Install and enable the RemoteRaster plugin to show them.')
                        self.hpc_load_label.setVisible(True)
                    else:
                        self.hpc_load_label.setText(f'This project has {num_hpc_tiffs} TIFF(s) on the HPC. Log in to load them.')
                        self.hpc_load_label.setVisible(True)
                        self.zoom_when_remote_ready = True
                        self._show_hpc_connection('connect')
                        # Started now, not at the login, so RemoteRaster uses it from the start and doesn't offer a login of its own for these TIFFs
                        self._start_server('ssh')

            self.project.layersAdded.connect(self._on_layer_added) # connects the project's layersAdded signal to update when new layers are added
            self.project.layersWillBeRemoved['QList<QgsMapLayer*>'].connect(self._on_layer_removed) # connects the project's layersRemoved signal to update when layers are removed
            self.tree_model = self.interface.layerTreeView().layerTreeModel()
            self.tree_model.rowsInserted.connect(self._on_rows_inserted)
            self.tree_model.rowsRemoved.connect(self._on_rows_removed)
            self.signals_connected = True

    def _select_folder(self):
        self.project_folder = QFileDialog.getExistingDirectory(self.panel, 'Select project folder', self.project.fileName()) # opens a dialog to select a folder, starting in the directory of the currently open project

        if self.project_folder:
            self.project.writeEntry('GeoLABEL', 'project_folder', self.project_folder) # saves the folder path to the project settings
            self._on_project_loaded() # reloads the project to update the UI with the new folder path and related elements

    def _update_sites_text(self):
        groups = [g.name() for g in self.root.findGroups()]
        n = len(groups)
        self.add_hpc_tiffs_button.setVisible(n > 0) # Remote TIFFs are added to an existing site

        if n == 0:
            self.sites_label.setText('🗺️ 0 sites')
        elif n == 1:
            self.sites_label.setText(f'🗺️ 1 site: {groups[0]}')
        else:
            self.sites_label.setText(f'🗺️ {n} sites: {", ".join(groups)}')

    def _save_metadata(self):
        metadata = {}

        for site, site_data in self.metadata.items():
            metadata[site] = {'tiffs': {}}

            for tiff_source, tiff_data in site_data['tiffs'].items():
                metadata[site]['tiffs'][tiff_source] = {key: value for key, value in tiff_data.items() if key != 'layer'}

        QgsExpressionContextUtils.setProjectVariable(self.project, 'metadata', json.dumps(metadata))
        QgsMessageLog.logMessage(f'Metadata saved: {metadata}', 'GeoLABEL', Qgis.Info)

    def _show_site_input(self):
        self.site_input.setVisible(True)
        self.add_site_button.setVisible(False)
        self.site_input.setFocus()

    def _update_site_input_width(self):
        text = self.site_input.text() if self.site_input.text() else self.site_input.placeholderText()
        self.site_input.setFixedWidth(self.site_input.fontMetrics().horizontalAdvance(text) + 10)

    def _on_site_added(self):
        name = self.site_input.text().strip()
        self.site_input.clear()
        self.site_input.setVisible(False)
        self.add_site_button.setVisible(True)

        if not name:
            return

        if self.root.findGroup(name):
            from qgis.PyQt.QtWidgets import QMessageBox
            QMessageBox.information(self.panel, 'GeoLABEL', f'A group named "{name}" already exists.')
            return

        self.root.addGroup(name)
        self._update_sites_text()
        self.sites_tip_label.setVisible(True)

    # MODALITY SECTION FUNCTIONS #

    def _show_modality_input(self):
        self.modality_input.setVisible(True)
        self.add_modality_button.setVisible(False)
        QTimer.singleShot(0, self.modality_input.setFocus)

    def _update_modality_input_width(self):
        text = self.modality_input.text() if self.modality_input.text() else self.modality_input.placeholderText()
        self.modality_input.setFixedWidth(self.modality_input.fontMetrics().horizontalAdvance(text) + 10)

    def _on_modality_added(self):
        text = self.modality_input.text().strip()

        if not text:
            self.modality_input.setVisible(False)
            self.add_modality_button.setVisible(True)
            return

        self.modality_input.setVisible(False)
        self.add_modality_button.setVisible(True)

        if text not in self.modalities:
            self.modalities.append(text)
            self.modality_input.clear()
            self._create_modality_tag(text)

            for site in self.metadata: # checking all sites
                for tiff_source, tiff_data in self.metadata[site]['tiffs'].items(): # checking all TIFFS
                    if text.lower() in tiff_source.lower(): # if the modality is in the TIFF name
                        self.metadata[site]['tiffs'][tiff_source]['modality'] = text

                        for row in range(self.metadata[site]['table'].rowCount()):
                            if self.metadata[site]['table'].item(row, 0).text() in tiff_source:
                                self.metadata[site]['table'].blockSignals(True)
                                self.metadata[site]['table'].removeCellWidget(row, 1)
                                item = QTableWidgetItem(text)
                                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                                self.metadata[site]['table'].setItem(row, 1, item)
                                self.metadata[site]['table'].blockSignals(False)

        self._check_all_tiffs_have_modality()
        self._update_domain_knowledge_modality_dropdown()
        self._update_modality_dropdowns()

    def _create_modality_tag(self, modality):
        modality_tag = QWidget()
        modality_tag_layout = QHBoxLayout(modality_tag)
        modality_tag_layout.setContentsMargins(8, 4, 8, 4)
        modality_tag_layout.setSpacing(6)
        modality_tag.setStyleSheet("""
            QWidget { 
                background-color: #e3f2fd; 
                border-radius: 12px; 
                border: 1px solid #90caf9;
            }
            QWidget:hover {
                background-color: #bbdefb;
            }
        """)

        modality_label = QLabel(modality)
        modality_label.setStyleSheet("border: none; background: transparent; font-weight: 500;")
        modality_label.setCursor(Qt.CursorShape.PointingHandCursor)
        modality_label.mousePressEvent = lambda e, modality=modality: self._edit_modality(modality)

        remove_modality_button = QPushButton('×')
        remove_modality_button.setFixedSize(18, 18)
        remove_modality_button.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_modality_button.setStyleSheet("""
            QPushButton { 
                border: none; 
                background: transparent; 
                color: #1976d2; 
                font-size: 16px; 
                font-weight: bold;
                margin-bottom: 2px;
            } 
            QPushButton:hover { 
                color: #d32f2f; 
            }
        """)
        remove_modality_button.clicked.connect(lambda _, modality=modality: self._on_modality_removed(modality))

        modality_tag_layout.addWidget(modality_label)
        modality_tag_layout.addWidget(remove_modality_button)
        self.modality_tags_layout.addWidget(modality_tag)

    def _on_modality_removed(self, modality):
        self.modalities.remove(modality)
        self._update_modality_dropdowns()
        self._update_domain_knowledge_modality_dropdown()

        # Clear any TIFF associations that were using the removed modality
        for site in self.metadata:
            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                if tiff_data['modality'] == modality:
                    tiff_data['modality'] = None

                    for row in range(self.metadata[site]['table'].rowCount()):
                        if self.metadata[site]['table'].item(row, 0).text() in tiff_source:
                            self._set_cell_to_modality_dropdown(site, tiff_source, row)

        # Remove the visual tag
        for i in range(self.modality_tags_layout.count()):
            widget = self.modality_tags_layout.itemAt(i).widget()
            modality_tag_label = widget.findChild(QLabel).text()

            if modality_tag_label == modality:
                widget.deleteLater()
                break

        self._check_all_tiffs_have_modality()

    def _edit_modality(self, modality):
        self._show_modality_input()
        self.modality_input.setText(modality)
        self.modality_input.setFocus()
        self._update_modality_dropdowns()
        self._on_modality_removed(modality)

    def _update_domain_knowledge_modality_dropdown(self):
        domain_knowledge_modality = self.domain_knowledge_modality_dropdown.currentText()
        self.domain_knowledge_modality_dropdown.clear()
        self.domain_knowledge_modality_dropdown.addItem('')
        self.domain_knowledge_modality_dropdown.addItems(self.modalities)

        index = self.domain_knowledge_modality_dropdown.findText(domain_knowledge_modality)

        if index >= 0:
            self.domain_knowledge_modality_dropdown.setCurrentIndex(index)
        else:
            self.domain_knowledge_modality_dropdown.setCurrentIndex(0)

    # LAYER ORGANIZATION METHODS #

    def _get_layer_parent(self, layer, done):
        if self.is_unloaded:
            return

        node = self.root.findLayer(layer.id())

        if node:
            done(node.parent().name())
            return

        QTimer.singleShot(100, lambda: self._get_layer_parent(layer, done))

    def _on_layer_added(self, layers):
        if not self._replacing_tiffs:
            for layer in layers:
                if _is_site_tiff(layer):
                    def save_layer_group(parent):
                        self._on_tiff_added_to_group(layer, parent)

                    self._get_layer_parent(layer, lambda parent: save_layer_group(parent))

    def _on_tiff_added_to_group(self, layer, group_name):
        if group_name:
            key = _tiff_key(layer)
            moved_from, moved_data = None, None # set when the TIFF was moved here from another site's group

            for site in list(self.metadata.keys()):
                if site == group_name: # if the site is the one the TIFF was added to
                    continue

                if key not in self.metadata[site]['tiffs']: # if the TIFF was not in the site
                    continue

                moved_from, moved_data = site, self.metadata[site]['tiffs'].pop(key) # removes the TIFF from the site, keeping its settings

                for row in range(self.metadata[site]['table'].rowCount()):
                    item = self.metadata[site]['table'].item(row, 0)

                    if item and item.text() in key:
                        self.metadata[site]['table'].removeRow(row)
                        self._resize_site_table(site)
                        break

                if not self.metadata[site]['tiffs']: # if the site has no TIFFs left
                    self.site_tables_layout.removeWidget(self.metadata[site]['site_container'])
                    self.metadata[site]['site_container'].deleteLater()
                    del self.metadata[site]
                    self._update_roi_dropdown()

            site = group_name

            if site not in self.metadata:
                self.metadata[site] = {}
                self.metadata[site]['tiffs'] = {}
                self._update_roi_dropdown()

            if key not in self.metadata[site]['tiffs']:
                if moved_data is not None: # moved from another site: keeps its modality, checked bands and no data value
                    moved_data['layer'] = layer
                    self.metadata[site]['tiffs'][key] = moved_data
                else:
                    self.metadata[site]['tiffs'][key] = {}
                    self.metadata[site]['tiffs'][key]['layer'] = layer
                    self.metadata[site]['tiffs'][key]['modality'] = None

                    for modality in self.modalities:
                        if modality.lower() in key.lower():
                            self.metadata[site]['tiffs'][key]['modality'] = modality
                            break

                    self.metadata[site]['tiffs'][key]['selected_bands'] = self._shown_bands(key) # [] (all) unless chosen in RemoteRaster when it was added
                    self.metadata[site]['tiffs'][key]['resolution'] = round(layer.rasterUnitsPerPixelX(), 2)
                    self.metadata[site]['tiffs'][key]['band_count'] = layer.bandCount() # lets the site table be built while a remote TIFF can't be read
                    self.metadata[site]['tiffs'][key]['nan_value'] = int(layer.dataProvider().sourceNoDataValue(1)) if layer.dataProvider().sourceHasNoDataValue(1) else None

                self._create_tiff_row(site, key)

                if moved_from is not None: # after the Layers panel finishes the move
                    QTimer.singleShot(0, lambda layer=layer, old_site=moved_from, new_site=site: self._after_tiff_moved(layer, old_site, new_site))
                self._update_sites_text()
                self.modality_container.setVisible(True)
                self.sites_box.setVisible(True)
                self.sites_tip_label.setVisible(False)
                self._check_all_tiffs_have_modality()
                self._update_mode_options()

    def _on_layer_removed(self, layers, deleted=True):
        """Layers removed from the project, or (deleted=False) site TIFFs moved out of the site groups."""

        if not self._replacing_tiffs:
            for layer in layers:
                for site in self.metadata:
                    if _is_site_tiff(layer) and _tiff_key(layer) in self.metadata[site]['tiffs']:
                        key = _tiff_key(layer)
                        del self.metadata[site]['tiffs'][key]
                        tile_layer = self._tile_layer_for(key)

                        if deleted and tile_layer is not None and tile_layer not in layers: # a remote TIFF's tile layer goes with it, after this removal finishes
                            tile_layer_id = tile_layer.id()
                            QTimer.singleShot(0, lambda tile_layer_id=tile_layer_id: self.project.mapLayer(tile_layer_id) and self.project.removeMapLayer(tile_layer_id))

                        for row in range(self.metadata[site]['table'].rowCount()):
                            if self.metadata[site]['table'].item(row, 0).text() in key:
                                self.metadata[site]['table'].removeRow(row)
                                self._resize_site_table(site)
                                break

                        if not self.metadata[site]['tiffs']:
                            self.site_tables_layout.removeWidget(self.metadata[site]['site_container'])
                            self.metadata[site]['site_container'].deleteLater()
                            del self.metadata[site]
                            self._update_roi_dropdown()

                        break
                    elif layer.name() == f'{site}_patches':
                        if hasattr(self, 'site_patch_layers'):
                            self.site_patch_layers[site] = None

                        if hasattr(self, 'site_patch_ids'):
                            self.site_patch_ids[site] = []

                        if getattr(self, '_replacing_patches', False):
                            break

                        canvas = self.interface.mapCanvas()
                        canvas.freeze(True)
                        canvas.stopRendering()

                        if self.interface.activeLayer() == layer:
                            self.interface.setActiveLayer(None)

                        layer.setLabelsEnabled(False)
                        layer.setRenderer(None)

                        def _after_remove():
                            if self.is_unloaded:
                                return

                            if getattr(self, '_replacing_patches', False):
                                canvas.freeze(False)
                                return

                            if hasattr(self, 'site_patch_layers') and any(layer is not None for layer in self.site_patch_layers.values()):
                                canvas.freeze(False)
                                return

                            self.patchify_button.setVisible(True)
                            self.active_learning_strategy_dropdown.blockSignals(True)
                            self.active_learning_strategy_dropdown.setCurrentIndex(0)
                            self.active_learning_strategy_dropdown.blockSignals(False)
                            self.active_learning_strategy = None
                            self.active_learning_strategy_container.setVisible(False)
                            self.advance_shortcut.setEnabled(False)
                            QgsExpressionContextUtils.removeProjectVariable(self.project, 'active_learning_strategy')
                            self.mode_dropdown.blockSignals(True)
                            self.mode_dropdown.setCurrentIndex(0)
                            self.mode_dropdown.blockSignals(False)
                            self.mode = None
                            self.mode_container.setVisible(False)
                            QgsExpressionContextUtils.removeProjectVariable(self.project, 'mode')
                            self.labeling_section.setVisible(False)
                            self.patch_table.setRowCount(0)
                            self.patch_table_container.setVisible(False)
                            self.patch_labels = {}
                            self.patch_ids = []
                            self.patch_id_to_fid = {}
                            self.num_patches = 0
                            self.num_batches = 0
                            self.current_batch = 0
                            self.current_batch_patch_ids = []
                            self.current_idx_in_batch = 0
                            self.site_patch_ids = {site: [] for site in self.metadata} if hasattr(self, 'metadata') else {}
                            self.site_patch_layers = {site: None for site in self.metadata} if hasattr(self, 'metadata') else {}
                            self.site_segmentation_layers = {site: None for site in self.metadata} if hasattr(self, 'metadata') else {}

                            for var in ['patch_labels', 'patch_ids', 'num_patches', 'num_batches',
                                'current_batch', 'current_batch_patch_ids', 'current_idx_in_batch',
                                'patch_size', 'focused_patch_id', 'modality_performance',
                            ]:
                                QgsExpressionContextUtils.removeProjectVariable(self.project, var)
                            # UI back to pre-labeling
                            self.start_labeling_button.setVisible(True)
                            self.labeling_instructions_label.setVisible(False)
                            self.progress_label.setVisible(False)
                            self.progress_bar.setVisible(False)
                            canvas.freeze(False)
                            canvas.refresh()

                        QTimer.singleShot(0, _after_remove)
                        break

            if not self.metadata:
                self._update_sites_text()
                self.modality_container.setVisible(False)
                self.sites_box.setVisible(False)
                self.setup_box.setVisible(False)

            self._update_mode_options()

    def _on_rows_inserted(self, parent, first, last):
        if not self._replacing_tiffs:
            parent_node = self.tree_model.index2node(parent) if parent.isValid() else self.root
            group_name = parent_node.name()
            action = 'added' if group_name else 'removed'

            for row in range(first, last + 1):
                node = self.tree_model.index2node(self.tree_model.index(row, 0, parent))

                if hasattr(node, 'layer'):
                    layer = node.layer()

                    if _is_site_tiff(layer):
                        if action == 'added':
                            self._on_tiff_added_to_group(layer, group_name)
                        else: # moved out of the sites, but still in the project
                            self._on_layer_removed([layer], deleted=False)
                    elif layer is not None and layer.customProperty(RR_TILE_PROPERTY) and action == 'added': # a remote TIFF's tile layer dragged to a site: its TIFF follows
                        QTimer.singleShot(0, lambda tile_layer=layer: self._move_tiff_to_tile_layer(tile_layer))
                elif isinstance(node, QgsLayerTreeGroup) and not parent.isValid(): # site created in the Layers panel
                    self._update_sites_text()

    def _on_rows_removed(self, parent, first, last):
        if not self._replacing_tiffs:
            existing = {g.name() for g in self.root.findGroups()}

            for site in list(self.metadata.keys()):
                if site in existing:
                    continue

                if 'site_container' in self.metadata[site]:
                    self.site_tables_layout.removeWidget(self.metadata[site]['site_container'])
                    self.metadata[site]['site_container'].deleteLater()

                del self.metadata[site]

            self._update_sites_text()
            self._update_roi_dropdown()

            if not self.metadata:
                self.modality_container.setVisible(False)
                self.sites_box.setVisible(False)
                self.setup_box.setVisible(False)

    # SITE TABLE METHODS #

    def _create_site_table(self, site):
        QgsMessageLog.logMessage(f'Creating site table for site {site}', 'GeoLABEL', Qgis.Info)

        self.metadata[site]['site_container'] = QWidget()
        site_container_layout = QVBoxLayout(self.metadata[site]['site_container'])
        site_container_layout.setContentsMargins(10, 5, 10, 5)
        site_label = QLabel(site)
        site_label.setStyleSheet('font-weight: bold; color: #2c3e50;')
        self.metadata[site]['table'] = QTableWidget()
        self.metadata[site]['table'].setStyleSheet("""
            QTableWidget {
                border: 1px solid #ced4da;
                border-radius: 4px;
                background-color: #ffffff;
                gridline-color: #f1f3f5;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #f1f3f5;
                border: none;
                border-bottom: 2px solid #dee2e6;
                border-right: 1px solid #dee2e6;
                font-weight: bold;
                color: #495057;
            }
        """)
        headers = ['TIFF name', 'Modality', 'Bands', 'Resolution (m)', 'NaN value']
        self.metadata[site]['table'].setColumnCount(len(headers))
        self.metadata[site]['table'].setHorizontalHeaderLabels(headers)
        self.metadata[site]['table'].verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
        self.metadata[site]['table'].setShowGrid(True)
        self.metadata[site]['table'].setAlternatingRowColors(True)
        self.metadata[site]['table'].setStyleSheet(self.metadata[site]['table'].styleSheet() + "QTableWidget { alternate-background-color: #ebebeb; }")
        self.metadata[site]['table'].blockSignals(True)
        self.metadata[site]['table'].cellChanged.connect(lambda row, col, table=self.metadata[site]['table'], site=site: self._on_site_table_cell_changed(row, col, table, site))

        site_container_layout.addWidget(site_label)
        site_container_layout.addWidget(self.metadata[site]['table'])
        self.site_tables_layout.addWidget(self.metadata[site]['site_container'])        

    def _create_tiff_row(self, site, tiff_source):
        if 'table' not in self.metadata[site]:
            self._create_site_table(site)

        for row in range(self.metadata[site]['table'].rowCount()):
            if self.metadata[site]['table'].item(row, 0).text() in tiff_source:
                return

        tiff_data = self.metadata[site]['tiffs'][tiff_source]
        layer = tiff_data.get('layer') # missing if the layer was removed from the project

        if layer is None:
            return

        # A remote TIFF can't be read until you log in; its row is built from the stored metadata then
        num_bands = layer.bandCount() if layer.isValid() else tiff_data.get('band_count', 0)

        if not num_bands: # a remote TIFF saved before band counts were stored: its row waits for login (_on_remote_layers_ready)
            return

        tiff_name = layer.name()
        nan_value = tiff_data['nan_value']
        row_index = self.metadata[site]['table'].rowCount()
        self.metadata[site]['table'].blockSignals(True) # filling cells emits cellChanged, which would run the no data handler; _resize_site_table unblocks

        if nan_value is not None and layer.isValid() and not self._is_remote_tiff(tiff_source): # a remote TIFF's data layer is RemoteRaster's, and reads it from the file
            self._apply_layer_nodata(layer, nan_value)

        self.metadata[site]['table'].insertRow(row_index)
        self.metadata[site]['table'].setItem(row_index, 0, QTableWidgetItem(tiff_name))

        if tiff_data['modality'] and tiff_data['modality'].lower() in tiff_name.lower():
            self.metadata[site]['table'].setItem(row_index, 1, QTableWidgetItem(tiff_data['modality']))
        else:
            self._set_cell_to_modality_dropdown(site, tiff_source, row_index)

        self.metadata[site]['table'].setCellWidget(row_index, 2, self._make_bands_checkboxes(site, tiff_source, row_index, num_bands)) # creates a cell widget with checkboxes for each band in the TIFF layer
        self.metadata[site]['table'].setItem(row_index, 3, QTableWidgetItem(str(tiff_data['resolution'])))
        self.metadata[site]['table'].setItem(row_index, 4, QTableWidgetItem(str(nan_value)))

        for column in range(self.metadata[site]['table'].columnCount()):
            item = self.metadata[site]['table'].item(row_index, column)

            if item is not None:
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)  # makes all cells read-only

        self._resize_site_table(site)

    def _apply_layer_nodata(self, layer, value):
        """Shows pixels equal to `value` as transparent in every band (the only place QGIS learns a remote TIFF's no data value, since the file isn't modified)."""

        provider = layer.dataProvider()

        for band in range(1, provider.bandCount() + 1):
            provider.setUseSourceNoDataValue(band, True)
            provider.setUserNoDataValue(band, [QgsRasterRange(value, value)])

        layer.triggerRepaint()

    def _set_cell_to_modality_dropdown(self, site, tiff_source, row_index):
        modality_item = QComboBox()
        modality_item.setStyleSheet(self.dropdown_style)
        modality_item.addItem('')
        modality_item.addItems(self.modalities)

        if self.metadata[site]['tiffs'][tiff_source]['modality']:
            modality_item.setCurrentText(self.metadata[site]['tiffs'][tiff_source]['modality'])

        modality_item.currentTextChanged.connect(lambda txt, site=site, tiff_source=tiff_source: self._on_user_selected_tiff_modality(site, tiff_source, txt))

        def show_popup(combo=modality_item):
            if not self.modalities:
                combo.hidePopup()
                combo.clearFocus()
                self._show_modality_input()
                return

            QComboBox.showPopup(combo)

        modality_item.showPopup = show_popup
        self.metadata[site]['table'].setCellWidget(row_index, 1, modality_item)

    def _update_modality_dropdowns(self):
        for site in self.metadata:
            for row in range(self.metadata[site]['table'].rowCount()):
                modality_item = self.metadata[site]['table'].cellWidget(row, 1)

                if isinstance(modality_item, QComboBox):
                    current_text = modality_item.currentText()
                    modality_item.clear()
                    modality_item.addItem('')
                    modality_item.addItems(self.modalities)
                    modality_item.setCurrentText(current_text)

        for site in self.metadata:
            self._resize_site_table(site)

        QgsExpressionContextUtils.setProjectVariable(self.project, 'modalities', json.dumps(self.modalities))

    def _resize_site_table(self, site):
        row_count = self.metadata[site]['table'].rowCount()

        if row_count > 0:
            self.metadata[site]['table'].resizeRowsToContents()
            self.metadata[site]['table'].resizeColumnsToContents()
            self.metadata[site]['table'].setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.metadata[site]['table'].setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.metadata[site]['table'].setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

            table_width = self.metadata[site]['table'].verticalHeader().width() + self.metadata[site]['table'].horizontalHeader().length() + 2 * self.metadata[site]['table'].frameWidth()
            table_height = self.metadata[site]['table'].verticalHeader().length() + self.metadata[site]['table'].horizontalHeader().height() + 2 * self.metadata[site]['table'].frameWidth()

            self.metadata[site]['table'].setFixedSize(table_width, table_height)
            self.metadata[site]['table'].blockSignals(False)

    def _make_bands_checkboxes(self, site, tiff_source, row, band_count):
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(6)

        if not self.metadata[site]['tiffs'][tiff_source]['selected_bands']:
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'] = self._default_bands(self.metadata[site]['tiffs'][tiff_source].get('layer'), band_count)

        for band in range(1, band_count + 1):
            cb = QCheckBox(str(band))  # label is band number
            cb.setChecked(band in self.metadata[site]['tiffs'][tiff_source]['selected_bands'])
            cb.stateChanged.connect(lambda state, site=site, tiff_source=tiff_source, band=band: self._on_band_checkbox_changed(site, tiff_source, band, state))
            layout.addWidget(cb)

        layout.addStretch(1)

        return container

    @staticmethod
    def _default_bands(layer, band_count):
        """
        The bands checked for a new TIFF: all but alpha bands, which only mark where there's data (transparent pixels are no data through the mask
        all the same). All of them if the layer can't be read (e.g. a remote TIFF before logging in) or has only alpha bands.
        """

        bands = list(range(1, band_count + 1))

        if layer is None or not layer.isValid():
            return bands

        if hasattr(Qgis, 'RasterColorInterpretation'): # QGIS 3.30 and later
            alpha = Qgis.RasterColorInterpretation.AlphaBand
        else:
            from qgis.core import QgsRaster
            alpha = QgsRaster.AlphaBand

        provider = layer.dataProvider()

        return [band for band in bands if provider.colorInterpretation(band) != alpha] or bands

    def _on_band_checkbox_changed(self, site, tiff_source, band, state):
        if state == Qt.CheckState.Checked:
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'].append(band)
        else:
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'].remove(band)

        self.metadata[site]['tiffs'][tiff_source]['selected_bands'] = sorted(self.metadata[site]['tiffs'][tiff_source]['selected_bands'])
        self._save_metadata()
        self._show_checked_bands(site, tiff_source) # a remote TIFF's display follows the checked bands

    def _on_user_selected_tiff_modality(self, site, tiff_source, text):
        self.metadata[site]['tiffs'][tiff_source]['modality'] = text if text else None
        self._check_all_tiffs_have_modality()

    def _check_all_tiffs_have_modality(self):
        for site, site_data in self.metadata.items():
            for tiff_source, tiff_data in site_data['tiffs'].items():
                if not tiff_data['modality']:
                    self.sites_fix_label.setText(f'{tiff_data["layer"].name()} does not have a modality.')
                    self.sites_fix_label.setVisible(True)
                    self.setup_box.setVisible(False)

                    return False

        self.sites_fix_label.setVisible(False)
        self._check_tiffs_no_data()

        return True

    def _check_tiffs_no_data(self):
        for site in self.metadata:
            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                if self._is_remote_tiff(tiff_source): # RemoteRaster asked for its no data value when it was added, and changes it (from the layer's menu)
                    continue

                if tiff_data['nan_value'] is None:
                    try:
                        rec_val = raster_operations.first_pixel(tiff_source.split('|')[0])
                    except Exception:
                        rec_val = 'unknown'

                    for row in range(self.metadata[site]['table'].rowCount()):
                        if self.metadata[site]['table'].item(row, 0).text() in tiff_source:
                            self.sites_fix_label.setText(f'{tiff_data["layer"].name()} does not have a defined no data value. Enter a no data value to continue. Recommended: {rec_val}.')
                            self.sites_fix_label.setVisible(True)
                            cell = self.metadata[site]['table'].item(row, 4)
                            cell.setFlags(cell.flags() | Qt.ItemFlag.ItemIsEditable)
                            self.metadata[site]['table'].blockSignals(False)
                            QTimer.singleShot(100, lambda: (self.metadata[site]['table'].activateWindow(), self.metadata[site]['table'].setFocus(), self.metadata[site]['table'].setCurrentItem(cell)))
                            return

        self.sites_fix_label.setVisible(False)
        self.setup_box.setVisible(True)

    def _on_site_table_cell_changed(self, row, column, table, site):
        if column != 4: # column 4 is the nan value column
            return

        table.blockSignals(True)
        item = table.item(row, column)
        value = item.text()

        if value == 'None' or value != 'None' and not float(value).is_integer():
            item.setText('None')
            table.blockSignals(False)  # Unblock signals after reverting
            return

        value = int(float(value))
        tiff_name = self.metadata[site]['table'].item(row, 0).text()
        tiff_layer = next((tiff_data['layer'] for tiff_data in self.metadata[site]['tiffs'].values() if tiff_data['layer'].name() == tiff_name))
        tiff_source = _tiff_key(tiff_layer) # a local TIFF: only theirs are edited here (see _check_tiffs_no_data)

        if value == self.metadata[site]['tiffs'][tiff_source]['nan_value']: # unchanged (e.g. the cell was refreshed, not edited): nothing to write
            table.blockSignals(False)
            return

        succeeded = self._run_raster_op('set_nodata', {'path': tiff_source.split('|')[0], 'value': value}, error_label=self.sites_fix_label, remote=False) is not None

        if self.is_unloaded: # reloaded while the job ran
            return

        if not succeeded:
            item.setText('None')
            table.blockSignals(False)
            return

        self.metadata[site]['tiffs'][tiff_source]['nan_value'] = value
        tiff_layer.dataProvider().reloadData()
        tiff_layer.setDataSource(tiff_source, tiff_layer.name(), tiff_layer.providerType())
        self._apply_layer_nodata(tiff_layer, value)
        self.interface.mapCanvas().refresh()
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        table.clearSelection()
        self._check_tiffs_no_data()
        self._save_metadata()

    # ROI METHODS #

    def _update_roi_dropdown(self):
        self.sites_dropdown.clear()
        self.sites_dropdown.addItem(roi_prompt)
        self.sites_dropdown.addItems(self.metadata.keys())

    def _on_site_selected(self, site):
        if not site or site == roi_prompt:
            return

        root = self.root
        group = root.findGroup(site)
        canvas = self.interface.mapCanvas()
        rect = QgsRectangle()
        rect.setMinimal()

        for tree_layer in group.findLayers():
            l = tree_layer.layer()
            extent = canvas.mapSettings().layerExtentToOutputExtent(l, l.extent())
            rect.combineExtentWith(extent)

        canvas.setExtent(rect)
        canvas.refresh()

        site_folder = os.path.join(self.project_folder, site)
        os.makedirs(site_folder, exist_ok=True)
        roi_file_name = f'{site}_ROI'
        roi_exists = False

        for tree_layer in group.findLayers():
            if tree_layer.layer().name() == roi_file_name:
                roi_exists = True
                layer = tree_layer.layer()
                break

        if roi_exists:
            self.interface.setActiveLayer(layer)
            self.interface.layerTreeView().setCurrentLayer(layer)
            layer.startEditing()
            QTimer.singleShot(100, lambda: self.interface.actionVertexTool().trigger())
        else:
            roi_path = os.path.join(site_folder, f'{roi_file_name}.geojson')
            mem = QgsVectorLayer(f'Polygon?crs={self.project.crs().authid()}', roi_file_name, 'memory')
            provider = mem.dataProvider()
            provider.addAttributes([QgsField('id', QMetaType.Type.Int)])
            mem.updateFields()
            polygon_feature = QgsFeature(mem.fields())
            polygon_feature.setGeometry(QgsGeometry.fromWkt('POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))')) # placeholder geometry, user will edit this to draw the actual ROI
            provider.addFeature(polygon_feature)
            save_options = QgsVectorFileWriter.SaveVectorOptions()
            save_options.driverName = 'GeoJSON'
            save_options.fileEncoding = 'UTF-8'
            QgsVectorFileWriter.writeAsVectorFormatV3(mem, roi_path, QgsCoordinateTransformContext(), save_options)
            layer = QgsVectorLayer(f'{roi_path}|geometrytype=Polygon', roi_file_name, 'ogr')
            self.project.addMapLayer(layer, False)
            group.insertLayer(0, layer)
            symbol = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            symbol.setColor(Qt.GlobalColor.transparent)
            symbol_layer = symbol.symbolLayer(0)
            symbol_layer.setStrokeWidth(0.8)
            layer.renderer().setSymbol(symbol)
            layer.triggerRepaint()
            self.interface.setActiveLayer(layer)
            self.interface.layerTreeView().setCurrentLayer(layer)
            layer.startEditing()

            for feature in layer.getFeatures():
                layer.deleteFeature(feature.id())

            QTimer.singleShot(100, lambda: self.interface.actionAddFeature().trigger())

    def _on_roi_done_clicked(self):
        # Save and stop editing any open ROI layers
        for layer in self.project.mapLayers().values():
            if layer.name().endswith('_ROI') and layer.isEditable():
                layer.commitChanges()

        for site in self.metadata:            
            group = self.root.findGroup(site)
            roi_layer = None

            for tree_layer in group.findLayers():
                if tree_layer.layer().name() == f'{site}_ROI':
                    roi_layer = tree_layer.layer()
                    break

            if not roi_layer:
                continue

            roi_geometry = QgsGeometry(next(roi_layer.getFeatures()).geometry())

            for tiff_source, tiff_data in list(self.metadata[site]['tiffs'].items()):
                tiff_layer = tiff_data['layer']

                if tiff_layer.name().endswith('_ROI_cropped'):
                    continue

                QgsMessageLog.logMessage(f'Creating an ROI-cropped TIFF for {tiff_layer.name()}', 'GeoLABEL', Qgis.Info)
                cropped_tiff_name = f'{tiff_layer.name()}_ROI_cropped'
                tiff_roi_geometry = QgsGeometry(roi_geometry) # copy so each TIFF transforms from the ROI's own CRS

                if roi_layer.crs() != tiff_layer.crs():
                    tiff_roi_geometry.transform(QgsCoordinateTransform(roi_layer.crs(), tiff_layer.crs(), self.project))

                polygon = json.loads(tiff_roi_geometry.asJson())

                layer = tiff_data['layer']
                remote = self._is_remote_tiff(tiff_source) # cropped where it lives: a remote TIFF in a cluster job, a local one here

                if remote:
                    dst_path = f'{self.remote_dir}/data/{site}/{cropped_tiff_name}.tif'
                    roi_cropped_tiff_path = f'{REMOTE_KEY_PREFIX}{dst_path}'
                else:
                    site_folder = os.path.join(self.project_folder, site)
                    os.makedirs(site_folder, exist_ok=True)
                    roi_cropped_tiff_path = os.path.join(site_folder, f'{cropped_tiff_name}.tif')
                    dst_path = roi_cropped_tiff_path

                src_path = self._raster_path(tiff_source) if remote else tiff_source.split('|')[0]

                if self._run_raster_op('crop_to_roi', {'src_path': src_path, 'polygon': polygon, 'dst_path': dst_path}, remote=remote) is None:
                    return

                if remote: # RemoteRaster shows the crop instead, in the same tile and data layers
                    try:
                        self._remoteraster_or_raise().show_file(layer, dst_path, cropped_tiff_name)
                    except Exception as e:
                        self.setup_status_label.setText(f'{cropped_tiff_name} was made on the HPC ({dst_path}) but can\'t be shown: {e}')
                        self.setup_status_label.setVisible(True)
                        return
                else:
                    layer.setDataSource(roi_cropped_tiff_path, cropped_tiff_name, 'gdal')

                self.metadata[site]['tiffs'].pop(tiff_source, None)
                tiff_data['layer'] = layer
                self.metadata[site]['tiffs'][roi_cropped_tiff_path] = tiff_data
                layer.triggerRepaint()

                for row in range(self.metadata[site]['table'].rowCount()):
                    item = self.metadata[site]['table'].item(row, 0)

                    if item.text() in tiff_source:
                        item.setText(cropped_tiff_name)
                        self.metadata[site]['table'].setCellWidget(row, 2, self._make_bands_checkboxes(site, roi_cropped_tiff_path, row, layer.bandCount()))

                        if isinstance(self.metadata[site]['table'].cellWidget(row, 1), QComboBox):
                            self._set_cell_to_modality_dropdown(site, roi_cropped_tiff_path, row)

                        break

        self._save_metadata()
        self.interface.mapCanvas().refresh()

    # PATCH FUNCTIONS # 

    def _get_num_patches_labeled(self):
        return sum(1 for label in self.patch_labels.values() if label != -1)

    def _check_patches_exist(self):
        patches_exist = True
        self.site_patch_ids = {site: [] for site in self.metadata}
        self.site_patch_layers = {site: None for site in self.metadata}
        self.site_segmentation_layers = {site: None for site in self.metadata}

        for site in self.metadata:
            site_has_patches = False

            for tree_layer in self.root.findGroup(site).findLayers():
                if tree_layer.layer().name() == f'{site}_patches':
                    site_has_patches = True
                    break

            if not site_has_patches:
                patches_exist = False
                break

        if patches_exist:
            for site in self.metadata:
                for tree_layer in self.root.findGroup(site).findLayers():
                    layer = tree_layer.layer()

                    if layer.name() == f'{site}_patches':
                        patches = list(layer.getFeatures())
                        self.site_patch_ids[site].extend([patch['patch_id'] for patch in patches])
                        self.site_patch_layers[site] = layer
                    elif layer.name() == f'{site}_segmentations':
                        self.site_segmentation_layers[site] = layer

            self._populate_patch_table()
            self.active_learning_strategy_container.setVisible(True)

        return patches_exist

    def _patchify(self):
        # 1. VALIDATE PATCH SIZE
        patch_size_str = self.patch_size_input.text().strip()
        try:
            patch_size = float(patch_size_str)
            resolutions = set(
                self.metadata[site]['tiffs'][tiff_source]['resolution']
                for site in self.metadata
                for tiff_source in self.metadata[site]['tiffs']
            )
            if patch_size <= 0 or any( not math.isclose(round(patch_size / res) * res, patch_size, rel_tol=1e-6) for res in resolutions ):
                msg = 'Patch size must be positive.' if patch_size <= 0 else 'Patch size must be divisible by all resolutions.'
                self.patch_size_error_message.setText(msg)
                self.patch_size_error_message.setVisible(True)
                return
        except Exception as e:
            self.patch_size_error_message.setText(f'Patch size must be a number. {e}')
            self.patch_size_error_message.setVisible(True)
            return

        self.patch_size_error_message.setVisible(False)
        self.patch_size = float(patch_size)
        QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_size', str(self.patch_size))

        self.site_patch_ids = {site: [] for site in self.metadata}
        site_features = {}
        all_rank_indices = [] if self.domain_knowledge_yes.isChecked() else None

        self.site_patch_layers = {site: None for site in self.metadata}
        self.site_segmentation_layers = {site: None for site in self.metadata}
        self.site_patch_ranks = {site: [] for site in self.metadata}
        patch_id = 0

        for site in self.metadata:
            QApplication.processEvents()

            # 2-4. EXTENT, NO-DATA FILTERING, AND DOMAIN KNOWLEDGE RANKING (raster_operations.patchify)
            tiffs = [{'path': self._raster_path(tiff_source), 'resolution': tiff_data['resolution']} for tiff_source, tiff_data in self.metadata[site]['tiffs'].items()]
            dk = None

            if self.domain_knowledge_yes.isChecked():
                dk_modality = self.domain_knowledge_modality_dropdown.currentText()
                dk_source = next(ts for ts, td in self.metadata[site]['tiffs'].items() if td['modality'] == dk_modality)
                dk = {'path': self._raster_path(dk_source),
                      'resolution': self.metadata[site]['tiffs'][dk_source]['resolution'],
                      'band': self.metadata[site]['tiffs'][dk_source]['selected_bands'][0]}

            scan = self._run_raster_op('patchify', {'tiffs': tiffs, 'patch_size': self.patch_size, 'dk': dk})

            if scan is None:
                return

            for name, seconds in scan.get('scan_seconds', {}).items():
                QgsMessageLog.logMessage(f'Scanned valid patches in {name} in {seconds} s', 'GeoLABEL', Qgis.Info)

            extent_left, extent_top = scan['extent_left'], scan['extent_top']

            # 5. CREATE QgsFeatures ONLY FOR VALID PATCHES
            self.setup_status_label.setText(f'Creating {site} patches...')
            self.setup_status_label.setVisible(True)
            QApplication.processEvents()

            features = []

            for r, c in scan['keep']:
                x = extent_left + c * self.patch_size
                y = extent_top - r * self.patch_size
                feature = QgsFeature()
                feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, y - self.patch_size, x + self.patch_size, y)))
                features.append(feature)

            if self.domain_knowledge_yes.isChecked():
                all_rank_indices.extend(scan['rank_indices'])

            site_features[site] = features
            self.site_patch_ids[site] = list(range(patch_id, patch_id + len(features)))
            patch_id += len(features)

        if self.domain_knowledge_yes.isChecked():
            patch_ranks = ((-np.array(all_rank_indices)).argsort().argsort() + 1).astype(int).tolist()

        patch_id = 0

        for site in self.metadata:
            for i, feature in enumerate(site_features[site]):
                corrected_patch_id = patch_id + i

                if self.domain_knowledge_yes.isChecked():
                    feature.setAttributes([corrected_patch_id, -1, None, all_rank_indices[corrected_patch_id], patch_ranks[corrected_patch_id]]) # [patch_id, label, prediction, rank_index, rank]
                else:
                    feature.setAttributes([corrected_patch_id, -1, None])  # [patch_id, label, prediction]

            QgsMessageLog.logMessage(f'Generated {len(site_features[site])} patches for {site}', 'GeoLABEL', Qgis.Info)
            patch_id += len(site_features[site])

            # Create fields
            fields = QgsFields()
            fields.append(QgsField(name='patch_id', type=QMetaType.Type.Int, typeName='integer'))
            fields.append(QgsField(name='label', type=QMetaType.Type.Int, typeName='integer')) # field to store labels
            fields.append(QgsField(name='prediction', type=QMetaType.Type.Double, typeName='double')) # field to store model predictions

            if self.domain_knowledge_yes.isChecked():
                fields.append(QgsField(name='rank_index', type=QMetaType.Type.Double, typeName='double'))
                fields.append(QgsField(name='rank', type=QMetaType.Type.Int, typeName='integer'))

            # Create memory layer
            layer = QgsVectorLayer(f'Polygon?crs={self.metadata[site]["tiffs"][list(self.metadata[site]["tiffs"].keys())[0]]["layer"].crs().authid()}', 'temp', 'memory')
            provider = layer.dataProvider()
            provider.addAttributes(fields)
            layer.updateFields()
            provider.addFeatures(site_features[site])

            # Save to GeoJSON
            site_folder = os.path.join(self.project_folder, site)
            os.makedirs(site_folder, exist_ok=True)
            patch_geojson_path = os.path.join(site_folder, f'{site}_patches.geojson')
            save_options = QgsVectorFileWriter.SaveVectorOptions()
            save_options.driverName = 'GeoJSON'
            save_options.fileEncoding = 'UTF-8'
            group = self.root.findGroup(site)
            self._replacing_patches = True

            for tree_layer in group.findLayers():
                if tree_layer.layer().name() == f'{site}_patches':
                    group.removeLayer(tree_layer.layer()) # removes any existing patches layer for the site to prevent duplicates and ensure the latest patchification is displayed

            QgsVectorFileWriter.writeAsVectorFormatV3(layer, patch_geojson_path, QgsCoordinateTransformContext(), save_options)
            layer = QgsVectorLayer(patch_geojson_path, f'{site}_patches', 'ogr') # adds the layer to QGIS
            self.site_patch_layers[site] = layer # stores the reference to the patches layer for the site in the site_patch_layers dictionary for later use in labeling and table population
            self.site_patch_layers[site].setRenderer(self._create_patch_renderer())
            self.site_patch_layers[site].triggerRepaint()
            self.project.addMapLayer(layer, False)
            group.insertLayer(0, layer)
            self.interface.setActiveLayer(layer) # sets the newly created patches layer as the active layer in QGIS

        self.num_patches = patch_id  # stores the total number of patches generated across all sites to keep track of progress and for use in labeling and table population
        QgsExpressionContextUtils.setProjectVariable(self.project, 'num_patches', self.num_patches) # saves the total number of patches to the project settings to preserve state across sessions
        self.patch_ids = list(range(self.num_patches)) # stores the list of patch IDs for easy reference when updating labels based on user input in the table
        QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_ids', json.dumps(self.patch_ids))
        self.patch_labels = {patch_id: -1 for patch_id in self.patch_ids}
        QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_labels', json.dumps(self.patch_labels))
        self.num_batches = math.ceil(len(self.patch_ids) / 8) # batch size 8
        QgsExpressionContextUtils.setProjectVariable(self.project, 'num_batches', self.num_batches) # saves the total number of batches to the project settings to preserve state across sessions
        QgsMessageLog.logMessage(f'Total patches generated across all sites: {len(self.patch_ids)}', 'GeoLABEL', Qgis.Info)
        self._populate_patch_table() # populates the patch table with the generated patches and their initial labels for the user to start labeling
        self.active_learning_strategy_container.setVisible(True)
        self.setup_status_label.setVisible(False)
        QTimer.singleShot(0, lambda: setattr(self, '_replacing_patches', False))

    def _populate_patch_table(self):
        self.labeling_section.adjustSize()
        QgsMessageLog.logMessage(f'Total patches generated across all sites: {self.num_patches}', 'GeoLABEL', Qgis.Info)
        QgsMessageLog.logMessage(f'Number of batches to label (batch size 8): {self.num_batches}', 'GeoLABEL', Qgis.Info)

        self.patchify_button.setVisible(False)
        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')
        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when populating the table
        self.patch_table.setRowCount(self.num_patches)
        self.patch_id_to_fid = {} # dictionary to map patch_id to feature internal ID for easy updates later
        QgsMessageLog.logMessage(f'Populating patch table with {self.num_patches} patches', 'GeoLABEL', Qgis.Info)

        for site in self.metadata:
            site_patches = list(self.site_patch_layers[site].getFeatures())

            for patch in site_patches:
                patch_id = patch['patch_id']
                label = patch['label']
                self.patch_id_to_fid[patch_id] = patch.id() # store the mapping of patch_id to feature ID
                id_cell = QTableWidgetItem(str(patch_id))
                id_cell.setFlags(id_cell.flags() ^ Qt.ItemFlag.ItemIsEditable)  # makes patch_id column read-only
                self.patch_table.setItem(patch_id, 0, id_cell)
                label_cell = QTableWidgetItem(str(label))
                self.patch_table.setItem(patch_id, 1, label_cell)
                self._set_patch_row_color(patch_id, label)  # sets the initial row color based on the label value

        self.patch_table.blockSignals(False)  # Unblock signals after populating the table
        self.patch_table.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Expanding)
        self.patch_table.resizeColumnsToContents() # Shrink table to content width
        total_width = self.patch_table.verticalHeader().width()
        total_width += self.patch_table.horizontalHeader().length()
        total_width += self.patch_table.frameWidth() * 2
        total_width += self.patch_table.verticalScrollBar().sizeHint().width()
        self.patch_table.setFixedWidth(total_width)
        self._update_patches_table_max_height() # Adjust the maximum height of the patch table based on the number of patches and available space in the panel
        self.labeling_section.adjustSize()

    # DOMAIN KNOWLEDGE FUNCTIONS #

    def _on_domain_knowledge_yes(self):
        self.domain_knowledge_heuristic.setVisible(True)
        self.patch_size_container.setVisible(False)
        QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_knowledge_enabled', True)
        self._update_active_learning_strategy_options()

    def _on_domain_knowledge_no(self):
        self.domain_knowledge_heuristic.setVisible(False)
        self.patch_size_container.setVisible(True)
        QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_knowledge_enabled', False)
        self._update_active_learning_strategy_options()

    def _on_domain_knowledge_modality_changed(self, modality):
        QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_knowledge_modality', self.domain_knowledge_modality_dropdown.currentText())

        if modality and self.domain_knowledge_direction_dropdown.currentText():
            self.patch_size_container.setVisible(True)
        else:
            self.patch_size_container.setVisible(False)

    def _on_domain_knowledge_direction_changed(self, direction):
        QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_knowledge_direction', self.domain_knowledge_direction_dropdown.currentText())

        if direction and self.domain_knowledge_modality_dropdown.currentText():
            self.patch_size_container.setVisible(True)
        else:
            self.patch_size_container.setVisible(False)

    def _update_active_learning_strategy_options(self):
        current = self.active_learning_strategy_dropdown.currentText()

        if self.domain_knowledge_yes.isChecked():
            options = ['Select...', 'Random', 'Heuristic', 'Uncertainty', 'Certainty', 'MultimodAL']
        else:
            options = ['Select...', 'Random', 'Uncertainty', 'Certainty']

        self.active_learning_strategy_dropdown.blockSignals(True)
        self.active_learning_strategy_dropdown.clear()
        self.active_learning_strategy_dropdown.addItems(options)

        if current in options:
            self.active_learning_strategy_dropdown.setCurrentText(current)
        else:
            self.active_learning_strategy_dropdown.setCurrentIndex(0)
            self.active_learning_strategy = None
            QgsExpressionContextUtils.setProjectVariable(self.project, 'active_learning_strategy', None)

        self.active_learning_strategy_dropdown.blockSignals(False)

    def _on_active_learning_strategy_changed(self, text):
        if text != 'Select...':
            self.active_learning_strategy = text
            self.mode_container.setVisible(True)
        else:
            self.active_learning_strategy = None
            self.mode_container.setVisible(False)

        QgsExpressionContextUtils.setProjectVariable(self.project, 'active_learning_strategy', self.active_learning_strategy)

    def _reset_labeling_ui_for_mode_switch(self):
        self.start_labeling_button.setVisible(True)
        self.patch_table_container.setVisible(False)
        self.labeling_instructions_label.setVisible(False)
        self.progress_label.setVisible(False)
        self.progress_bar.setVisible(False)
        self.classify_button.setVisible(False)
        self.segmentation_container.setVisible(False)
        self.advance_shortcut.setEnabled(False)
        self.advance_label.setVisible(False)
        self.focus_patch_button.setChecked(False)

    def _on_mode_changed(self, text):
        if self.mode == 'Local':
            server.stop_server('backend')
        elif self.mode == 'Docker':
            try:
                self._stop_geolabel_container()
            except Exception:
                pass
        elif self.mode == 'Remote':
            if getattr(self, 'job_id', None):
                requests.post('http://localhost:9000/ssh_cancel', json={'job_id': self.job_id}, headers=self._server_headers())
                self.job_id = None

            self._stop_ssh_gateway()

        if text != 'Select...':
            self.mode = text
            self._reset_labeling_ui_for_mode_switch()

            if text == 'Remote':
                self.labeling_section.setVisible(False)
                self.setup_status_label.setVisible(False)
                self._show_hpc_connection('remote_mode')
            elif text == 'Docker':
                self.remote_container.setVisible(False)
                docker_running, error = self._check_docker_running()

                if docker_running:
                    self.setup_status_label.setVisible(False)
                    self.labeling_section.setVisible(True)
                else:
                    self.setup_status_label.setText(error)
                    self.setup_status_label.setVisible(True)
                    self.labeling_section.setVisible(False)
            else:
                self.remote_container.setVisible(False)
                self.labeling_section.setVisible(True)
                self.setup_status_label.setVisible(False)
        else:
            self.mode = None
            self.remote_container.setVisible(False)
            self.labeling_section.setVisible(False)
            self.setup_status_label.setVisible(False)

        QgsExpressionContextUtils.setProjectVariable(self.project, 'mode', self.mode)

    # REMOTE TIFF METHODS #
    # Remote TIFFs are RemoteRaster's layers: it makes their copies and mosaics, and shows them. GeoLABEL runs its own steps (statistics, patches,
    # ROI crops, labeling) on their files on the cluster, through its own login, which RemoteRaster shares (see _start_server).
    def _is_remote_tiff(self, tiff_source):
        return tiff_source.startswith(REMOTE_KEY_PREFIX)

    def _remote_path(self, tiff_source):
        """A remote TIFF's path on the cluster (a COG copy, a COG used in place, a mosaic VRT, or GeoLABEL's crop of one)."""

        return tiff_source[len(REMOTE_KEY_PREFIX):]

    def _has_hpc_tiffs(self):
        return any(self._is_remote_tiff(tiff_source) for site in getattr(self, 'metadata', {}) for tiff_source in self.metadata[site]['tiffs'])

    def _tile_layer_for(self, tiff_source):
        """A remote TIFF's RemoteRaster tile layer (None for a local TIFF)."""

        if not self._is_remote_tiff(tiff_source):
            return None

        path = self._remote_path(tiff_source)

        return next((layer for layer in self.project.mapLayers().values() if layer.customProperty(RR_TILE_PROPERTY) == path), None)

    def _shown_bands(self, tiff_source):
        """The bands a remote TIFF's tiles show, sorted (e.g. chosen in RemoteRaster when it was added), or [] for the default or a local TIFF."""

        tile_layer = self._tile_layer_for(tiff_source)
        bands = str(tile_layer.customProperty(RR_BANDS_PROPERTY) or '') if tile_layer is not None else ''

        return sorted({int(band) for band in bands.split(',') if band.strip().isdigit()})

    def _show_checked_bands(self, site, tiff_source):
        """A remote TIFF's tiles show the bands checked in its site table row (3 or more: the first three as RGB; 1 or 2: the first)."""

        tile_layer = self._tile_layer_for(tiff_source)
        remoteraster = self._remoteraster()

        if tile_layer is None or remoteraster is None:
            return

        try:
            remoteraster.set_bands(tile_layer, self.metadata[site]['tiffs'][tiff_source]['selected_bands'])
        except Exception as e:
            QgsMessageLog.logMessage(f'RemoteRaster could not show the checked bands of {tile_layer.name()}: {e}', 'GeoLABEL', Qgis.Warning)

    def _raster_path(self, tiff_source):
        """Path that raster_operations should read: the HPC path when the step runs on the HPC, otherwise the local path."""

        if self._is_remote_tiff(tiff_source):
            return self._remote_path(tiff_source)

        local_path = tiff_source.split('|')[0]

        if not self._has_hpc_tiffs():
            return local_path

        # Local TIFF in a project that also has remote TIFFs: upload it so one HPC job can read every TIFF
        remote_path = f'{self.remote_dir}/local_rasters/{os.path.basename(local_path)}'
        self._pending_uploads[local_path] = remote_path

        return remote_path

    def _readable_source(self, site, tiff_source):
        """What rasterio opens to read a site TIFF here: a local TIFF's file, or a remote TIFF's data layer's source (streamed through RemoteRaster's gateway)."""

        if self._is_remote_tiff(tiff_source):
            return self.metadata[site]['tiffs'][tiff_source]['layer'].source()

        return tiff_source.split('|')[0]

    def _gdal_env(self):
        """GDAL settings for reading remote TIFFs with rasterio through the gateway."""

        return rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', VSI_CACHE=True, GDAL_HTTP_MAX_RETRY='3', GDAL_HTTP_RETRY_DELAY='1')

    def _hpc_connected(self):
        try:
            return requests.get('http://127.0.0.1:9000/hpc/status', headers=self._server_headers(), timeout=2).json().get('connected', False) and bool(self.remote_dir)
        except Exception:
            return False

    def _run_raster_op(self, task, args, progress_bar=None, error_label=None, remote=None):
        """Runs a raster_operations task locally, or as a Slurm job on the HPC (by default when the project has remote TIFFs). Returns the result (True for tasks without one), or None on failure."""

        progress_bar = progress_bar or self.setup_progress_bar
        status_label = self._status_label_for(progress_bar)
        remote = self._has_hpc_tiffs() if remote is None else remote
        error_label = error_label or status_label
        progress = self._progress_reporter(progress_bar, status_label)

        try:
            if remote:
                result = self._run_remote_raster_op(task, args, progress)
            else:
                if task in ('compute_statistics', 'patchify', 'crop_to_roi'):
                    args = {**args, 'progress': progress}

                result = getattr(raster_operations, task)(**args)

            if self.is_unloaded: # reloaded while the task ran: this instance's panel is gone, so the caller stops here
                return None

            return True if result is None else result
        except Exception as e:
            QgsMessageLog.logMessage(f'{task} failed: {e}', 'GeoLABEL', Qgis.Critical)

            if not self.is_unloaded:
                error_label.setText(f'{task.replace("_", " ").capitalize()} failed: {e}')
                error_label.setVisible(True)

            return None
        finally:
            if not self.is_unloaded:
                progress_bar.setVisible(False)
                progress_bar.setRange(0, 100)

                if status_label is not error_label:
                    status_label.setVisible(False)

    def _status_label_for(self, progress_bar):
        """The label that shows waiting messages and errors next to each progress bar."""

        return {self.progress_bar: self.progress_label}.get(progress_bar, self.setup_status_label)

    def _progress_reporter(self, progress_bar, status_label):
        """progress(done, total, message): a filling bar when total > 0, otherwise a busy bar with the message in status_label (e.g. while a Slurm job waits)."""

        def progress(done, total, message):
            if self.is_unloaded or sip.isdeleted(progress_bar): # reloaded while a task ran: its widgets are gone
                return

            if total: # determinate progress
                if total > 1_000_000: # e.g. a count of bytes; QProgressBar takes 32-bit ints, so large totals are shown in thousandths
                    done, total = round(done / total * 1000), 1000

                progress_bar.setRange(0, total)
                progress_bar.setValue(done)
                progress_bar.setFormat(f'{message} (%p%)')
                status_label.setVisible(False)
            else: # waiting (e.g. for a Slurm job to start)
                progress_bar.setRange(0, 0)
                status_label.setText(message)
                status_label.setVisible(True)

            progress_bar.setVisible(True)
            QApplication.processEvents()

        return progress

    def _run_remote_raster_op(self, task, args, progress):
        """Runs one raster_operations task as a Slurm job on the HPC and returns its result."""

        outcome = self._run_remote_raster_ops(task, [args], progress)[0]

        if 'error' in outcome:
            raise RuntimeError(outcome['error'])

        return outcome['result']

    def _run_remote_raster_ops(self, task, args_list, progress, summary=None, labels=None):
        """
        Runs a raster_operations task on the HPC as one Slurm job per entry of args_list, all in parallel. Returns [{'result': ...} or {'error': ...}] in order.
        With one job, progress shows its own messages; with several, a combined bar ("<summary>: 1 of 3 done").
        """

        if not self._hpc_connected():
            raise RuntimeError('Not connected to the HPC. Click ☁️ Add remote TIFFs to log in.')

        num_jobs = len(args_list)
        labels = labels or [f'{task} {index + 1}' for index in range(num_jobs)]
        summary = summary or task.replace('_', ' ').capitalize()
        payload = {'task': task, 'args_list': args_list, 'remote_dir': self.remote_dir, 'uploads': [[local, remote] for local, remote in self._pending_uploads.items()]}
        outcomes = [None] * num_jobs
        fractions = [0.0] * num_jobs # each job's progress, 0 to 1

        # The stream is read on a background thread while this waits in a nested event loop (like QDialog.exec),
        # so each status message is drawn as it arrives instead of when the next one does
        loop = QEventLoop()
        stream = _NdjsonStream('http://127.0.0.1:9000/hpc/task', payload, self._server_headers())

        def show_jobs():
            num_finished = sum(outcome is not None for outcome in outcomes)

            if num_finished == 0 and not any(fractions):
                progress(0, 0, f'{summary}: waiting for {num_jobs} CPU jobs...')
            else:
                progress(round(1000 * sum(fractions)), 1000 * num_jobs, f'{summary}: {num_finished} of {num_jobs} done')

        def on_message(message):
            index = message.get('index')

            if 'partition' in message:
                QgsMessageLog.logMessage(f'CPU partition for {task}: {message["partition"]}', 'GeoLABEL', Qgis.Info)

            if index is None: # preparing the environment, shared by all the jobs
                if 'error' in message: # nothing ran
                    for job in range(num_jobs):
                        outcomes[job] = outcomes[job] or {'error': message['error']}

                    loop.quit()
                elif 'done' in message:
                    loop.quit()
                elif 'progress' in message:
                    progress(message['progress'], message.get('total', 100), message.get('step', task))
                elif 'step' in message:
                    progress(0, 0, message['step'])

                return

            if outcomes[index] is not None:
                return

            if 'job_id' in message:
                QgsMessageLog.logMessage(f'Job {message["job_id"]} ({task}, {labels[index]}) running on the {message["compute_node"]} compute node', 'GeoLABEL', Qgis.Info)

            if 'result' in message:
                outcomes[index] = {'result': message['result']}
                fractions[index] = 1.0
            elif 'error' in message:
                if message.get('traceback'):
                    QgsMessageLog.logMessage(message['traceback'], 'GeoLABEL', Qgis.Critical)

                outcomes[index] = {'error': message['error']}
                fractions[index] = 1.0
            elif 'progress' in message and message.get('total'):
                fractions[index] = message['progress'] / message['total']

            if num_jobs == 1: # one job: show its own messages
                if 'progress' in message and outcomes[index] is None:
                    progress(message['progress'], message.get('total', 100), message.get('step', task))
                elif 'step' in message:
                    progress(0, 0, message['step'])
            else:
                show_jobs()

        def on_failed(error):
            for job in range(num_jobs):
                outcomes[job] = outcomes[job] or {'error': f'Lost contact with the SSH gateway: {error}'}

        stream.message.connect(on_message)
        stream.failed.connect(on_failed)
        stream.finished.connect(loop.quit)
        stream.start()

        with self._panel_controls_disabled():
            loop.exec()

        return [outcome or {'error': 'The HPC task ended without a result'} for outcome in outcomes]

    @contextmanager
    def _panel_controls_disabled(self):
        """Disables the panel's controls while an HPC task runs, so steps can't be started on top of each other. Labels and progress bars stay readable and QGIS stays usable."""

        container = self.panel.widget().widget() # the scroll area's content
        controls = [widget for widget in container.findChildren(QWidget)
                    if isinstance(widget, (QAbstractButton, QComboBox, QLineEdit, QAbstractItemView)) and widget.isEnabled() and widget is not self.reset_button] # Reset stays usable, e.g. to stop a long task

        for widget in controls:
            widget.setEnabled(False)

        try:
            yield
        finally:
            for widget in controls: # only those that were enabled before
                if not sip.isdeleted(widget):
                    widget.setEnabled(True)

    def _show_hpc_connection(self, purpose, on_connected=None):
        """Shows the SSH login form: in the Sites section to add remote TIFFs ('connect') or in the Mode section ('remote_mode')."""

        self.hpc_purpose = purpose
        self.hpc_on_connected = on_connected
        (self.sites_hpc_layout if purpose == 'connect' else self.mode_layout).addWidget(self.remote_container)
        self.awaiting_ssh_response = False
        self.awaiting_remote_base_dir = False
        self.ssh_prompt_container.setVisible(False)
        self.ssh_response_input.clear()
        self.ssh_response_input.setEchoMode(QLineEdit.EchoMode.Normal)
        self.hpc_status_label.setVisible(False)
        self.login_button.setText('Login')
        self.login_button.setEnabled(True)
        self.login_button.setVisible(bool(self.username_input.text().strip()) and bool(self.remote_host_input.text().strip()))
        self.remote_container.setVisible(True)

        if purpose == 'connect': # the user asked to log in, so they can start typing right away
            QTimer.singleShot(0, self._focus_hpc_connection)

    def _focus_hpc_connection(self):
        """Puts the cursor in the first empty login field (the username, unless it is remembered from last time)."""

        if self.is_unloaded or not self.remote_container.isVisible():
            return

        has_username = bool(self.username_input.text().strip())
        has_remote_host = bool(self.remote_host_input.text().strip())
        field = self.remote_host_input if has_username and not has_remote_host else self.username_input

        self.panel.activateWindow() # the panel may not be the active window after clicking in the map or Layers panel
        field.setFocus(Qt.FocusReason.OtherFocusReason)
        field.end(False)

    def _on_add_hpc_tiffs_clicked(self):
        """Adds remote TIFFs to a site with RemoteRaster (its file browser, copies, mosaics and display), after GeoLABEL's login, which it shares."""

        if self._remoteraster() is None:
            QMessageBox.information(self.panel, 'GeoLABEL', 'Remote TIFFs are added and shown with the RemoteRaster plugin. Install it (Plugins > Manage '
                                                            'and Install Plugins), make sure it is enabled, then click ☁️ Add remote TIFFs again.')
            return

        site = self._choose_site_for_remote_tiffs()

        if site is None:
            return

        if self._hpc_connected():
            self._add_remote_tiffs(site)
        else:
            self._show_hpc_connection('connect', functools.partial(self._add_remote_tiffs, site))

    def _choose_site_for_remote_tiffs(self):
        """The site to add remote TIFFs to: the only one, or one chosen in a small window (the group selected in the Layers panel first). None if cancelled."""

        sites = [group.name() for group in self.root.findGroups()]

        if len(sites) <= 1:
            return sites[0] if sites else None

        node = self.interface.layerTreeView().currentNode()

        while node is not None and node.parent() is not None and node.parent() is not self.root: # the site group the selected layer is in
            node = node.parent()

        current = node.name() if isinstance(node, QgsLayerTreeGroup) and node.name() in sites else sites[0]
        site, ok = QInputDialog.getItem(self.panel, 'Add remote TIFFs', 'Site:', sites, sites.index(current), False)

        return site if ok else None

    def _add_remote_tiffs(self, site):
        """Opens RemoteRaster's file browser; the TIFFs it adds go in the site's group, and _on_tiff_added_to_group adds them to its table."""

        group = self.root.findGroup(site)

        if self.is_unloaded or group is None: # e.g. the site was removed while logging in
            return

        try:
            self._remoteraster_or_raise().add_rasters(group, self._on_remote_tiffs_added)
        except Exception as e:
            QgsMessageLog.logMessage(f'RemoteRaster could not add TIFFs: {e}', 'GeoLABEL', Qgis.Critical)
            self.hpc_load_label.setText(f'RemoteRaster could not add TIFFs: {e}')
            self.hpc_load_label.setVisible(True)

    def _on_remote_tiffs_added(self, data_layers):
        if not self.is_unloaded and data_layers:
            self._update_mode_options()
            self._save_metadata()

    def _move_layer_node(self, node, group, index):
        """Moves a Layers panel node to `index` in `group` (QGIS moves nodes by inserting a clone and removing the original), keeping its visibility."""

        group.insertChildNode(index, node.clone())
        node.parent().removeChildNode(node)

    def _move_tiff_to_tile_layer(self, tile_layer):
        """A remote TIFF's tile layer was dragged to another site's group: moves its data layer there too, directly below it, which moves the TIFF to that site."""

        if self.is_unloaded or self.project.mapLayer(tile_layer.id()) is None:
            return

        tile_node = self.root.findLayer(tile_layer.id())
        tiff_layer = next((layer for layer in self.project.mapLayers().values() if layer.customProperty(RR_DATA_PROPERTY) == tile_layer.customProperty(RR_TILE_PROPERTY)), None)
        tiff_node = self.root.findLayer(tiff_layer.id()) if tiff_layer is not None else None

        if tile_node is None or tiff_node is None or tiff_node.parent() is tile_node.parent() or tile_node.parent() is self.root:
            return

        group = tile_node.parent()
        self._move_layer_node(tiff_node, group, group.children().index(tile_node) + 1) # _on_rows_inserted then handles the TIFF's move

    def _after_tiff_moved(self, tiff_layer, old_site, new_site):
        """After a TIFF moved to another site's group: a remote TIFF's tile layer follows (directly above it). Its file on the cluster stays where it is."""

        if self.is_unloaded or self.project.mapLayer(tiff_layer.id()) is None:
            return

        tile_layer = self._tile_layer_for(_tiff_key(tiff_layer))
        tiff_node = self.root.findLayer(tiff_layer.id())
        tile_node = self.root.findLayer(tile_layer.id()) if tile_layer is not None else None

        if tiff_node is not None and tile_node is not None:
            group = tiff_node.parent()
            tiff_index = group.children().index(tiff_node)

            if tile_node.parent() is not group or group.children().index(tile_node) != tiff_index - 1:
                self._move_layer_node(tile_node, group, tiff_index)

        self._save_metadata() # the TIFF is now saved under the new site

    def _update_mode_options(self):
        """Projects with remote TIFFs label in Remote mode only, next to the data, so the mode is fixed to Remote."""

        has_hpc_tiffs = self._has_hpc_tiffs()

        if has_hpc_tiffs and self.mode_dropdown.currentText() != 'Remote':
            self.mode_dropdown.setCurrentText('Remote')

        self.mode_dropdown.setEnabled(not has_hpc_tiffs)
        self.mode_dropdown.setToolTip('This project has remote TIFFs, so labeling runs in Remote mode next to the data.' if has_hpc_tiffs else '')

    def _on_remote_layers_ready(self):
        """
        RemoteRaster logged in and reopened its data layers (RemoteRaster calls this; see _remoteraster), which can then be read: fills in the site
        table rows of remote TIFFs that were waiting for them, e.g. in a project reopened before logging in.
        """

        if self.is_unloaded or not getattr(self, 'metadata', None):
            return

        self.hpc_load_label.setVisible(False)
        reloaded_layers = []

        for site in self.metadata:
            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                layer = tiff_data.get('layer') # missing if the layer was removed from the project, e.g. in QGIS's unavailable-layers dialog

                if self._is_remote_tiff(tiff_source) and layer is not None and layer.isValid():
                    tiff_data['band_count'] = layer.bandCount()
                    self._create_tiff_row(site, tiff_source) # only if it wasn't built from the metadata already
                    reloaded_layers.append(layer)

        self._update_modality_dropdowns()
        self._check_all_tiffs_have_modality()

        if reloaded_layers:
            self._save_metadata()

        if self.zoom_when_remote_ready: # the zoom when the project opened had nothing to zoom to, since these weren't readable yet
            self.zoom_when_remote_ready = False
            self._zoom_to_tiff_layers(reloaded_layers)

    # REMOTE LOGIN METHODS #
    def _on_username_changed(self, text):
        if text:
            QgsExpressionContextUtils.setProjectVariable(self.project, 'username', text)
            self.remote_host_container.setVisible(True)
        else:
            self.remote_host_container.setVisible(False)
            self.ssh_prompt_container.setVisible(False)

    def _on_remote_host_changed(self, text):
        if text:
            QgsExpressionContextUtils.setProjectVariable(self.project, 'remote_host', text)
            self.login_button.setVisible(True)

    def _on_login_clicked(self):
        purpose = getattr(self, 'hpc_purpose', 'remote_mode') # 'connect': log in to add remote TIFFs; 'remote_mode': also upload files and start the backend job
        status_label = self.hpc_status_label if purpose == 'connect' else self.setup_status_label
        self.ssh_status_label = status_label # used by _on_ssh_message
        self.login_button.setEnabled(False)

        if getattr(self, 'awaiting_ssh_response', False):
            response_text = self.ssh_response_input.text()

            if getattr(self, 'awaiting_remote_base_dir', False) and response_text.strip():
                self.remote_base_dir = response_text.strip()
                QgsExpressionContextUtils.setProjectVariable(self.project, 'remote_base_dir', self.remote_base_dir)

            submitted_base_dir = self.awaiting_remote_base_dir
            self.awaiting_remote_base_dir = False
            self.ssh_prompt_container.setVisible(False)
            self.login_button.setText('Login')
            self.setup_progress_bar.setVisible(False)

            if not submitted_base_dir:
                status = 'Authenticating with the remote server...'
            elif purpose == 'remote_mode':
                status = f'Using remote base directory: {self.remote_base_dir}' if self.remote_base_dir else 'Using the default remote base directory...'
            elif getattr(getattr(self, 'hpc_on_connected', None), 'func', None) == self._add_remote_tiffs:
                status = 'Opening the remote file browser...'
            else: # reconnecting after reopening a project with remote TIFFs
                status = 'Loading the remote TIFFs...'

            status_label.setText(status)
            status_label.setVisible(True)
            self.ssh_response_input.clear()
            url, payload = 'http://localhost:9000/ssh_respond', {'response': response_text}
        else:
            if not self._start_server('ssh'):
                self.login_button.setEnabled(True)
                return

            payload = {'purpose': purpose,
                       'username': self.username_input.text(),
                       'remote_host': self.remote_host_input.text(),
                       'remote_base_dir': self.remote_base_dir,
                       'project_name': self.project.baseName()}

            if purpose == 'remote_mode':
                if not self._calculate_statistics(): # runs on the HPC when the project has remote TIFFs
                    self.login_button.setEnabled(True)
                    return

                self._write_metadata_json()
                payload.update({'patch_paths': {site: os.path.join(self.project_folder, site, f'{site}_patches.geojson') for site in self.metadata},
                                'tiff_paths': {site: list(self.metadata[site]['tiffs'].keys()) for site in self.metadata}, # the gateway skips remote TIFFs
                                'metadata_path': os.path.join(self.project_folder, 'metadata.json'),
                                'statistics_path': os.path.join(self.project_folder, 'statistics.json')})

            status_label.setText('Connecting to the remote server...')
            status_label.setVisible(True)
            url = 'http://localhost:9000/ssh_login'

        self.awaiting_ssh_response = False
        self.ssh_stream = _NdjsonStream(url, payload, self._server_headers()) # kept so it isn't garbage collected while running
        self.ssh_stream.message.connect(self._on_ssh_message)
        self.ssh_stream.failed.connect(lambda error: self._on_ssh_message({'error': f'Lost contact with the SSH gateway: {error}'}))
        self.ssh_stream.start()

    def _on_ssh_message(self, data):
        """Handles one message from the SSH gateway's login stream (see _on_login_clicked)."""

        if self.is_unloaded:
            return

        status_label = self.ssh_status_label

        if getattr(self, 'panel', None) is not None:
            scroll_bar = self.panel.widget().verticalScrollBar()
            scroll_bar.setValue(scroll_bar.maximum())

        if 'step' in data:
            self.awaiting_ssh_response = False
            self.ssh_prompt_container.setVisible(False)
            self.ssh_response_input.clear()
            self.login_button.setText('Login')

            if 'partition' in data:
                QgsMessageLog.logMessage(f'GPU partition: {data["partition"]}', 'GeoLABEL', Qgis.Info)
            elif 'job_id' in data:
                self.job_id = data['job_id']
                QgsMessageLog.logMessage(f'Submitted job {self.job_id} on the remote machine', 'GeoLABEL', Qgis.Info)
            elif 'compute_node' in data:
                QgsMessageLog.logMessage(f'Job {self.job_id} running on the {data["compute_node"]} compute node', 'GeoLABEL', Qgis.Info)

            if 'progress' in data:
                percent = int(data['progress'])
                self.setup_progress_bar.setFormat(f"{data['step']} ({percent}%)")
                self.setup_progress_bar.setValue(percent)
                self.setup_progress_bar.setVisible(True)
                status_label.setVisible(False)
            else:
                self.setup_progress_bar.setVisible(False)
                status_label.setText(data['step'])
                status_label.setVisible(True)
        elif 'prompt' in data:
            status_label.setVisible(False) # waiting on the user, not the server
            self.awaiting_ssh_response = True
            self.awaiting_remote_base_dir = 'default_remote_base_dir' in data
            self.ssh_prompt_label.setText(data['prompt'])
            self.ssh_prompt_label.setWordWrap(True)
            self.ssh_response_input.setEchoMode(QLineEdit.EchoMode.Normal if data['echo'] else QLineEdit.EchoMode.Password)
            self.ssh_response_input.setText(data.get('default_remote_base_dir', ''))
            remoteraster = self._remoteraster() # its remote file browser, over this login (lent to it before this prompt)
            self.browse_base_dir_button.setVisible(self.awaiting_remote_base_dir and hasattr(remoteraster, 'browse_for_folder')
                                                   and remoteraster.can_browse_folders())
            self.ssh_prompt_container.setVisible(True)
            self.ssh_response_input.setFocus()
            self.login_button.setText('Submit')
            self.login_button.setEnabled(True)
            QApplication.processEvents()
            scroll = self.panel.widget()  # QScrollArea
            scroll.ensureWidgetVisible(self.login_button)
            bar = scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        elif 'error' in data:
            self.awaiting_ssh_response = False
            self.ssh_prompt_container.setVisible(False)
            self.ssh_response_input.clear()
            self.login_button.setText('Login')
            self.login_button.setEnabled(True)
            status_label.setText(data['error'])
            status_label.setVisible(True)
        elif 'status' in data:
            self.remote_base_dir = data['remote_base_dir']
            QgsExpressionContextUtils.setProjectVariable(self.project, 'remote_base_dir', self.remote_base_dir)
            self.remote_dir = data['remote_dir']
            self.awaiting_ssh_response = False
            self.ssh_prompt_container.setVisible(False)
            self.ssh_response_input.clear()
            self.login_button.setVisible(False)
            status_label.setVisible(False)

            if data.get('connected'): # logged in to add or reload remote TIFFs
                self.remote_container.setVisible(False)
                on_connected = getattr(self, 'hpc_on_connected', None)
                self.hpc_on_connected = None

                if on_connected:
                    QTimer.singleShot(0, on_connected)
            else:
                self.labeling_section.setVisible(True)

            self._call_remoteraster('host_connected') # RemoteRaster connects through this login if it's waiting to, e.g. for this project's remote TIFFs

    def _browse_for_base_dir(self):
        """Lets the user pick the base directory in RemoteRaster's remote file browser, in GeoLABEL's colors, and puts it in the prompt's field, to submit or edit."""

        remoteraster = self._remoteraster()

        if remoteraster is None:
            return

        hint = (f'GeoLABEL makes the project folder, geolabel_{self.project.baseName()}, in it. Double-click a folder to open it, then choose it '
                '(or select a folder in it). New folder makes one in the folder shown.')

        try: # opens at the typed folder, or its nearest parent that exists
            folder = remoteraster.browse_for_folder(self.panel, self.ssh_response_input.text().strip(), 'Choose the base directory', hint, BROWSER_STYLES)
        except Exception as e:
            status_label = getattr(self, 'ssh_status_label', self.hpc_status_label)
            status_label.setText(f'The remote file browser could not open: {e}')
            status_label.setVisible(True)
            return

        if folder and self.awaiting_remote_base_dir and not self.is_unloaded: # not if the login was cancelled meanwhile
            self.ssh_response_input.setText(folder)
            self.ssh_response_input.setFocus()

    def _zoom_to_first_tiff(self):
        layers = self.project.mapLayers()

        for layer in layers.values():
            if _is_site_tiff(layer) and layer.isValid():
                canvas = self.interface.mapCanvas()
                canvas.setExtent(layer.extent())
                canvas.refresh()
                break

    def _zoom_to_tiff_layers(self, tiff_layers):
        """Zooms the map to the combined footprint of TIFF layers (not their tile layers, whose extent is the whole world)."""

        canvas = self.interface.mapCanvas()
        extent = QgsRectangle()
        extent.setMinimal()

        for layer in tiff_layers:
            if layer is not None and layer.isValid():
                extent.combineExtentWith(canvas.mapSettings().layerExtentToOutputExtent(layer, layer.extent()))

        if not extent.isEmpty():
            canvas.setExtent(extent)
            canvas.refresh()

    def _start_labeling(self):
        self.start_labeling_button.setVisible(False)

        if self.mode == 'Local':
            self._calculate_statistics() # calculates the statistics of the TIFFs for each site
            self._start_server('backend')
            self._run_setup()
        elif self.mode == 'Docker':
            self._calculate_statistics() # calculates the statistics of the tiffs for each site
            self._start_docker_container()
            self._run_setup()
        elif self.mode == 'Remote':
            self._run_setup()

        self.progress_label.setVisible(True)
        self.labeling_instructions_label.setVisible(True)
        self.patch_table_container.setVisible(True)
        self.classify_button.setVisible(True)
        self.advance_shortcut.setEnabled(True)
        self._get_batch() # loads the first batch of patches to label

    def _calculate_statistics(self):
        if not self.statistics:
            self.progress_label.setText('Calculating statistics...')
            self.progress_label.setVisible(True)
            QApplication.processEvents()
            tiffs = [{'path': self._raster_path(tiff_source), 'modality': tiff_data['modality'], 'selected_bands': tiff_data['selected_bands']}
                     for site in self.metadata for tiff_source, tiff_data in self.metadata[site]['tiffs'].items()]
            statistics = self._run_raster_op('compute_statistics', {'tiffs': tiffs}, progress_bar=self.progress_bar if self.labeling_section.isVisible() else self.setup_progress_bar)

            if statistics is None:
                return False

            self.statistics = statistics
            QgsMessageLog.logMessage(f'Statistics calculated: {self.statistics}', 'GeoLABEL', Qgis.Info)
            QApplication.processEvents()
            QgsExpressionContextUtils.setProjectVariable(self.project, 'statistics', json.dumps(self.statistics))

            with open(os.path.join(self.project_folder, 'statistics.json'), 'w') as f:
                json.dump(self.statistics, f, indent=4)

            self.progress_label.setVisible(False)

        return True

    def _write_metadata_json(self):
        self._save_metadata()

        metadata = json.loads(QgsExpressionContextUtils.projectScope(self.project).variable('metadata'))

        with open(os.path.join(self.project_folder, 'metadata.json'), 'w') as f:
            json.dump(metadata, f, indent=4)

    def _start_server(self, server_type):
        if server_type != 'ssh': # a running SSH gateway may hold the HPC session that streams remote TIFFs, so it is reused
            server.stop_server(server_type)

        self._write_metadata_json()

        use_setup_ui = not self.labeling_section.isVisible()
        status_label = self.setup_status_label if use_setup_ui else self.progress_label
        progress_bar = self.setup_progress_bar if use_setup_ui else self.progress_bar
        label = 'SSH gateway' if server_type == 'ssh' else 'backend'
        status_label.setText(f'Starting the {label}...')
        status_label.setVisible(True)
        QApplication.processEvents()

        ready, status_msg = server.get_venv_status(server_type)

        if not ready:
            self.progress_label.setVisible(False)
            self.setup_status_label.setVisible(False)
            progress_bar.setVisible(True)
            progress_bar.setValue(0)
            QApplication.processEvents()
            scroll_bar = self.panel.widget().verticalScrollBar()
            scroll_bar.setValue(scroll_bar.maximum())

            def on_progress(percent, message):
                percent = int(percent)
                progress_bar.setFormat(f'{message} ({percent}%)')
                progress_bar.setValue(percent)
                QApplication.processEvents()

            ok, msg = server.create_venv_and_install(server_type, progress_callback=on_progress)
            progress_bar.setVisible(False)

            if not ok:
                status_label.setText(f'{server_type} install failed: {msg}')
                status_label.setVisible(True)
                QgsMessageLog.logMessage(msg, 'GeoLABEL', Qgis.Critical)
                return False

        env, hosting = {'GEOLABEL_TOKEN': self.server_token}, None

        if server_type == 'ssh':
            remoteraster = self._remoteraster()

            if remoteraster is not None and not server.is_server_running('ssh'): # RemoteRaster's gateway is mounted in this one, sharing its connection
                hosting = remoteraster.prepare_hosting(self.remoteraster_token)
                env.update(hosting or {})

        ok, msg = server.start_server(server_type, env=env)

        if ok and hosting:
            url = f'http://127.0.0.1:{server.SERVERS["ssh"]["port"]}/remoteraster'
            self._remoteraster().use_hosted_gateway(url)
            self.remoteraster_hosting = (url, hosting['REMOTERASTER_TOKEN'], hosting['REMOTERASTER_TILE_PORT'])
            self.hosting_timer.start()

        if not ok:
            status_label.setText(f'{server_type} server failed: {msg}')
            status_label.setVisible(True)
            QgsMessageLog.logMessage(msg, 'GeoLABEL', Qgis.Critical)

            return False

        status_label.setVisible(False)
        QgsMessageLog.logMessage(msg, 'GeoLABEL', Qgis.Info)

        if not use_setup_ui:
            self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')

        return True

    def _server_headers(self):
        """The header with this session's token, which GeoLABEL's own servers require (see request_check.py)."""

        return {SERVER_TOKEN_HEADER: self.server_token}

    def _check_local_server_running(self):
        try:
            response = requests.get('http://127.0.0.1:8000/', timeout=2)
            return response.ok
        except Exception:
            return False

    def _check_docker_running(self, retry=True):
        if not self.docker_path:
            return False, 'Install <a href="https://docs.docker.com/desktop/">Docker</a>.'

        try:
            result = subprocess.run([self.docker_path, 'ps'], capture_output=True, text=True, timeout=15, env=self._docker_env())
        except Exception as e:
            return False, f'{type(e).__name__}: {e}'

        if result.returncode == 0:
            return True, ''
        elif not retry:
            return False, result.stderr.strip() or result.stdout.strip()

        if sys.platform == 'darwin':
            subprocess.run(['open', '-a', 'Docker'])
        elif sys.platform == 'win32':
            subprocess.Popen([os.path.expandvars(r'%ProgramFiles%\Docker\Docker\Docker Desktop.exe')], close_fds=True)
        else:
            QgsMessageLog.logMessage('Docker is not running. Start Docker and try again.', 'GeoLABEL', Qgis.Warning)

        time.sleep(1)
        QApplication.processEvents()

        return self._check_docker_running(retry=False)

    def _docker_env(self):
        env = os.environ.copy()
        candidates = []
        candidates.append(os.path.dirname(os.path.abspath(self.docker_path)))

        if sys.platform == 'darwin':
            candidates.append('/Applications/Docker.app/Contents/Resources/bin')
        elif sys.platform == 'win32':
            candidates.extend([os.path.expandvars(r'%ProgramFiles%\Docker\Docker\resources\bin'),
                               os.path.expandvars(r'%ProgramFiles%\Docker\Docker\resources')])
        else:
            # Linux: docker usually already on PATH; Desktop / rootless extras if present
            candidates.extend([os.path.expanduser('~/.docker/bin'), '/usr/bin'])

        path = env.get('PATH', '')
        env['PATH'] = os.pathsep.join([c for c in candidates if c and os.path.isdir(c)] + ([path] if path else []))

        return env

    def _start_docker_container(self):
        self._stop_geolabel_container()
        self._save_metadata()

        metadata = json.loads(QgsExpressionContextUtils.projectScope(self.project).variable('metadata'))

        with open(os.path.join(self.project_folder, 'metadata.json'), 'w') as f:
            json.dump(metadata, f, indent=4)

        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        docker_build_command = [self.docker_path, 'build', '-f', os.path.join(plugin_dir, 'Dockerfile'), '-t', 'geolabel', plugin_dir]
        self.progress_label.setText('Building the Docker image...')
        self.progress_label.setVisible(True)
        QApplication.processEvents()
        result = subprocess.run(docker_build_command, capture_output=True, text=True, check=False, env=self._docker_env())
        QgsMessageLog.logMessage(f'Docker image built: {result.stderr.strip()}', 'GeoLABEL')
        volumes = set([self.project_folder])

        for site in self.metadata:
            for tiff_source in self.metadata[site]['tiffs']:
                volumes.add(os.path.dirname(tiff_source))

        # Published on this computer only (127.0.0.1), not on its network; the token comes from the environment, not the command, which any
        # user of this computer can see
        docker_run_command = [self.docker_path, 'run', '-d', '--name', 'geolabel', '-p', '127.0.0.1:8000:8000', '-e', 'GEOLABEL_TOKEN']

        for volume in volumes:
            docker_run_command.extend(['-v', f'{volume}:{volume}'])

        docker_run_command.append('geolabel')

        result = subprocess.run(docker_run_command, capture_output=True, text=True, check=True, env={**self._docker_env(), 'GEOLABEL_TOKEN': self.server_token})
        QgsMessageLog.logMessage(f'Docker container started with ID {result.stdout.strip()}', 'GeoLABEL', Qgis.Info)
        online = False

        while not online:
            try:
                response = requests.get('http://localhost:8000/')

                if response.ok:
                    online = True
                    self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')
                    QgsMessageLog.logMessage('Docker server online', 'GeoLABEL', Qgis.Info)
            except Exception:
                self.progress_label.setText('Starting the Docker container...')
                time.sleep(1)

            QApplication.processEvents()

    def _run_setup(self):
        if self.mode == 'Remote':
            metadata_path = f'{self.remote_dir}/metadata.json'
            patch_paths = {site: f'{self.remote_dir}/data/{site}/{site}_patches.geojson' for site in self.metadata}
        else:
            metadata_path = os.path.join(self.project_folder, 'metadata.json')
            patch_paths = {site: os.path.join(self.project_folder, site, f'{site}_patches.geojson') for site in self.metadata}

        post_dict = {'metadata_path': metadata_path,
                        'patch_paths': patch_paths,
                        'statistics': self.statistics}

        if hasattr(self, 'modality_performance'):
            post_dict['modality_performance'] = self.modality_performance

        requests.post('http://localhost:8000/setup', json=post_dict, headers=self._server_headers())

    def _stop_geolabel_container(self):
        docker_running, error = self._check_docker_running()

        if not docker_running:
            raise RuntimeError(error)

        docker_check_container_running = [self.docker_path, 'ps', '-aq', '-f', 'name=geolabel'] # checks if any docker containers with 'geolabel' in their name are currently running
        result = subprocess.run(docker_check_container_running, capture_output=True, text=True, check=True)

        if result.stdout.strip(): # if there is any output, it means there are running containers with 'geolabel' in their name
            QgsMessageLog.logMessage('Stopping GeoLABEL Docker container', 'GeoLABEL', Qgis.Info)
            docker_command = [self.docker_path, 'rm', '-f', 'geolabel'] 
            subprocess.run(docker_command, capture_output=True, text=True, check=True)

    def _get_batch(self):
        if not self.current_batch_patch_ids:
            unlabeled_patch_ids = [pid for pid, label in self.patch_labels.items() if label == -1]
            post_dict = {'active_learning_strategy': self.active_learning_strategy,
                         'unlabeled_patch_ids': unlabeled_patch_ids,
                         'metadata_path': os.path.join(self.project_folder, 'metadata.json'),
                         'patch_paths': {site: os.path.join(self.project_folder, site, f'{site}_patches.geojson') for site in self.metadata},
                         'statistics': self.statistics}

            if self.active_learning_strategy in ['Heuristic', 'MultimodAL']:
                unlabeled_patch_ranks = [self.site_patch_layers[self._get_site_for_patch(patch_id)].getFeature(self.patch_id_to_fid[patch_id])['rank'] for patch_id in unlabeled_patch_ids]
                post_dict['unlabeled_patch_ranks'] = unlabeled_patch_ranks

            self.advance_label.setVisible(False)
            response = requests.post('http://localhost:8000/get_batch', json=post_dict, headers=self._server_headers(), stream=True)

            for line in response.iter_lines():
                if line:
                    data = json.loads(line.decode('utf-8'))

                    if 'progress' in data:
                        self.progress_bar.setFormat('Generating batch: %p%')
                        self.progress_bar.setValue(data['progress'])
                        self.progress_bar.setVisible(True)
                        QApplication.processEvents()
                    elif 'batch_patch_ids' in data:
                        self.current_batch_patch_ids = data['batch_patch_ids']
                        self.current_idx_in_batch = 0
                        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch_patch_ids', json.dumps(self.current_batch_patch_ids)) # saves the current batch of patches to the project settings to preserve state across sessions
                        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_idx_in_batch', self.current_idx_in_batch) # saves the current index in batch to the project settings to preserve state across sessions
        else:
            self.current_idx_in_batch = next((i for i, pid in enumerate(self.current_batch_patch_ids) if self.patch_labels[pid] == -1), None)

            if self.current_idx_in_batch is None:
                self.current_batch_patch_ids = []
                QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch_patch_ids', json.dumps(self.current_batch_patch_ids))
                QgsExpressionContextUtils.setProjectVariable(self.project, 'current_idx_in_batch', 0)
                self._get_batch() # gets a fresh batch of unlabeled patches

                return

        QgsMessageLog.logMessage(f'Current batch patch IDs: {self.current_batch_patch_ids}', 'GeoLABEL', Qgis.Info)
        self.progress_bar.setVisible(False)
        self._focus_patch(self.current_batch_patch_ids[self.current_idx_in_batch])  # Focus on the first patch in the batch

    def _get_site_for_patch(self, patch_id):
        for site in self.metadata:
            if patch_id in self.site_patch_ids[site]:
                return site

    def _on_patch_label_changed(self, item):
        text = item.text().strip() # retrieves the input text from the item

        if text not in ['-1', '0', '1']: # if the input is not a valid label value
            last_valid = item.data(Qt.ItemDataRole.UserRole) # retrieves the last valid value input by the user
            self.patch_table.blockSignals(True)  # blocks signals to prevent infinite loop when reverting to last valid value
            item.setText(str(last_valid) if last_valid is not None else '-1') # reverts to last valid value or default to '-1' for unlabeled
            self.patch_table.blockSignals(False)  # unblocks signals after reverting
            return

        patch_id = int(self.patch_table.item(item.row(), 0).text())
        QgsMessageLog.logMessage(f'Labeled patch ID {patch_id} as {text}', 'GeoLABEL', Qgis.Info)
        label_value = int(item.text()) # converts the input text to an integer label value
        self._set_patch_row_color(item.row(), label_value)  # updates the row color based on the label value (green for detection, red for empty, default for unlabeled)

        if self.patch_labels[patch_id] == -1 and patch_id not in self.current_batch_patch_ids and self.current_batch_patch_ids: # if the patch was unlabeled and is not in the current batch and the current batch is not empty
            self.current_batch_patch_ids.pop() # removes the last patch from the current batch
            self.current_batch_patch_ids.insert(self.current_idx_in_batch, patch_id) # inserts the patch at the current index in the batch

        self.patch_labels[patch_id] = label_value # updates the patch label in the dictionary
        QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_labels', json.dumps(self.patch_labels))
        self.patch_table.blockSignals(True)
        item.setData(Qt.ItemDataRole.UserRole, label_value) # stores the last valid value in UserRole data
        self.patch_table.blockSignals(False)
        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()}/{self.num_patches}')
        site = self._get_site_for_patch(patch_id) # retrieves the site for the patch
        fid = self.patch_id_to_fid[patch_id] # retrieves the feature ID for the patch
        self.site_patch_layers[site].startEditing() # starts editing the site GeoJSON layer
        self.site_patch_layers[site].changeAttributeValue(fid, 1, label_value)  # updates the 'label' field (index 1) of the corresponding feature in the site GeoJSON
        self.site_patch_layers[site].commitChanges()
        self.site_patch_layers[site].triggerRepaint()
        self.project.write() # saves the project to disk
        QgsMessageLog.logMessage(f'Batch IDs: {self.current_batch_patch_ids}', 'GeoLABEL', Qgis.Info)

        if label_value == 1:
            self._show_segmentation_container(patch_id)

        self._update_advance_label()

    def _show_segmentation_container(self, patch_id):
        site = self._get_site_for_patch(patch_id)
        self.segmentation_container.setVisible(True)
        self.current_segmentation_patch_id = patch_id
        self.segmentation_label.setText(f'Segment detection in patch {patch_id} from')
        site_modalities = sorted({tiff_data['modality'] for tiff_data in self.metadata[site]['tiffs'].values()})
        self.segmentation_modality_dropdown.blockSignals(True)
        self.segmentation_modality_dropdown.clear()
        self.segmentation_modality_dropdown.addItem('Select...')
        self.segmentation_modality_dropdown.addItems(site_modalities)
        self.segmentation_modality_dropdown.blockSignals(False)
        self.segmentation_prompt_point = None
        self._activate_segmentation_prompt_tool()
        self._update_advance_label()

    def _on_segmentation_modality_changed(self, text):
        patch_has_valid_domain_knowledge_modality_pixels = False

        if not self.segmentation_prompt_point and self.domain_knowledge_yes.isChecked():
            site = self._get_site_for_patch(self.current_segmentation_patch_id)
            patch_extent = self.site_patch_layers[site].getFeature(self.patch_id_to_fid[self.current_segmentation_patch_id]).geometry().boundingBox()
            domain_knowledge_modality_tiff_source = next(tiff_source for tiff_source, data in self.metadata[site]['tiffs'].items() if data['modality'] == self.domain_knowledge_modality_dropdown.currentText())
            band = self.metadata[site]['tiffs'][domain_knowledge_modality_tiff_source]['selected_bands'][0]

            with self._gdal_env(), rasterio.open(self._readable_source(site, domain_knowledge_modality_tiff_source)) as tiff:
                window = from_bounds(patch_extent.xMinimum(), patch_extent.yMinimum(), patch_extent.xMaximum(), patch_extent.yMaximum(), tiff.transform).intersection(Window(0, 0, tiff.width, tiff.height)).round_offsets().round_lengths()
                patch_has_valid_domain_knowledge_modality_pixels = bool(tiff.read(band, window=window, masked=True).count() > 0)

        self.segment_button.setEnabled(text != 'Select...' and (self.segmentation_prompt_point is not None or (self.domain_knowledge_yes.isChecked() and patch_has_valid_domain_knowledge_modality_pixels)))

    def _advance_to_next_patch(self):
        self.segmentation_container.setVisible(False)
        self.advance_label.setVisible(False)
        self.current_segmentation_patch_id = None
        self.segmentation_prompt_point = None
        self._deactivate_segmentation_prompt_tool()
        self.current_idx_in_batch = next((i for i, pid in enumerate(self.current_batch_patch_ids) if self.patch_labels[pid] == -1), None) # finds the index of the next unlabeled patch in the batch

        if self.current_idx_in_batch is not None: # if there is an unlabeled patch in the batch
            self._focus_patch(self.current_batch_patch_ids[self.current_idx_in_batch])
        elif self.current_batch_patch_ids:
            if self.active_learning_strategy in ['Uncertainty', 'Certainty', 'MultimodAL']:
                self.advance_label.setVisible(False)
                response = requests.post('http://localhost:8000/train',
                                         json={'patch_labels': self.patch_labels,
                                               'current_batch_patch_ids': self.current_batch_patch_ids},
                                         headers=self._server_headers(),
                                         stream=True)

                for line in response.iter_lines():
                    if line:
                        data = json.loads(line.decode('utf-8'))

                        if 'modality_performance' in data:
                            self.modality_performance = data['modality_performance']
                            QgsExpressionContextUtils.setProjectVariable(self.project, 'modality_performance', json.dumps(self.modality_performance)) # saves the modality performance to the project settings to preserve state across sessions
                            QgsMessageLog.logMessage(f'Modality weights: {data["modality_weights"]}', 'GeoLABEL', Qgis.Info)
                            self.progress_bar.setFormat('Training model: %p%')
                            self.progress_bar.setValue(0)
                            self.progress_bar.setVisible(True)
                            QApplication.processEvents()
                        elif 'epoch' in data:
                            total = data['num_epochs'] * data['num_batches']
                            progress = data['epoch'] * data['num_batches'] + data['batch']
                            self.progress_bar.setValue(round(progress / total * 100))
                            QApplication.processEvents()
                        elif 'status' in data:
                            QgsMessageLog.logMessage(data['status'], 'GeoLABEL', Qgis.Info)

            self.current_batch += 1
            QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch', self.current_batch) # saves the current batch number to the project settings to preserve state across sessions
            self.current_idx_in_batch = 0
            self.current_batch_patch_ids = []
            self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')

            if self.current_batch < self.num_batches:
                self._get_batch()  # load the next batch of patches to label

        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch_patch_ids', json.dumps(self.current_batch_patch_ids)) # saves the current batch of patches to the project settings to preserve state across sessions
        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_idx_in_batch', self.current_idx_in_batch) # saves the current index in batch to the project settings to preserve state across sessions

    def _set_patch_row_color(self, row, label_value):
        if label_value == 1:
            bg = QColor(200, 255, 200)   # light green
        elif label_value == 0:
            bg = light_red   # light red
        else:
            bg = QColor(255, 255, 255)   # unlabeled/default

        was_blocked = self.patch_table.signalsBlocked()
        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when updating the background color
        self.patch_table.item(row, 0).setBackground(bg)  # Update the background color of the first column (patch_id) of the row
        self.patch_table.item(row, 1).setBackground(bg)  # Update the background color of the second column (label) of the row
        self.patch_table.blockSignals(was_blocked)

    def _on_patch_cell_clicked(self, item):
        self._focus_patch(int(self.patch_table.item(item.row(), 0).text()))

    def _on_focus_patch_tool_toggled(self, checked):
        canvas = self.interface.mapCanvas()
        if not checked:
            if getattr(self, 'patch_focus_tool', None) and canvas.mapTool() == self.patch_focus_tool:
                canvas.setMapTool(QgsMapToolPan(canvas))
            return
        self._deactivate_segmentation_prompt_tool()
        self.patch_focus_tool = _PatchFocusTool(canvas, self._on_patch_feature_identified)
        # Identify against all site patch layers (or setLayer for the active site)
        layers = [l for l in self.site_patch_layers.values() if l is not None]
        if not layers:
            self.focus_patch_button.setChecked(False)
            return
        self.patch_focus_tool.setLayer(layers[0])  # or cycle / use active site
        # For multiple sites, prefer QgsMapToolIdentify and pick VectorLayer results
        canvas.setMapTool(self.patch_focus_tool)

    def _on_patch_feature_identified(self, feature):
        self._focus_patch(int(feature['patch_id']))

    def _focus_patch(self, patch_id):
        previous_focused_patch_id = QgsExpressionContextUtils.projectScope(self.project).variable('focused_patch_id')

        if previous_focused_patch_id is not None and int(previous_focused_patch_id) != patch_id:
            self._remove_highlight(int(previous_focused_patch_id))

        QgsMessageLog.logMessage(f'Focusing on patch ID: {patch_id}', 'GeoLABEL', Qgis.Info)

        site = self._get_site_for_patch(patch_id)
        feature = self.site_patch_layers[site].getFeature(self.patch_id_to_fid[patch_id]) # retrieves the feature for the patch ID from the corresponding site patch layer using the mapping of patch_id to feature ID
        canvas = self.interface.mapCanvas()
        extent = feature.geometry().boundingBox()
        extent.scale(1.5) # adds some padding around the patch when zooming
        canvas.setExtent(extent)
        canvas.refresh()
        row = self.patch_ids.index(patch_id)
        label_cell = self.patch_table.item(row, 1)  # Select the label cell (column 1)
        self.patch_table.setCurrentItem(label_cell)  # Set focus to the label cell
        self.patch_table.scrollToItem(self.patch_table.item(row, 0))
        self.patch_table.editItem(label_cell)  # Open the cell for editing
        QTimer.singleShot(0, self._select_editor)
        was_blocked = self.patch_table.signalsBlocked()
        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when updating the background color
        self.patch_table.item(patch_id, 0).setBackground(light_blue)  # Update the background color of the first column (patch_id) of the row
        self.patch_table.item(patch_id, 1).setBackground(light_blue)  # Update the background color of the second column (label) of the row
        self.patch_table.blockSignals(was_blocked)
        QgsExpressionContextUtils.setProjectVariable(self.project, 'focused_patch_id', feature['patch_id']) # sets the focused patch ID variable for the data-defined renderer
        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')
        self.site_patch_layers[site].triggerRepaint()

        if self.patch_labels[patch_id] == 1:
            self._show_segmentation_container(patch_id)
        else:
            self._update_advance_label()

    def _select_editor(self):
        editor = self.patch_table.viewport().findChild(QLineEdit)

        if editor:
            editor.selectAll()

    def _activate_segmentation_prompt_tool(self):
        self.focus_patch_button.blockSignals(True)
        self.focus_patch_button.setChecked(False)
        self.focus_patch_button.blockSignals(False)
        canvas = self.interface.mapCanvas()
        self.segmentation_prompt_tool = _SegmentationPromptTool(canvas, self._on_segmentation_prompt_clicked)
        canvas.setMapTool(self.segmentation_prompt_tool)
        self.segment_button.setEnabled(False)
        QgsMessageLog.logMessage('Click the object on the map to set the SAM prompt', 'GeoLABEL', Qgis.Info)

    def _deactivate_segmentation_prompt_tool(self):
        canvas = self.interface.mapCanvas()

        if getattr(self, 'segmentation_prompt_tool', None) and canvas.mapTool() == self.segmentation_prompt_tool:
            canvas.setMapTool(QgsMapToolPan(canvas))

    def _on_segmentation_prompt_clicked(self, map_point):
        self.segmentation_prompt_point = map_point
        modality = self.segmentation_modality_dropdown.currentText()
        self.segment_button.setEnabled(modality != 'Select...')
        QgsMessageLog.logMessage(f'Segmentation prompt set at ({map_point.x():.2f}, {map_point.y():.2f})', 'GeoLABEL', Qgis.Info)

    def _rgb_to_base64_png(self, rgb):
        rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
        h, w, _ = rgb.shape
        qimg = QImage(rgb.tobytes(), w, h, 3 * w, QImage.Format.Format_RGB888)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        qimg.save(buf, 'PNG')

        return base64.b64encode(bytes(buf.data())).decode('ascii')

    def _create_segmentation_layer(self, site, features):
        """Write segmentations GeoJSON from a memory layer that already has features."""
        site_folder = os.path.join(self.project_folder, site)
        os.makedirs(site_folder, exist_ok=True)
        segmentation_geojson_path = os.path.join(site_folder, f'{site}_segmentations.geojson')
        segmentation_layer_name = f'{site}_segmentations'
        group = self.root.findGroup(site)
        existing = self.site_segmentation_layers.get(site)

        if existing is not None and existing.isValid():
            existing.startEditing()
            existing.deleteFeatures(existing.allFeatureIds())

            if not existing.addFeatures(features):
                existing.rollBack()
                QgsMessageLog.logMessage('Failed to add segmentation features', 'GeoLABEL', Qgis.Critical)
                return

            if not existing.commitChanges():
                QgsMessageLog.logMessage(
                    f'Segmentation save failed: {existing.commitErrors()}', 'GeoLABEL', Qgis.Critical
                )
                return
            existing.triggerRepaint()
            return

        crs = self.site_patch_layers[site].crs().authid()
        mem = QgsVectorLayer(f'Polygon?crs={crs}', segmentation_layer_name, 'memory')
        provider = mem.dataProvider()
        provider.addAttributes([
            QgsField('patch_id', QMetaType.Type.Int),
            QgsField('modality', QMetaType.Type.QString),
            QgsField('score', QMetaType.Type.Double),
        ])
        mem.updateFields()
        provider.addFeatures(features)

        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = 'GeoJSON'
        opts.fileEncoding = 'UTF-8'
        err = QgsVectorFileWriter.writeAsVectorFormatV3(
            mem, segmentation_geojson_path, QgsCoordinateTransformContext(), opts
        )
        if err[0] != QgsVectorFileWriter.NoError:
            QgsMessageLog.logMessage(f'Segmentation write failed: {err}', 'GeoLABEL', Qgis.Info)
            return

        layer = QgsVectorLayer(
            f'{segmentation_geojson_path}|geometrytype=Polygon',
            segmentation_layer_name,
            'ogr',
        )
        self.project.addMapLayer(layer, False)
        group.insertLayer(0, layer)
        self.site_segmentation_layers[site] = layer
        layer.triggerRepaint()

    def _on_segment_clicked(self):
        site = self._get_site_for_patch(self.current_segmentation_patch_id)
        tiff_source = next(source for source, data in self.metadata[site]['tiffs'].items() if data['modality'] == self.segmentation_modality_dropdown.currentText())
        bands = self.metadata[site]['tiffs'][tiff_source]['selected_bands']
        feature = self.site_patch_layers[site].getFeature(self.patch_id_to_fid[self.current_segmentation_patch_id])
        patch_extent = feature.geometry().boundingBox()

        with self._gdal_env(), rasterio.open(self._readable_source(site, tiff_source)) as tiff:
            window = from_bounds(patch_extent.xMinimum() - float(self.patch_size), patch_extent.yMinimum() - float(self.patch_size), patch_extent.xMaximum() + float(self.patch_size), patch_extent.yMaximum() + float(self.patch_size), tiff.transform).intersection(Window(0, 0, tiff.width, tiff.height)).round_offsets().round_lengths()
            data = tiff.read(bands, window=window, masked=True)
            transform = tiff.window_transform(window)

        if data.shape[0] == 1:
            band = data[0].astype(np.float32)
            band_min = float(band.min())
            band_max = float(band.max())
            valid = ~np.ma.getmaskarray(band)
            normalized = np.zeros_like(band, dtype=np.float32)
            normalized[valid] = (band.data[valid] - band_min) / (band_max - band_min) * 255
            gray = np.ascontiguousarray(normalized, dtype=np.uint8)
            h, w = gray.shape
            qimg = QImage(gray.data, w, h, w, QImage.Format.Format_Grayscale8).copy()
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            qimg.save(buf, 'PNG')
            image_base64 = base64.b64encode(bytes(buf.data())).decode('ascii')
        else:
            rgb = np.transpose(data.filled(0), (1, 2, 0)).astype(np.float32)

            for i in range(3):
                channel = rgb[..., i]
                channel_min = float(np.min(channel))
                channel_max = float(np.max(channel))

                if channel_max > channel_min:
                    rgb[..., i] = (channel - channel_min) / (channel_max - channel_min) * 255
                else:
                    rgb[..., i] = 0

            image_base64 = self._rgb_to_base64_png(rgb)

        if not self.segmentation_prompt_point:
            domain_knowledge_modality_tiff_source = next(tiff_source for tiff_source, data in self.metadata[site]['tiffs'].items() if data['modality'] == self.domain_knowledge_modality_dropdown.currentText())
            band = self.metadata[site]['tiffs'][domain_knowledge_modality_tiff_source]['selected_bands'][0]

            with self._gdal_env(), rasterio.open(self._readable_source(site, domain_knowledge_modality_tiff_source)) as tiff:
                window = from_bounds(patch_extent.xMinimum(), patch_extent.yMinimum(), patch_extent.xMaximum(), patch_extent.yMaximum(), tiff.transform).intersection(Window(0, 0, tiff.width, tiff.height)).round_offsets().round_lengths()
                patch_domain_knowledge_modality_data = tiff.read(band, window=window, masked=True)
                pixel = int(np.ma.argmax(patch_domain_knowledge_modality_data) if self.domain_knowledge_direction_dropdown.currentText() == 'high' else np.ma.argmin(patch_domain_knowledge_modality_data))
                row, col = np.unravel_index(pixel, patch_domain_knowledge_modality_data.shape)
                x, y = rasterio.transform.xy(tiff.window_transform(window), row, col, offset='center')
                self.segmentation_prompt_point = QgsPointXY(x, y)

        row, col = rasterio.transform.rowcol(transform, self.segmentation_prompt_point.x(), self.segmentation_prompt_point.y())
        point = [float(col), float(row)]
        QgsMessageLog.logMessage(f'Point: {point}', 'GeoLABEL', Qgis.Info)
        response = requests.post('http://localhost:8000/segment',
                                 json={'image': image_base64, 'point': point},
                                 headers=self._server_headers(),
                                 timeout=120)

        if not response.ok:
            QgsMessageLog.logMessage(f'/segment {response.status_code}: {response.text}', 'GeoLABEL', Qgis.Critical)

        response.raise_for_status()
        result = response.json()
        polygon = result['polygon']
        score = float(result['score'])
        rings = []
        for ring in polygon['coordinates']:
            rings.append([
                QgsPointXY(*rasterio.transform.xy(transform, row, col))
                for col, row in ring
            ])
        geom = QgsGeometry.fromPolygonXY(rings).simplify(max(abs(transform.a), abs(transform.e)))
        QgsMessageLog.logMessage(
    f'geom empty={geom.isEmpty()} valid={geom.isGeosValid()} '
            f'wkb={geom.wkbType()} bbox={geom.boundingBox().toString()}', 'GeoLABEL', Qgis.Info)
        modality = self.segmentation_modality_dropdown.currentText()

        fields = QgsFields()
        fields.append(QgsField('patch_id', QMetaType.Type.Int))
        fields.append(QgsField('modality', QMetaType.Type.QString))
        fields.append(QgsField('score', QMetaType.Type.Double))
        features = []
        old_layer = self.site_segmentation_layers.get(site)

        if old_layer is not None and old_layer.isValid():
            for old in old_layer.getFeatures():
                if old['patch_id'] == self.current_segmentation_patch_id:
                    continue  # drop previous segmentation(s) for this patch
                f = QgsFeature(fields)
                f.setGeometry(old.geometry())
                f.setAttributes([old['patch_id'], old['modality'], old['score']])
                features.append(f)
        feat = QgsFeature(fields)
        feat.setGeometry(geom)
        feat.setAttributes([self.current_segmentation_patch_id, modality, score])
        features.append(feat)
        self._create_segmentation_layer(site, features)
        QgsMessageLog.logMessage(
            f'Segmented object in patch {self.current_segmentation_patch_id} ({modality}), score={score:.3f}',
            'GeoLABEL',
            Qgis.Info)

    def _create_patch_renderer(self):
        def _outline_symbol(color, level):
            sym = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            sym.setColor(Qt.GlobalColor.transparent)
            symbol_layer = sym.symbolLayer(0)
            symbol_layer.setStrokeColor(color)
            symbol_layer.setStrokeWidth(0.5)
            symbol_layer.setRenderingPass(level)
            symbol_layer.setDataDefinedProperty(symbol_layer.Property.StrokeColor, QgsProperty.fromExpression(f"if(\"patch_id\" = @focused_patch_id, 'magenta', '{QColor(color).name()}')")) # adds data-defined stroke color that checks for focused patch

            return sym

        root_rule = QgsRuleBasedRenderer.Rule(None)

        # Gray patches (drawn first, on bottom)
        gray_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.GlobalColor.gray, 0))
        gray_rule.setFilterExpression('"label" = -1 AND "prediction" IS NULL')
        gray_rule.setLabel('Unlabeled (-1)')
        root_rule.appendChild(gray_rule)

        # Focused unlabeled patch as child of gray (hidden from top-level legend)
        focused_gray_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.GlobalColor.magenta, 1))
        focused_gray_rule.setFilterExpression('"label" = -1 AND "patch_id" = @focused_patch_id')
        focused_gray_rule.setLabel('Focused')
        gray_rule.appendChild(focused_gray_rule)

        # Red patches
        red_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.GlobalColor.red, 1))
        red_rule.setFilterExpression('"label" = 0')
        red_rule.setLabel('Empty (0)')
        root_rule.appendChild(red_rule)

        # Green patches
        green_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.GlobalColor.green, 2))
        green_rule.setFilterExpression('"label" = 1')
        green_rule.setLabel('Detection (1)')
        root_rule.appendChild(green_rule)

        # Predicted empty
        orange_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(QColor('orange'), 0))
        orange_rule.setFilterExpression('"label" = -1 AND "prediction" IS NOT NULL AND "prediction" <= 0.5')
        orange_rule.setLabel('Predicted empty')
        root_rule.appendChild(orange_rule)

        # Predicted detection
        blue_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.GlobalColor.blue, 0))
        blue_rule.setFilterExpression('"label" = -1 AND "prediction" IS NOT NULL AND "prediction" > 0.5')
        blue_rule.setLabel('Predicted detection')
        root_rule.appendChild(blue_rule)

        renderer = QgsRuleBasedRenderer(root_rule)

        return renderer

    def _remove_highlight(self, patch_id):
        QgsMessageLog.logMessage(f'Removing highlight from patch ID: {patch_id}', 'GeoLABEL', Qgis.Info)
        self._set_patch_row_color(patch_id, self.patch_labels[patch_id])

        QgsExpressionContextUtils.removeProjectVariable(self.project, 'focused_patch_id') # removes the focused patch variable to reset the state before focusing on a new patch
        self.site_patch_layers[self._get_site_for_patch(patch_id)].triggerRepaint() # triggers a repaint of the patches layer for the site of the previously focused patch to remove the highlight

    def _classify_all_patches(self):
        self.classify_button.setEnabled(False)
        response = requests.post('http://localhost:8000/classify', json={'patch_labels': self.patch_labels, 'current_batch_patch_ids': self.current_batch_patch_ids}, headers=self._server_headers(), stream=True)

        for line in response.iter_lines():
            if line:
                data = json.loads(line.decode('utf-8'))

                if 'modality_performance' in data:
                    self.modality_performance = data['modality_performance']
                    QgsExpressionContextUtils.setProjectVariable(self.project, 'modality_performance', json.dumps(self.modality_performance)) # saves the modality performance to the project settings to preserve state across sessions
                    QgsMessageLog.logMessage(f'Modality weights: {data["modality_weights"]}', 'GeoLABEL', Qgis.Info)
                    self.advance_label.setVisible(False)
                    self.progress_bar.setFormat('Training model: %p%')
                    self.progress_bar.setValue(0)
                    self.progress_bar.setVisible(True)
                    QApplication.processEvents()
                elif 'epoch' in data:
                    total = data['num_epochs'] * data['num_batches']
                    progress = data['epoch'] * data['num_batches'] + data['batch']
                    self.progress_bar.setValue(round(progress / total * 100))
                    QApplication.processEvents()
                elif 'status' in data:
                    QgsMessageLog.logMessage(data['status'], 'GeoLABEL', Qgis.Info)
                elif 'progress' in data:
                    self.progress_bar.setFormat('Classifying: %p%')
                    self.progress_bar.setValue(data['progress'])
                    QApplication.processEvents()
                elif 'predictions' in data:
                    predictions = {int(k): v for k, v in data['predictions'].items()}

        site_predictions = {}

        for patch_id, probability in predictions.items():
            site = self._get_site_for_patch(patch_id)
            site_predictions.setdefault(site, []).append((patch_id, probability))

        self.progress_bar.setFormat('Saving predictions: %p%')
        done = 0
        total = len(predictions)

        for site, items in site_predictions.items():
            self.site_patch_layers[site].startEditing()

            for patch_id, probability in items:
                fid = self.patch_id_to_fid[patch_id]
                self.site_patch_layers[site].changeAttributeValue(fid, 2, float(probability))
                done += 1
                self.progress_bar.setValue(round(done / total * 100))
                QApplication.processEvents()

            self.site_patch_layers[site].commitChanges()
            self.site_patch_layers[site].triggerRepaint()

        self.progress_bar.setVisible(False)
        self.classify_button.setEnabled(True)
        QgsMessageLog.logMessage(f'Wrote predictions for {len(predictions)} unlabeled patches', 'GeoLABEL', Qgis.Info)

    def _cancel_remote_jobs(self):
        """
        Asks the SSH gateway to cancel this session's Slurm jobs (the labeling backend job, if any, and the tile server job) and close the SSH connection.
        Called whenever the gateway is about to stop (plugin reload, project closed, QGIS quit), not only when there is a backend job: the tile server job runs on its own.
        """

        try:
            result = requests.post('http://localhost:9000/ssh_cancel', json={'job_id': getattr(self, 'job_id', None)}, headers=self._server_headers(), timeout=10).json()
            QgsMessageLog.logMessage(f'Cancelled the remote jobs: {result}', 'GeoLABEL', Qgis.Info)
        except requests.ConnectionError: # the gateway isn't running, so there is nothing to cancel
            pass
        except Exception as e:
            QgsMessageLog.logMessage(f'Could not cancel the remote jobs: {e}', 'GeoLABEL', Qgis.Warning)

        self.job_id = None
        self._call_remoteraster('host_disconnected') # the gateway cancelled RemoteRaster's jobs too, before closing the connection

    def _remoteraster(self):
        """
        The RemoteRaster plugin, if it's installed and loaded and can show GeoLABEL's remote TIFFs (a version with add_rasters); otherwise None.
        GeoLABEL listens for its logins (_on_remote_layers_ready): asked each time, as RemoteRaster may have been reloaded, which forgets listeners.
        """

        plugin = qgis.utils.plugins.get('remoteraster')

        if not hasattr(plugin, 'add_rasters'):
            return None

        if not self.is_unloaded:
            plugin.listen_for_connection(self._on_remote_layers_ready)
            self._keep_remoteraster_hosted(plugin)

        return plugin

    def _keep_remoteraster_hosted(self, plugin):
        """
        While GeoLABEL's gateway hosts RemoteRaster's, makes sure RemoteRaster still uses it: reloading RemoteRaster on its own (e.g. after an
        update) starts it detached, so it would ignore GeoLABEL's login and offer one of its own. Checked whenever GeoLABEL calls RemoteRaster
        (see _remoteraster), and every 2 s (hosting_timer) for a reload while nothing calls it. If GeoLABEL is logged in, RemoteRaster then logs in
        through it, reopening its layers.
        """

        if self.remoteraster_hosting is None or not hasattr(plugin, 'rejoin_hosted_gateway') or not server.is_server_running('ssh'):
            return

        try:
            rejoined = plugin.rejoin_hosted_gateway(*self.remoteraster_hosting)
        except Exception as e:
            QgsMessageLog.logMessage(f'RemoteRaster could not use GeoLABEL\'s gateway again: {e}', 'GeoLABEL', Qgis.Warning)
            return

        if rejoined:
            QgsMessageLog.logMessage('RemoteRaster was reloaded: it uses GeoLABEL\'s gateway again', 'GeoLABEL', Qgis.Info)

            if self._hpc_connected():
                QTimer.singleShot(0, lambda: self._call_remoteraster('host_connected'))

    def _remoteraster_or_raise(self):
        plugin = self._remoteraster()

        if plugin is None:
            raise RuntimeError('the RemoteRaster plugin is not installed or not enabled')

        return plugin

    def _call_remoteraster(self, method):
        """Tells RemoteRaster about GeoLABEL's connection (host_connected, host_disconnected, leave_hosted_gateway); a failure there doesn't stop GeoLABEL."""

        remoteraster = self._remoteraster()

        if remoteraster is None:
            return

        try:
            getattr(remoteraster, method)()
        except Exception as e:
            QgsMessageLog.logMessage(f'RemoteRaster\'s {method} failed: {e}', 'GeoLABEL', Qgis.Warning)

    def _stop_ssh_gateway(self):
        """Stops the SSH gateway; RemoteRaster, if it uses the gateway, goes back to its own first."""

        self.remoteraster_hosting = None # first, so _remoteraster doesn't have RemoteRaster use it again
        self.hosting_timer.stop()
        self._call_remoteraster('leave_hosted_gateway')
        server.stop_server('ssh')

    def _cancel_remote_job_on_quit(self):
        try:
            self._cancel_remote_jobs()
        finally:
            try:
                server.stop_server('backend')
                self._stop_ssh_gateway()
            except Exception:
                pass

    def _on_reset_clicked(self):
        """Reloads the plugin, like the Plugin Reloader's button: unload() cancels the remote jobs and stops the servers, then a fresh instance starts."""

        package = __name__.split('.')[0] # the plugin's folder name, e.g. geolabel
        QTimer.singleShot(0, lambda: qgis.utils.reloadPlugin(package)) # after this click returns: reloading deletes this panel and its button

    def unload(self): # called when the plugin is disabled, reloaded, or uninstalled
        self.is_unloaded = True

        if self.signals_connected:
            self.project.projectSaved.disconnect(self._on_project_saved)
            self.project.readProject.disconnect(self._on_project_loaded)
            self.project.cleared.disconnect(self._on_project_cleared)

        self._on_plugin_reloaded()

        QApplication.instance().aboutToQuit.disconnect(self._cancel_remote_job_on_quit)
        remoteraster = qgis.utils.plugins.get('remoteraster')

        if hasattr(remoteraster, 'stop_listening'): # this instance's handler would otherwise run after it's gone
            remoteraster.stop_listening(self._on_remote_layers_ready)

        if hasattr(self, 'panel') and self.panel:
            self.interface.removeDockWidget(self.panel) # removes the panel from the interface
            self.panel.deleteLater() # deletes the panel widget to free up resources
            self.panel = None

        if hasattr(self, 'icon') and self.icon:
            self.interface.removeToolBarIcon(self.icon) # removes the toolbar icon from the interface
            self.interface.removePluginMenu('&GeoLABEL', self.icon) # removes the menu item from the plugin menu under the "GeoLABEL" submenu
            self.icon.deleteLater() # deletes the icon to free up resources
            self.icon = None

    def _on_plugin_reloaded(self):
        was_open_project = self.is_open_project
        self.is_open_project = False

        if not sip.isdeleted(self.project_label):
            self.project_label.setText('Open an existing QGIS project or save a new one to get started.')
            self.folder_container.setVisible(False) # shows the folder button when a project is loaded
            self.sites_section.setVisible(False)
            self.labeling_section.setVisible(False)

        self.modalities = []

        if self.signals_connected:
            self.project.layersAdded.disconnect(self._on_layer_added)
            self.project.layersWillBeRemoved['QList<QgsMapLayer*>'].disconnect(self._on_layer_removed)
            self.tree_model.rowsInserted.disconnect(self._on_rows_inserted)
            self.tree_model.rowsRemoved.disconnect(self._on_rows_removed)
            self.signals_connected = False

        if hasattr(self, 'metadata') and self.metadata:
            self._save_metadata()

        try:
            self._cancel_remote_jobs()
        finally:
            server.stop_server('backend')
            self._stop_ssh_gateway()

        if was_open_project and self.mode in ['Docker', 'Remote']:
            self._stop_geolabel_container() # ensures any running GeoLABEL docker containers are stopped when the plugin is unloaded to free up system resources

        focused_patch_id = QgsExpressionContextUtils.projectScope(self.project).variable('focused_patch_id')

        if focused_patch_id:
            self._remove_highlight(int(focused_patch_id))

    def _on_project_cleared(self): # called when the project is cleared, a new project is selected, or the project is closed, but the plugin may still be loaded
        self._on_plugin_reloaded()

        # Reset UI elements
        if hasattr(self, 'modality_tags_layout') and not sip.isdeleted(self.modality_tags_layout):
            while self.modality_tags_layout.count():
                item = self.modality_tags_layout.takeAt(0)
                w = item.widget()

                if w:
                    w.deleteLater()

        if hasattr(self, 'site_tables_layout') and not sip.isdeleted(self.site_tables_layout):
            while self.site_tables_layout.count():
                child = self.site_tables_layout.takeAt(0)

                if child.widget():
                    child.widget().deleteLater()

        self.domain_knowledge_yes.setAutoExclusive(False)
        self.domain_knowledge_no.setAutoExclusive(False)
        self.domain_knowledge_yes.setChecked(False)
        self.domain_knowledge_no.setChecked(False)
        self.domain_knowledge_yes.setAutoExclusive(True)
        self.domain_knowledge_no.setAutoExclusive(True)
        self.domain_knowledge_modality_dropdown.setCurrentIndex(0)
        self.domain_knowledge_direction_dropdown.setCurrentIndex(0)
        self.domain_knowledge_heuristic.setVisible(False)

        self.patch_size_input.setText('')
        self.patchify_button.setVisible(True)

        self.active_learning_strategy_dropdown.setCurrentIndex(0)
        self.active_learning_strategy_container.setVisible(False)

        self.mode_dropdown.setCurrentIndex(0)
        self.mode = None

        self.start_labeling_button.setVisible(True)
        self.labeling_instructions_label.setVisible(False)
        self.progress_label.setVisible(False)
        self.progress_bar.setVisible(False)
        self.patch_table_container.setVisible(False)
        self.segmentation_container.setVisible(False)
        self.current_segmentation_patch_id = None
        self.segmentation_prompt_point = None
        self.segmentation_modality_dropdown.blockSignals(True)
        self.segmentation_modality_dropdown.clear()
        self.segmentation_modality_dropdown.addItem('Select...')
        self.segmentation_modality_dropdown.blockSignals(False)
        self.segment_button.setEnabled(False)
        self._deactivate_segmentation_prompt_tool()

        # Remote / SSH UI
        self.awaiting_ssh_response = False
        self.awaiting_remote_base_dir = False
        self.ssh_prompt_container.setVisible(False)
        self.ssh_prompt_label.setText('')
        self.ssh_response_input.clear()
        self.ssh_response_input.setEchoMode(QLineEdit.EchoMode.Normal)

        self.setup_progress_bar.setVisible(False)
        self.setup_progress_bar.setValue(0)
        self.setup_status_label.setVisible(False)
        self.setup_status_label.setText('')

        self.login_button.setText('Login')
        self.login_button.setEnabled(True)
        self.login_button.setVisible(bool(self.remote_host_input.text().strip()))

        self.remote_container.setVisible(False)  # mode reset to Select... already
        self.labeling_section.setVisible(False)
        self.classify_button.setVisible(False)

        self.metadata = {}
        QgsExpressionContextUtils.setProjectVariables(self.project, {})
        self.remote_base_dir = None
        self.remote_dir = None
        self.job_id = None

        # Remote TIFFs belong to the previous project (e.g. "This project has N TIFF(s) on the HPC")
        self.hpc_load_label.setText('')
        self.hpc_load_label.setVisible(False)
        self.zoom_when_remote_ready = False
