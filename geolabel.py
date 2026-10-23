# imports
from . import server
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
    QgsRendererCategory,
    QgsCategorizedSymbolRenderer,
    QgsMessageLog,
    QgsExpressionContextUtils,
    QgsProperty,
    QgsRuleBasedRenderer,
    QgsRasterRange,
    QgsLayerTreeGroup,
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsCoordinateReferenceSystem,
    QgsPointXY
)
from qgis.gui import QgsMapToolIdentifyFeature, QgsMapToolEmitPoint, QgsMapToolPan
from qgis.PyQt.QtCore import Qt, QMetaType, QVariant, QTimer, QEvent, QObject, QBuffer, QIODevice
from qgis.PyQt.QtGui import QIcon, QColor, QFontMetrics, QKeySequence, QImage, QPainter, QPen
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
    QAbstractScrollArea,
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
    QAbstractItemDelegate
)
from rasterio.enums import MaskFlags, Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import bounds, from_bounds, get_data_window, Window
import base64
import json
import math
import numpy as np
import os
import random
import rasterio
import rasterio.features
import rasterio.mask
import requests
import shutil
import subprocess
import sys
import time

try:
    from qgis.PyQt import sip
except ImportError:
    import sip

light_red = QColor(255, 200, 200)
light_blue = QColor(200, 200, 255)
no_sites_text = '🗺️ Create a layer group for each site and add the corresponding TIFF(s).'
roi_prompt = 'Select a site if you want to draw a region of interest'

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
        # self.box_style = """
        #     QGroupBox {
        #         border: none;
        #         font-weight: bold;
        #         background-color: rgba(240, 240, 240, 0.8);
        #         border-radius: 4px;
        #         margin-top: 25px;
        #     }
        #     QGroupBox::title {
        #         subcontrol-origin: margin;
        #         subcontrol-position: top left;
        #         left: 0;
        #         padding: 0;
        #         background-color: transparent;
        #     }
        # """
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
        self._replacing_tiffs = False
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
        container.setStyleSheet('QWidget#geolabelContainer { background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #23cccf, stop: 1 #AFE1AF); }')
        scroll.setWidget(container) # sets the container widget as the main content of the scroll area
        self.panel.setWidget(scroll) # sets the container widget as the main content of the panel
        self.interface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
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

        self.sites_tip_label = QLabel('Drag TIFF(s) into the site group in the Layers panel.')
        self.sites_tip_label.setWordWrap(True)
        self.sites_tip_label.setVisible(False)

        sites_header_layout.addWidget(self.sites_label)
        sites_header_layout.addWidget(self.add_site_button)
        sites_header_layout.addWidget(self.site_input)
        sites_header_layout.addStretch()

        sites_section_layout.addWidget(self.sites_header)
        sites_section_layout.addWidget(self.sites_tip_label)
        self.sites_section.setVisible(False)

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
        ssh_prompt_layout.addWidget(self.ssh_prompt_label)
        ssh_prompt_layout.addWidget(self.ssh_response_input)
        self.ssh_prompt_container.setVisible(False)

        self.login_button = QPushButton('Login')
        self.login_button.setStyleSheet(self.button_style)
        self.login_button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.login_button.setFixedHeight(28)
        self.login_button.clicked.connect(self._on_login_clicked)
        self.login_button.setVisible(False)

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
        remote_container_layout.addStretch()

        mode_layout.addLayout(mode_header_layout)
        mode_layout.addWidget(self.remote_container)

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

        ## PATCH ID & LABELS TABLE ##
        self.patch_table = QTableWidget()
        self.patch_table.setColumnCount(2)
        self.patch_table.setHorizontalHeaderLabels(['Patch ID', 'Label'])
        self.patch_table.verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
        self.patch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents) # resizes the columns to fit their content
        self.patch_table.horizontalHeader().setStretchLastSection(False) # prevents the second column (label) from stretching to fill the remaining space
        self.patch_table.setVisible(False)
        self.patch_table.itemChanged.connect(self._on_patch_label_changed)
        self.patch_table.itemClicked.connect(self._on_patch_cell_clicked)
        self.advance_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Return), self.panel)
        self.advance_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)  # works even when map has focus
        self.advance_shortcut.activated.connect(self._on_enter)
        self.advance_shortcut.setEnabled(False)  # enable only while labeling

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
        labeling_layout.addWidget(self.patch_table)
        labeling_layout.addWidget(self.segmentation_container)
        labeling_layout.addWidget(self.classify_button)

        self.labeling_section.setVisible(False)

        # ADD ALL SECTIONS TO PANEL LAYOUT
        layout.addWidget(self.project_label)
        layout.addWidget(self.folder_container)
        layout.addWidget(self.sites_section)
        layout.addWidget(self.modality_container)
        layout.addWidget(self.sites_box)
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
        current_batch_labels = self.scope.variable('current_batch_labels')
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

                    if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                        if site not in self.metadata:
                            self.metadata[site] = {}

                        if 'tiffs' not in self.metadata[site]:
                            self.metadata[site]['tiffs'] = {}

                        if layer.source() not in self.metadata[site]['tiffs']:
                            self.metadata[site]['tiffs'][layer.source()] = {}

                        self.metadata[site]['tiffs'][layer.source()]['layer'] = layer

                        if 'modality' not in self.metadata[site]['tiffs'][layer.source()]:
                            self.metadata[site]['tiffs'][layer.source()]['modality'] = None

                            for modality in self.modalities:
                                if modality.lower() in layer.source().lower():
                                    self.metadata[site]['tiffs'][layer.source()]['modality'] = modality
                                    break

                        if 'selected_bands' not in self.metadata[site]['tiffs'][layer.source()]:
                            self.metadata[site]['tiffs'][layer.source()]['selected_bands'] = []

                        if 'resolution' not in self.metadata[site]['tiffs'][layer.source()]:
                            self.metadata[site]['tiffs'][layer.source()]['resolution'] = round(layer.rasterUnitsPerPixelX(), 2)

                        if 'nan_value' not in self.metadata[site]['tiffs'][layer.source()]:
                            self.metadata[site]['tiffs'][layer.source()]['nan_value'] = int(layer.dataProvider().sourceNoDataValue(1)) if layer.dataProvider().sourceHasNoDataValue(1) else None

            self.num_sites = len(self.metadata)
            self._update_sites_text()
            self.sites_section.setVisible(True)
            has_empty_group = any(not any(isinstance(layer_node.layer(), QgsRasterLayer) and layer_node.layer().source().lower().endswith(('.tif', '.tiff')) for layer_node in group.findLayers()) for group in self.root.findGroups())
            self.sites_tip_label.setVisible(has_empty_group)

            if self.metadata:
                self.modality_container.setVisible(True)
                self.sites_box.setVisible(True)

                for site in self.metadata:
                    for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                        self._create_tiff_row(site, tiff_source)

                self._check_all_tiffs_have_modality()
                self._update_roi_dropdown()
                self._check_patches_exist()
                self._zoom_to_first_tiff()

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
                if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                    def save_layer_group(parent):
                        self._on_tiff_added_to_group(layer, parent)

                    self._get_layer_parent(layer, lambda parent: save_layer_group(parent))

    def _on_tiff_added_to_group(self, layer, group_name):
        if group_name:
            for site in list(self.metadata.keys()):
                if site == group_name: # if the site is the one the TIFF was added to
                    continue

                if layer.source() not in self.metadata[site]['tiffs']: # if the TIFF was not in the site
                    continue

                del self.metadata[site]['tiffs'][layer.source()] # removes the TIFF from the site

                for row in range(self.metadata[site]['table'].rowCount()):
                    item = self.metadata[site]['table'].item(row, 0)

                    if item and item.text() in layer.source():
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

            if layer.source() not in self.metadata[site]['tiffs']:
                self.metadata[site]['tiffs'][layer.source()] = {}
                self.metadata[site]['tiffs'][layer.source()]['layer'] = layer
                self.metadata[site]['tiffs'][layer.source()]['modality'] = None

                for modality in self.modalities:
                    if modality.lower() in layer.source().lower():
                        self.metadata[site]['tiffs'][layer.source()]['modality'] = modality
                        break

                self.metadata[site]['tiffs'][layer.source()]['selected_bands'] = []
                self.metadata[site]['tiffs'][layer.source()]['resolution'] = round(layer.rasterUnitsPerPixelX(), 2)
                self.metadata[site]['tiffs'][layer.source()]['nan_value'] = int(layer.dataProvider().sourceNoDataValue(1)) if layer.dataProvider().sourceHasNoDataValue(1) else None
                self._create_tiff_row(site, layer.source())
                self._update_sites_text()
                self.modality_container.setVisible(True)
                self.sites_box.setVisible(True)
                self.sites_tip_label.setVisible(False)
                self._check_all_tiffs_have_modality()

    def _on_layer_removed(self, layers):
        if not self._replacing_tiffs:
            for layer in layers:
                for site in self.metadata:
                    if layer.source() in self.metadata[site]['tiffs']:
                        del self.metadata[site]['tiffs'][layer.source()]

                        for row in range(self.metadata[site]['table'].rowCount()):
                            if self.metadata[site]['table'].item(row, 0).text() in layer.source():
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
                            self.patch_table.setVisible(False)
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

    def _on_rows_inserted(self, parent, first, last):
        if not self._replacing_tiffs:
            parent_node = self.tree_model.index2node(parent) if parent.isValid() else self.root
            group_name = parent_node.name()
            action = 'added' if group_name else 'removed'

            for row in range(first, last + 1):
                node = self.tree_model.index2node(self.tree_model.index(row, 0, parent))

                if hasattr(node, 'layer'):
                    layer = node.layer()

                    if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                        if action == 'added':
                            self._on_tiff_added_to_group(layer, group_name)
                        else:
                            self._on_layer_removed([layer])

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
        layer = tiff_data['layer']
        provider = layer.dataProvider()
        tiff_name = layer.name()
        nan_value = tiff_data['nan_value']
        num_bands = layer.bandCount()
        row_index = self.metadata[site]['table'].rowCount()

        if nan_value:
            provider.setUseSourceNoDataValue(1, True)
            provider.setUserNoDataValue(1, [QgsRasterRange(nan_value, nan_value)])
            layer.triggerRepaint()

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
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'] = list(range(1, band_count + 1))

        for band in range(1, band_count + 1):
            cb = QCheckBox(str(band))  # label is band number
            cb.setChecked(band in self.metadata[site]['tiffs'][tiff_source]['selected_bands'])
            cb.stateChanged.connect(lambda state, site=site, tiff_source=tiff_source, band=band: self._on_band_checkbox_changed(site, tiff_source, band, state))
            layout.addWidget(cb)

        layout.addStretch(1)

        return container

    def _on_band_checkbox_changed(self, site, tiff_source, band, state):
        if state == Qt.CheckState.Checked:
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'].append(band)
        else:
            self.metadata[site]['tiffs'][tiff_source]['selected_bands'].remove(band)

        self.metadata[site]['tiffs'][tiff_source]['selected_bands'] = sorted(self.metadata[site]['tiffs'][tiff_source]['selected_bands'])
        self._save_metadata()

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
                if tiff_data['nan_value'] is None:
                    with rasterio.open(tiff_source) as src:
                        rec_val = src.read(1, window=Window(0, 0, 1, 1))[0, 0]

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
        self.metadata[site]['tiffs'][tiff_layer.source()]['nan_value'] = value

        with rasterio.open(tiff_layer.source(), 'r+') as src:
            src.nodata = value

        provider = tiff_layer.dataProvider()

        for band in range(1, provider.bandCount() + 1):
            provider.setUseSourceNoDataValue(band, True)
            provider.setUserNoDataValue(band, [QgsRasterRange(value, value)])

        tiff_layer.dataProvider().reloadData()
        tiff_layer.setDataSource(tiff_layer.source(), tiff_layer.name(), tiff_layer.providerType())
        tiff_layer.triggerRepaint()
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
                site_folder = os.path.join(self.project_folder, site)
                os.makedirs(site_folder, exist_ok=True)
                cropped_tiff_name = f'{tiff_layer.name()}_ROI_cropped'
                roi_cropped_tiff_path = os.path.join(site_folder, f'{cropped_tiff_name}.tif')

                with rasterio.open(tiff_source) as src:
                    raster_crs = QgsCoordinateReferenceSystem.fromWkt(src.crs.wkt)

                    if roi_layer.crs() != raster_crs:
                        roi_geometry.transform(QgsCoordinateTransform(roi_layer.crs(), raster_crs, self.project))

                    polygon = json.loads(roi_geometry.asJson())
                    minx, miny, maxx, maxy = rasterio.features.bounds(polygon)
                    out_window = from_bounds(minx, miny, maxx, maxy, src.transform)
                    out_window = out_window.intersection(Window(0, 0, src.width, src.height))
                    out_window = out_window.round_offsets().round_lengths()
                    out_transform = src.window_transform(out_window)
                    profile = src.profile.copy()
                    profile.update({
                        'driver': 'GTiff',
                        'height': int(out_window.height),
                        'width': int(out_window.width),
                        'transform': out_transform,
                        'tiled': True,
                        'blockxsize': 512,
                        'blockysize': 512
                    })

                    with rasterio.open(roi_cropped_tiff_path, 'w', **profile) as dst:
                        for _, dst_window in dst.block_windows(1):
                            src_window = Window(
                                col_off=dst_window.col_off + out_window.col_off,
                                row_off=dst_window.row_off + out_window.row_off,
                                width=dst_window.width,
                                height=dst_window.height
                            )
                            data = src.read(window=src_window)
                            outside = rasterio.features.geometry_mask(
                                [polygon],
                                out_shape=(int(dst_window.height), int(dst_window.width)),
                                transform=src.window_transform(src_window),
                                invert=False
                            )

                            for band in range(src.count):
                                data[band][outside] = src.nodata

                            dst.write(data, window=dst_window)

                layer = tiff_data['layer']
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

    def _get_valid_window(self, src):
        '''Returns the window of the raster in pixel space that contains all valid pixels.'''

        if all(MaskFlags.all_valid in flags for flags in src.mask_flag_enums):
            return Window(0, 0, src.width, src.height)

        block_height = src.block_shapes[0][0] # height of the first block
        bytes_per_row = src.width * (src.count * np.dtype(src.dtypes[0]).itemsize + 1)
        rows_per_chunk = max(block_height, (256_000_000 // bytes_per_row) // block_height * block_height)
        first_valid_row_in_tiff = None
        first_valid_col_in_tiff = math.inf
        last_valid_row_in_tiff = last_valid_col_in_tiff = -1
        self.setup_progress_bar.setRange(0, src.height)
        self.setup_progress_bar.setValue(0)
        self.setup_progress_bar.setFormat(f'Scanning {os.path.basename(src.name)} (%p%)')
        self.setup_progress_bar.setVisible(True)

        for start_row in range(0, src.height, rows_per_chunk): # iterate over the raster in chunks
            rows_in_current_chunk = min(rows_per_chunk, src.height - start_row) # can be less than rows_per_chunk for the end of the raster
            valid_mask = src.dataset_mask(window=Window(0, start_row, src.width, rows_in_current_chunk)) # 255 is valid, 0 is invalid
            valid_row_indices = np.flatnonzero(valid_mask.any(axis=1)) # row indices in the chunk with valid pixels

            if valid_row_indices.size: # if there are valid pixels in the chunk
                valid_col_indices = np.flatnonzero(valid_mask.any(axis=0)) # column indices in the chunk with valid pixels

                if first_valid_row_in_tiff is None: # if this is the first chunk with valid pixels
                    first_valid_row_in_tiff = start_row + valid_row_indices[0] # sets the first valid row in the raster to the first valid row in the current chunk

                last_valid_row_in_tiff = start_row + valid_row_indices[-1] # sets the last valid row in the raster to the last valid row in the current chunk
                first_valid_col_in_tiff = min(first_valid_col_in_tiff, valid_col_indices[0])
                last_valid_col_in_tiff = max(last_valid_col_in_tiff, valid_col_indices[-1])

            self.setup_progress_bar.setValue(start_row + rows_in_current_chunk)
            QApplication.processEvents()

        self.setup_progress_bar.setVisible(False)
        QApplication.processEvents()

        if first_valid_row_in_tiff is None: # if there are no valid pixels in the raster
            return Window(0, 0, 0, 0)

        return Window(col_off=first_valid_col_in_tiff,
                      row_off=first_valid_row_in_tiff,
                      width=last_valid_col_in_tiff - first_valid_col_in_tiff + 1,
                      height=last_valid_row_in_tiff - first_valid_row_in_tiff + 1)

    def _replace_tiff(self, site, tiff_source, tmp_path):
        '''Replaces the original TIFF with the cropped and padded TIFF.'''

        path = tiff_source.split('|')[0]
        tiff_data = self.metadata[site]['tiffs'][tiff_source]
        old_layer = tiff_data['layer']
        layer_name = old_layer.name()
        renderer = old_layer.renderer().clone()
        group = self.root.findGroup(site)
        node = group.findLayer(old_layer.id())
        index = group.children().index(node)
        error = None
        self._replacing_tiffs = True

        try:
            self.interface.mapCanvas().stopRendering()
            self.project.removeMapLayer(old_layer.id())
            QApplication.processEvents()

            for _ in range(20):
                try:
                    os.replace(tmp_path, path)
                    error = None
                    break
                except PermissionError as e:
                    error = e
                    QApplication.processEvents()
                    time.sleep(0.25)

            if error and os.path.exists(tmp_path):
                os.remove(tmp_path)

            new_layer = QgsRasterLayer(path, layer_name, 'gdal')

            if renderer:
                new_layer.setRenderer(renderer)

            if tiff_data['nan_value'] is not None:
                new_layer.dataProvider().setUseSourceNoDataValue(1, True)
                new_layer.dataProvider().setUserNoDataValue(1, [QgsRasterRange(tiff_data['nan_value'], tiff_data['nan_value'])])

            self.project.addMapLayer(new_layer, False)
            group.insertLayer(index, new_layer)
        finally:
            self._replacing_tiffs = False

        tiff_data['layer'] = new_layer
        del self.metadata[site]['tiffs'][tiff_source]
        self.metadata[site]['tiffs'][new_layer.source()] = tiff_data
        self._save_metadata()
        QApplication.processEvents()

        if error:
            raise PermissionError(f'Could not overwrite {path} because another program is using it. Close it and try again.') from error

    # def _patchify(self):
    #     # VALIDATE PATCH SIZE
    #     patch_size = self.patch_size_input.text().strip()

    #     try:
    #         patch_size = float(patch_size)
    #         resolutions = set(self.metadata[site]['tiffs'][tiff_source]['resolution'] for site in self.metadata for tiff_source in self.metadata[site]['tiffs'])

    #         if patch_size <= 0 or any((patch_size / res) % 1 != 0 for res in resolutions):
    #             if patch_size <= 0:
    #                 self.patch_size_error_message.setText('Patch size must be positive.')
    #             else:
    #                 self.patch_size_error_message.setText('Patch size must be divisible by all resolutions.')

    #             self.patch_size_error_message.setVisible(True)
    #             return
    #     except Exception as e:
    #         self.patch_size_error_message.setText(f'Patch size must be a number. {e}')
    #         self.patch_size_error_message.setVisible(True)
    #         return

    #     self.patch_size_error_message.setVisible(False)
    #     self.patch_size = float(patch_size)
    #     QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_size', str(self.patch_size))
    #     self.site_patch_ids = {site: [] for site in self.metadata} # initializes a dictionary to store patch IDs for each site separately
    #     site_features = {}

    #     if self.domain_knowledge_yes.isChecked():
    #         all_rank_indices = []

    #     self.site_patch_layers = {site: None for site in self.metadata} # initializes a dictionary to store the patch layers for each site separately
    #     self.site_segmentation_layers = {site: None for site in self.metadata}
    #     self.site_patch_ranks = {site: [] for site in self.metadata} # initializes a dictionary to store the ranks for each site separately
    #     patch_id = 0 # initializes patch ID counter to ensure unique IDs across all sites

    #     for site in self.metadata:
    #         # GET EXTENT OF VALID DATA ACROSS ALL TIFFS IN THE SITE
    #         QApplication.processEvents()
    #         extent_left = extent_bottom = math.inf # geographic coordinates
    #         extent_right = extent_top = -math.inf # geographic coordinates

    #         for tiff_source in self.metadata[site]['tiffs']:
    #             with rasterio.open(tiff_source.split('|')[0]) as src:
    #                 valid_window = self._get_valid_window(src) # pixel space

    #                 if valid_window.width == 0 or valid_window.height == 0: # if there is no valid data in the TIFF
    #                     continue

    #                 left, bottom, right, top = bounds(valid_window, src.transform) # converts the window from pixel coordinates to geographic coordinates

    #             extent_left = min(extent_left, left) # geographic coordinates
    #             extent_bottom = min(extent_bottom, bottom) # geographic coordinates
    #             extent_right = max(extent_right, right) # geographic coordinates
    #             extent_top = max(extent_top, top) # geographic coordinates

    #         # ROUND THE SITE EXTENT OUTWARD
    #         extent_left = math.floor(extent_left / self.patch_size) * self.patch_size
    #         extent_right = math.ceil(extent_right / self.patch_size) * self.patch_size
    #         extent_bottom = math.floor(extent_bottom / self.patch_size) * self.patch_size
    #         extent_top = math.ceil(extent_top / self.patch_size) * self.patch_size
    #         QgsMessageLog.logMessage(f'{site} extent: (left: {extent_left}, bottom: {extent_bottom}, right: {extent_right}, top: {extent_top})', 'GeoLABEL', Qgis.Info)
    #         QApplication.processEvents()

    #         # CROP AND PAD TIFFS TO MATCH EXTENT
    #         for tiff_source, tiff_data in list(self.metadata[site]['tiffs'].items()):
    #             path = tiff_source.split('|')[0]
    #             resolution = tiff_data['resolution']
    #             output_width = round((extent_right - extent_left) / resolution)
    #             output_height = round((extent_top - extent_bottom) / resolution)
    #             block = max(16, min(2048, output_width, output_height))
    #             tmp_path = path + '.tmp.tif'

    #             with rasterio.open(path, 'r') as src:
    #                 output_origin_x = round((extent_left - src.bounds.left) / resolution) # x coordinate of the output origin in the input raster in pixels
    #                 output_origin_y = round((src.bounds.top - extent_top) / resolution) # y coordinate of the output origin in the input raster in pixels

    #                 if (output_width, output_height, output_origin_x, output_origin_y) == (src.width, src.height, 0, 0): # if the output shape is the same as the input shape
    #                     continue # nothing to crop or pad

    #                 QgsMessageLog.logMessage(f'{os.path.basename(path)} output shape: ({src.count}, {output_height}, {output_width})', 'GeoLABEL', Qgis.Info)
    #                 profile = src.profile.copy()
    #                 profile.update(width=output_width,
    #                                height=output_height,
    #                                transform=rasterio.transform.from_origin(extent_left, extent_top, resolution, resolution),
    #                                tiled=True,
    #                                blockxsize=block,
    #                                blockysize=block,
    #                                driver='GTiff',
    #                             #    compress='DEFLATE',
    #                             #    predictor=3 if np.issubdtype(np.dtype(src.dtypes[0]), np.floating) else 2,
    #                                BIGTIFF='IF_SAFER')

    #                 self.setup_progress_bar.setRange(0, output_height)
    #                 self.setup_progress_bar.setValue(0)
    #                 self.setup_progress_bar.setFormat(f'Aligning {os.path.basename(path)} (%p%)')
    #                 self.setup_progress_bar.setVisible(True)

    #                 with rasterio.open(tmp_path, 'w', **profile) as dst:
    #                     for _, dst_block_window in dst.block_windows(1): # iterate over the output raster in blocks
    #                         # window in the input raster that corresponds to the current block in the output raster in pixels
    #                         src_block_window = Window(col_off=dst_block_window.col_off + output_origin_x, # left column
    #                                                   row_off=dst_block_window.row_off + output_origin_y, # top row
    #                                                   width=dst_block_window.width,
    #                                                   height=dst_block_window.height)
    #                         src_block_window_is_inside_raster = src_block_window.col_off >= 0 and src_block_window.row_off >= 0 and src_block_window.col_off + src_block_window.width <= src.width and src_block_window.row_off + src_block_window.height <= src.height

    #                         if src_block_window_is_inside_raster:
    #                             block_data = src.read(window=src_block_window) # reads the block from the input raster
    #                         else:
    #                             block_data = src.read(window=src_block_window, boundless=True, fill_value=src.nodata) # reads the block from the input raster and fills the edges with the nodata value

    #                         dst.write(block_data, window=dst_block_window) # writes the block to the output raster
    #                         rows_written = dst_block_window.row_off + dst_block_window.height

    #                         if rows_written != self.setup_progress_bar.value():
    #                             self.setup_progress_bar.setValue(rows_written)
    #                             QApplication.processEvents()

    #             self._replace_tiff(site, tiff_source, tmp_path) # replaces the original TIFF with the cropped and padded TIFF
    #             self.setup_progress_bar.setVisible(False)

    #         # CREATE FEATURES FOR EACH PATCH
    #         self.setup_status_label.setText(f'Creating {site} patches...')
    #         self.setup_status_label.setVisible(True)
    #         QApplication.processEvents()

    #         start_x = extent_left
    #         start_y = extent_top
    #         features = []

    #         for current_row in range(int(math.ceil((start_y - extent_bottom) / self.patch_size))):
    #             y = start_y - current_row * self.patch_size

    #             for current_column in range(int(math.ceil((extent_right - start_x) / self.patch_size))):
    #                 x = start_x + current_column * self.patch_size
    #                 feature = QgsFeature()
    #                 feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, y - self.patch_size, x + self.patch_size, y)))
    #                 features.append(feature)

    #         features = self._remove_no_data_patches(site, features) # removes patches that contain > 50% no data
    #         site_features[site] = features
    #         self.site_patch_ids[site] = list(range(patch_id, patch_id + len(features))) # stores the patch IDs for the current site in the site_patch_ids dictionary
    #         rank_indices = []

    #         # CALCULATE RANKS IF DOMAIN KNOWLEDGE IS ENABLED
    #         if self.domain_knowledge_yes.isChecked():
    #             domain_knowledge_modality = self.domain_knowledge_modality_dropdown.currentText()
    #             domain_knowledge_modality_tiff_source = next((tiff_source for tiff_source in self.metadata[site]['tiffs'].keys() if self.metadata[site]['tiffs'][tiff_source]['modality'] == domain_knowledge_modality))
    #             selected_band = self.metadata[site]['tiffs'][domain_knowledge_modality_tiff_source]['selected_bands'][0]

    #             with rasterio.open(domain_knowledge_modality_tiff_source) as src:
    #                 raster_window = Window(0, 0, src.width, src.height)
    #                 raster_bounds = src.bounds

    #                 for feature in features:
    #                     patch = feature.geometry().boundingBox()
    #                     patch_right = patch.xMaximum()
    #                     patch_left = patch.xMinimum()
    #                     patch_top = patch.yMaximum()
    #                     patch_bottom = patch.yMinimum()

    #                     # check if the patch is outside the raster bounds
    #                     if (patch_right <= raster_bounds.left or patch_left >= raster_bounds.right or patch_top <= raster_bounds.bottom or patch_bottom >= raster_bounds.top):
    #                         rank_indices.append(-1)
    #                         continue

    #                     patch_window = from_bounds(patch_left, patch_bottom, patch_right, patch_top, src.transform)
    #                     array = src.read(selected_band, window=patch_window.intersection(raster_window), masked=True)

    #                     if array.count() == 0: # if the raster contains only NaNs in the patch
    #                         rank_indices.append(-1)
    #                     else:
    #                         rank_indices.append(float(array.max() - array.min()))

    #             all_rank_indices.extend(rank_indices)

            # patch_id += len(features)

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

            # 2. FAST EXTENT CALCULATION (Uses raster bounds directly, or _get_valid_window if needed)
            extent_left = extent_bottom = math.inf
            extent_right = extent_top = -math.inf

            for tiff_source in self.metadata[site]['tiffs']:
                with rasterio.open(tiff_source.split('|')[0]) as src:
                    # Tip: Using src.bounds directly is instant. Only use _get_valid_window 
                    # if your rasters have huge empty NoData collars you want to trim.
                    extent_left = min(extent_left, src.bounds.left)
                    extent_bottom = min(extent_bottom, src.bounds.bottom)
                    extent_right = max(extent_right, src.bounds.right)
                    extent_top = max(extent_top, src.bounds.top)

            # Snap extent outward to clean multiples of patch_size
            extent_left = math.floor(extent_left / self.patch_size) * self.patch_size
            extent_right = math.ceil(extent_right / self.patch_size) * self.patch_size
            extent_bottom = math.floor(extent_bottom / self.patch_size) * self.patch_size
            extent_top = math.ceil(extent_top / self.patch_size) * self.patch_size

            num_patch_rows = int(round((extent_top - extent_bottom) / self.patch_size))
            num_patch_cols = int(round((extent_right - extent_left) / self.patch_size))

            # 3. VECTORIZED NO-DATA FILTERING (Replaces CROP/PAD and _remove_no_data_patches)
            # Boolean grid tracking which patches have >= 50% valid pixels in at least one modality
            keep_patch_grid = np.zeros((num_patch_rows, num_patch_cols), dtype=bool)

            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                path = tiff_source.split('|')[0]
                res = tiff_data['resolution']
                p_px = int(round(self.patch_size / res)) # patch size in pixels for this resolution
                out_w = num_patch_cols * p_px
                out_h = num_patch_rows * p_px
                aligned_transform = from_origin(extent_left, extent_top, res, res)

                self.setup_progress_bar.setRange(0, num_patch_rows)
                self.setup_progress_bar.setValue(0)
                self.setup_progress_bar.setFormat(f'Scanning valid patches in {os.path.basename(path)} (%p%)')
                self.setup_progress_bar.setVisible(True)

                with rasterio.open(path) as src:
                    # WarpedVRT aligns the grid origin and pads out-of-bounds in RAM without writing to disk!
                    with WarpedVRT(src, crs=src.crs, transform=aligned_transform, width=out_w, height=out_h, resampling=Resampling.nearest) as vrt:
                        # Process in strips of patch rows (~64MB chunks)
                        patch_rows_per_chunk = max(1, (64_000_000 // (out_w * 1)) // p_px)
                        
                        for r_idx in range(0, num_patch_rows, patch_rows_per_chunk):
                            r_count = min(patch_rows_per_chunk, num_patch_rows - r_idx)
                            win = Window(0, r_idx * p_px, out_w, r_count * p_px)
                            
                            # dataset_mask returns 2D mask (255=valid, 0=nodata) across all bands
                            mask_chunk = vrt.dataset_mask(window=win) > 0
                            
                            # Reshape 2D pixel mask into 4D blocks: (r_count, p_px, num_patch_cols, p_px)
                            reshaped = mask_chunk.reshape(r_count, p_px, num_patch_cols, p_px)
                            valid_ratios = reshaped.mean(axis=(1, 3)) # Shape: (r_count, num_patch_cols)
                            
                            keep_patch_grid[r_idx : r_idx + r_count, :] |= (valid_ratios >= 0.5)
                            
                            self.setup_progress_bar.setValue(r_idx + r_count)
                            QApplication.processEvents()

            self.setup_progress_bar.setVisible(False)

            # 4. VECTORIZED DOMAIN KNOWLEDGE RANKING
            if self.domain_knowledge_yes.isChecked():
                dk_modality = self.domain_knowledge_modality_dropdown.currentText()
                dk_source = next(ts for ts, td in self.metadata[site]['tiffs'].items() if td['modality'] == dk_modality)
                dk_path = dk_source.split('|')[0]
                dk_res = self.metadata[site]['tiffs'][dk_source]['resolution']
                dk_band = self.metadata[site]['tiffs'][dk_source]['selected_bands'][0]
                p_px = int(round(self.patch_size / dk_res))
                out_w, out_h = num_patch_cols * p_px, num_patch_rows * p_px
                aligned_transform = from_origin(extent_left, extent_top, dk_res, dk_res)

                rank_grid = np.full((num_patch_rows, num_patch_cols), -1.0, dtype=np.float64)

                with rasterio.open(dk_path) as src:
                    with WarpedVRT(src, crs=src.crs, transform=aligned_transform, width=out_w, height=out_h, resampling=Resampling.bilinear) as vrt:
                        patch_rows_per_chunk = max(1, (64_000_000 // (out_w * 4)) // p_px)
                        for r_idx in range(0, num_patch_rows, patch_rows_per_chunk):
                            r_count = min(patch_rows_per_chunk, num_patch_rows - r_idx)
                            win = Window(0, r_idx * p_px, out_w, r_count * p_px)
                            
                            data = vrt.read(dk_band, window=win, masked=True)
                            reshaped = data.reshape(r_count, p_px, num_patch_cols, p_px)
                            
                            # Compute (max - min) across the pixel axes (1, 3) for every patch simultaneously
                            ptp = reshaped.max(axis=(1, 3)) - reshaped.min(axis=(1, 3))
                            rank_grid[r_idx : r_idx + r_count, :] = np.ma.filled(ptp, -1.0)
                            QApplication.processEvents()

            # 5. CREATE QgsFeatures ONLY FOR VALID PATCHES
            self.setup_status_label.setText(f'Creating {site} patches...')
            self.setup_status_label.setVisible(True)
            QApplication.processEvents()

            valid_rows, valid_cols = np.nonzero(keep_patch_grid)
            features = []

            for r, c in zip(valid_rows, valid_cols):
                x = extent_left + c * self.patch_size
                y = extent_top - r * self.patch_size
                feature = QgsFeature()
                feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, y - self.patch_size, x + self.patch_size, y)))
                features.append(feature)

            if self.domain_knowledge_yes.isChecked():
                all_rank_indices.extend(rank_grid[valid_rows, valid_cols].tolist())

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

    def _remove_no_data_patches(self, site, features):
        filtered_features = []
        open_tiffs = [rasterio.open(tiff_source.split('|')[0]) for tiff_source in self.metadata[site]['tiffs'].keys()] # opens all TIFF layers for the site using rasterio and stores the open dataset objects in a list for efficient access during patch filtering
        total_patches = len(features)
        self.setup_progress_bar.setRange(0, total_patches)
        self.setup_progress_bar.setValue(0)
        self.setup_progress_bar.setFormat(f'Removing no data patches for {site} (%p%)')
        self.setup_progress_bar.setVisible(True)
        self.setup_status_label.setVisible(False)
        QApplication.processEvents()

        for i, feature in enumerate(features):
            bbox = feature.geometry().boundingBox()
            keep_patch = False

            for src in open_tiffs:                
                window = from_bounds(bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum(), src.transform)
                masks = src.read_masks(window=window, boundless=True)
                valid_mask = np.any(masks > 0, axis=0)
                valid_ratio = np.count_nonzero(valid_mask) / valid_mask.size

                if valid_ratio >= 0.5:
                    keep_patch = True
                    break

            if keep_patch:
                filtered_features.append(feature)

            if i % 100 == 0 or i + 1 == total_patches:
                self.setup_progress_bar.setValue(i)
                QApplication.processEvents()

        for src in open_tiffs:
            src.close()

        self.setup_progress_bar.setVisible(False)

        return filtered_features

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
        self.patch_table.setVisible(False)
        self.labeling_instructions_label.setVisible(False)
        self.progress_label.setVisible(False)
        self.progress_bar.setVisible(False)
        self.classify_button.setVisible(False)
        self.segmentation_container.setVisible(False)
        self.advance_shortcut.setEnabled(False)
        self.advance_label.setVisible(False)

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
                requests.post('http://localhost:9000/ssh_cancel', json={'job_id': self.job_id})
                self.job_id = None

            server.stop_server('ssh')

        if text != 'Select...':
            self.mode = text
            self._reset_labeling_ui_for_mode_switch()

            if text == 'Remote':
                self.remote_container.setVisible(True)
                self.labeling_section.setVisible(False)
                self.setup_status_label.setVisible(False)
                self.awaiting_ssh_response = False
                self.awaiting_remote_base_dir = False
                self.ssh_prompt_container.setVisible(False)
                self.ssh_response_input.clear()
                self.ssh_response_input.setEchoMode(QLineEdit.EchoMode.Normal)
                self.login_button.setText('Login')
                self.login_button.setEnabled(True)
                self.login_button.setVisible(bool(self.username_input.text().strip()) and bool(self.remote_host_input.text().strip()))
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
        self.login_button.setEnabled(False)

        if getattr(self, 'awaiting_ssh_response', False):
            response_text = self.ssh_response_input.text()

            if getattr(self, 'awaiting_remote_base_dir', False) and response_text.strip():
                self.remote_base_dir = response_text.strip()
                QgsExpressionContextUtils.setProjectVariable(self.project, 'remote_base_dir', self.remote_base_dir)

            self.awaiting_remote_base_dir = False
            response = requests.post('http://localhost:9000/ssh_respond', json={'response': self.ssh_response_input.text()}, stream=True)
            self.ssh_response_input.clear()
            self.setup_status_label.setText('Authenticating with the remote server...')
            self.setup_status_label.setVisible(True)
            self.setup_progress_bar.setVisible(False)
            QApplication.processEvents()
        else:
            self._calculate_statistics()
            self._start_server('ssh')

            patch_paths = {site: os.path.join(self.project_folder, site, f'{site}_patches.geojson') for site in self.metadata}
            tiff_paths = {site: list(self.metadata[site]['tiffs'].keys()) for site in self.metadata}
            response = requests.post('http://localhost:9000/ssh_login',
                                    json={'username': self.username_input.text(),
                                          'remote_host': self.remote_host_input.text(),
                                          'remote_base_dir': self.remote_base_dir,
                                          'project_name': self.project.baseName(),
                                          'patch_paths': patch_paths,
                                          'tiff_paths': tiff_paths,
                                          'metadata_path': os.path.join(self.project_folder, 'metadata.json'),
                                          'statistics_path': os.path.join(self.project_folder, 'statistics.json')},
                                    stream=True)

        self.awaiting_ssh_response = False

        for line in response.iter_lines():
            if line:
                data = json.loads(line.decode('utf-8'))
                scroll_bar = self.panel.widget().verticalScrollBar()
                scroll_bar.setValue(scroll_bar.maximum())

                if 'step' in data:
                    self.awaiting_ssh_response = False
                    self.ssh_prompt_container.setVisible(False)
                    self.ssh_response_input.clear()
                    self.login_button.setText('Login')

                    if 'partition' in data:
                        QgsMessageLog.logMessage(f'GPU partition: {data['partition']}', 'GeoLABEL', Qgis.Info)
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
                        self.setup_status_label.setVisible(False)
                    else:
                        self.setup_progress_bar.setVisible(False)
                        self.setup_status_label.setText(data['step'])
                        self.setup_status_label.setVisible(True)
                elif 'prompt' in data:
                    self.awaiting_ssh_response = True
                    self.awaiting_remote_base_dir = 'default_remote_base_dir' in data
                    self.ssh_prompt_label.setText(data['prompt'])
                    self.ssh_prompt_label.setWordWrap(True)
                    self.ssh_response_input.setEchoMode(QLineEdit.EchoMode.Normal if data['echo'] else QLineEdit.EchoMode.Password)
                    self.ssh_response_input.setText(data.get('default_remote_base_dir', ''))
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
                    self.setup_status_label.setText(data['error'])
                    self.setup_status_label.setVisible(True)
                elif 'status' in data:
                    self.remote_base_dir = data['remote_base_dir']
                    QgsExpressionContextUtils.setProjectVariable(self.project, 'remote_base_dir', self.remote_base_dir)
                    self.remote_dir = data['remote_dir']
                    self.awaiting_ssh_response = False
                    self.ssh_prompt_container.setVisible(False)
                    self.ssh_response_input.clear()
                    self.login_button.setVisible(False)
                    self.setup_status_label.setVisible(False)
                    self.labeling_section.setVisible(True)

                QApplication.processEvents()

    def _zoom_to_first_tiff(self):
        layers = self.project.mapLayers()

        for layer in layers.values():
            if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                canvas = self.interface.mapCanvas()
                canvas.setExtent(layer.extent())
                canvas.refresh()
                break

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
        self.patch_table.setVisible(True)
        self.classify_button.setVisible(True)
        self.advance_shortcut.setEnabled(True)
        self._get_batch() # loads the first batch of patches to label

    def _calculate_statistics(self):
        if not self.statistics:
            self.progress_label.setText('Calculating statistics...')
            self.progress_label.setVisible(True)
            QApplication.processEvents()
            modality_statistics = {}

            for site in self.metadata:
                for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                    modality = tiff_data['modality']
                    selected_bands = tiff_data['selected_bands']

                    if modality not in modality_statistics:
                        modality_statistics[modality] = {'sum': np.zeros(len(selected_bands), dtype=np.float64),
                                                         'sum_of_squares': np.zeros(len(selected_bands), dtype=np.float64),
                                                         'count': np.zeros(len(selected_bands), dtype=np.int64),
                                                         'min': np.full(len(selected_bands), np.inf, dtype=np.float64),
                                                         'max': np.full(len(selected_bands), -np.inf, dtype=np.float64)}

                    with rasterio.open(tiff_source) as src:
                        for _, window in src.block_windows(1):
                            block_data = src.read(selected_bands, window=window, masked=True)

                            for band_idx, band_data in enumerate(block_data):
                                valid_pixels = band_data.compressed().astype(np.float64)

                                if valid_pixels.size > 0:
                                    modality_statistics[modality]['sum'][band_idx] += valid_pixels.sum()
                                    modality_statistics[modality]['sum_of_squares'][band_idx] += (valid_pixels ** 2).sum()
                                    modality_statistics[modality]['count'][band_idx] += valid_pixels.size
                                    modality_statistics[modality]['min'][band_idx] = min(modality_statistics[modality]['min'][band_idx], valid_pixels.min())
                                    modality_statistics[modality]['max'][band_idx] = max(modality_statistics[modality]['max'][band_idx], valid_pixels.max())

            self.statistics = {}

            for modality, statistics in modality_statistics.items():
                count = statistics['count']
                means = statistics['sum'] / count
                stds = np.sqrt(statistics['sum_of_squares'] / count - means ** 2)
                mins = statistics['min']
                maxs = statistics['max']

                self.statistics[modality] = {'means': means.tolist(), 'stds': stds.tolist(), 'mins': mins.tolist(), 'maxs': maxs.tolist()}

            QgsMessageLog.logMessage(f'Statistics calculated: {self.statistics}', 'GeoLABEL', Qgis.Info)
            QApplication.processEvents()
            QgsExpressionContextUtils.setProjectVariable(self.project, 'statistics', json.dumps(self.statistics))

            with open(os.path.join(self.project_folder, 'statistics.json'), 'w') as f:
                json.dump(self.statistics, f, indent=4)

            self.progress_label.setVisible(False)

    def _start_server(self, server_type):
        server.stop_server(server_type)
        self._save_metadata()

        metadata = json.loads(QgsExpressionContextUtils.projectScope(self.project).variable('metadata'))

        with open(os.path.join(self.project_folder, 'metadata.json'), 'w') as f:
            json.dump(metadata, f, indent=4)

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

        ok, msg = server.start_server(server_type)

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

        docker_run_command = [self.docker_path, 'run', '-d', '--name', 'geolabel', '-p', '8000:8000']

        for volume in volumes:
            docker_run_command.extend(['-v', f'{volume}:{volume}'])

        docker_run_command.append('geolabel')

        result = subprocess.run(docker_run_command, capture_output=True, text=True, check=True)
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

        response = requests.post(f'http://localhost:8000/setup', json=post_dict)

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
            response = requests.post(f'http://localhost:8000/get_batch', json=post_dict, stream=True)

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
        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {self._get_num_patches_labeled()+1}/{self.num_patches}')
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

            with rasterio.open(domain_knowledge_modality_tiff_source) as tiff:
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
                response = requests.post(f'http://localhost:8000/train',
                                         json={'patch_labels': self.patch_labels,
                                               'current_batch_patch_ids': self.current_batch_patch_ids},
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

    # def _on_patch_selected(self, feature):
    #     self.patches_layer.selectByIds([feature.id()])  # selects the feature in the layer based on its internal ID
    #     patch_id = feature['patch_id']
    #     self.patch_table.selectRow(patch_id)  # Select the corresponding row in the table based on patch_id
    #     self.patch_table.scrollToItem(self.patch_table.item(patch_id, 0))

    def _focus_patch(self, patch_id):
        QgsMessageLog.logMessage(f'Focusing on patch ID: {patch_id}', 'GeoLABEL', Qgis.Info)
        previous_focused_patch_id = QgsExpressionContextUtils.projectScope(self.project).variable('focused_patch_id')

        if previous_focused_patch_id is not None and int(previous_focused_patch_id) != patch_id:
            self._remove_highlight(int(previous_focused_patch_id))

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

    def _save_sam_debug_png(self, rgb, col, row, out_path):
        """Save the exact RGB sent to SAM with the prompt point marked."""
        rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
        h, w, _ = rgb.shape
        qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
        painter = QPainter(qimg)
        painter.setPen(QPen(QColor(255, 0, 255), 2))
        r = 6
        x, y = int(round(col)), int(round(row))
        painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)
        painter.drawLine(x - r - 2, y, x + r + 2, y)
        painter.drawLine(x, y - r - 2, x, y + r + 2)
        painter.end()
        qimg.save(out_path, 'PNG')
        QgsMessageLog.logMessage(f'SAM debug PNG saved: {out_path} (point col={x}, row={y})', 'GeoLABEL', Qgis.Info)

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

        with rasterio.open(tiff_source) as tiff:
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

            with rasterio.open(domain_knowledge_modality_tiff_source) as tiff:
                window = from_bounds(patch_extent.xMinimum(), patch_extent.yMinimum(), patch_extent.xMaximum(), patch_extent.yMaximum(), tiff.transform).intersection(Window(0, 0, tiff.width, tiff.height)).round_offsets().round_lengths()
                patch_domain_knowledge_modality_data = tiff.read(band, window=window, masked=True)
                pixel = int(np.ma.argmax(patch_domain_knowledge_modality_data) if self.domain_knowledge_direction_dropdown.currentText() == 'high' else np.ma.argmin(patch_domain_knowledge_modality_data))
                row, col = np.unravel_index(pixel, patch_domain_knowledge_modality_data.shape)
                x, y = rasterio.transform.xy(tiff.window_transform(window), row, col, offset='center')
                self.segmentation_prompt_point = QgsPointXY(x, y)

        row, col = rasterio.transform.rowcol(transform, self.segmentation_prompt_point.x(), self.segmentation_prompt_point.y())
        point = [float(col), float(row)]
        QgsMessageLog.logMessage(f'Point: {point}', 'GeoLABEL', Qgis.Info)
        # debug_path = os.path.join(self.project_folder, site, f'sam_debug_patch{self.current_segmentation_patch_id}.png')
        # self._save_sam_debug_png(rgb, col, row, debug_path)
        response = requests.post('http://localhost:8000/segment',
                                 json={'image': image_base64, 'point': point},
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
        self._set_patch_row_color(patch_id, int(self.patch_table.item(patch_id, 1).text()))

        QgsExpressionContextUtils.removeProjectVariable(self.project, 'focused_patch_id') # removes the focused patch variable to reset the state before focusing on a new patch
        self.site_patch_layers[self._get_site_for_patch(patch_id)].triggerRepaint() # triggers a repaint of the patches layer for the site of the previously focused patch to remove the highlight

    def _classify_all_patches(self):
        self.classify_button.setEnabled(False)
        response = requests.post('http://localhost:8000/classify', json={'patch_labels': self.patch_labels, 'current_batch_patch_ids': self.current_batch_patch_ids}, stream=True)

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

    def _cancel_remote_job_on_quit(self):
        try:
            if getattr(self, 'job_id', None):
                result = requests.post(
                    'http://localhost:9000/ssh_cancel',
                    json={'job_id': self.job_id},
                    timeout=10,
                ).json()
                QgsMessageLog.logMessage(f'Quit cancel job {self.job_id}: {result}', 'GeoLABEL', Qgis.Info)
                self.job_id = None
        except Exception as e:
            QgsMessageLog.logMessage(f'Quit cancel failed: {e}', 'GeoLABEL', Qgis.Warning)
        finally:
            try:
                server.stop_server('backend')
                server.stop_server('ssh')
            except Exception:
                pass

    def unload(self): # called when the plugin is disabled, reloaded, or uninstalled
        self.is_unloaded = True

        if self.signals_connected:
            self.project.projectSaved.disconnect(self._on_project_saved)
            self.project.readProject.disconnect(self._on_project_loaded)
            self.project.cleared.disconnect(self._on_project_cleared)

        self._on_plugin_reloaded()

        QApplication.instance().aboutToQuit.disconnect(self._cancel_remote_job_on_quit)

        # tree_model = self.interface.layerTreeView().layerTreeModel()
        # tree_model.dataChanged.disconnect(self._on_tree_data_changed)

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
            if getattr(self, 'job_id', None):
                result = requests.post(
                    'http://localhost:9000/ssh_cancel',
                    json={'job_id': self.job_id},
                    timeout=10,
                ).json()
                QgsMessageLog.logMessage(f'Cancel job {self.job_id}: {result}', 'GeoLABEL', Qgis.Info)
                self.job_id = None
        except Exception as e:
            QgsMessageLog.logMessage(f'Could not cancel job: {e}', 'GeoLABEL', Qgis.Warning)
        finally:
            server.stop_server('backend')
            server.stop_server('ssh')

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
        self.patch_table.setVisible(False)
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
