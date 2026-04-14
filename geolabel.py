# imports
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer, QgsFeature, QgsGeometry, QgsRectangle, QgsFields, QgsField, QgsVectorFileWriter, QgsCoordinateTransformContext, QgsSymbol, QgsRendererCategory, QgsCategorizedSymbolRenderer, QgsMessageLog, QgsExpressionContextUtils, QgsProperty, QgsRuleBasedRenderer, QgsRasterRange, QgsLayerTreeGroup, QgsWkbTypes
from qgis.gui import QgsMapToolIdentifyFeature
from qgis.PyQt.QtCore import Qt, QMetaType, QVariant, QTimer, QEvent, QObject
from qgis.PyQt.QtGui import QIcon, QColor, QFontMetrics
from qgis.PyQt.QtWidgets import QAction, QLabel, QVBoxLayout, QWidget, QDockWidget, QPushButton, QFileDialog, QComboBox, QHBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractScrollArea, QGroupBox, QSizePolicy, QAbstractItemView, QCheckBox, QScrollArea, QApplication, QLineEdit, QRadioButton
from rasterio.windows import get_data_window
import json
import math
import numpy as np
import os
import random
import rasterio
import rasterio.features
import shutil
import subprocess

light_red = QColor(255, 200, 200)
roi_prompt = 'Select a site if you want to draw a region of interest'

class FocusLineEdit(QLineEdit):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)

        # Force the application to recognize this specific window as active
        window = self.window()
        QApplication.setActiveWindow(window)
        window.raise_()
        window.activateWindow()

        self.setFocus(Qt.MouseFocusReason)

class _ResizeFilter(QObject):
    def __init__(self, on_resize):
        super().__init__()
        self._on_resize = on_resize

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self._on_resize()
        return False

class GeoLABEL:
    def __init__(self, interface):
        self.interface = interface
        self.icon_path = os.path.join(os.path.dirname(__file__), 'icon.png')
        self.project = QgsProject.instance() # gets the currently active project in QGIS
        self.scope = QgsExpressionContextUtils.projectScope(self.project)
        self.is_open_project = bool(self.project.fileName()) # returns True if a project is currently open (i.e., if the project has a file name), otherwise returns False
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved
        self.num_batches = 0
        self.current_batch = 0
        self.num_patches = 0
        self.patches_labeled = []
        self.current_batch_patches = []
        self.current_batch_labels = []
        self.current_idx_in_batch = 0
        self.modalities = []
        self.sites = []
        self.tiff_modalities = {}
        self.is_unloaded = False

        self.icon = None
        self.panel = None
        self.docker_path = 'docker' if shutil.which('docker') else '/Applications/Docker.app/Contents/Resources/bin/docker' # adds compatibility for macOS

    def initGui(self): # called when the plugin is loaded
        # Remove any leftover actions/docks from previous reloads
        for action in self.interface.mainWindow().findChildren(QAction, 'GeoLABELAction'):
            self.interface.removeToolBarIcon(action)
            self.interface.removePluginMenu("&GeoLABEL", action)
            action.deleteLater()

        for dock in self.interface.mainWindow().findChildren(QDockWidget, 'GeoLABELDock'):
            self.interface.removeDockWidget(dock)
            dock.deleteLater()

        if self.icon or self.panel: # if the icon or panel have been created
            self.unload() # cleans up any existing UI elements before creating new ones

        # ICON
        self.icon = QAction(QIcon(self.icon_path), 'GeoLABEL', self.interface.mainWindow()) # creates the toolbar icon
        self.icon.setObjectName('GeoLABELAction')
        self.icon.setCheckable(True) # makes it so that clicking the icon opens and closes the panel
        self.icon.toggled.connect(self._toggle_panel) # connects the icon's toggled signal to the method that handles panel visibility
        self.interface.addToolBarIcon(self.icon)
        self.interface.addPluginToMenu("&GeoLABEL", self.icon)

        self._create_panel()

    def _toggle_panel(self, checked):
        self.panel.setVisible(checked)

    def _create_panel(self):
        # PANEL
        self.panel = QDockWidget('GeoLABEL', self.interface.mainWindow()) # creates a dockable panel with the title 'GeoLABEL' and sets the main window as its parent
        self.panel.setObjectName('GeoLABELDock')
        self.panel.setWindowIcon(QIcon(self.icon_path)) # sets the panel's icon to the plugin's icon
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget() # creates a container widget to hold the panel's content
        layout = QVBoxLayout(container) # creates a vertical box layout and sets it as the layout for the container widget
        layout.setSpacing(4)
        self.section_style = 'QGroupBox { border: none; font-weight: bold; }'
        self.combo_style = """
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




        self.button_style = "QPushButton { border: 1px solid #ced4da; border-radius: 4px; padding: 6px 12px; background-color: #ffffff } QPushButton:hover { border-color: #3498db; color: #3498db; }"
        
        # PROJECT LABEL
        self.project_label = QLabel(f'💻 Project: {self.project.baseName()}' if self.is_open_project else 'Open an existing QGIS project or save a new one to get started.') # creates a label to display the name of the currently open project, or a message prompting the user to open or save a project if no project is currently open
        font = self.project_label.font()
        font.setBold(True)
        self.project_label.setFont(font)
        layout.addWidget(self.project_label)

        # FOLDER
        self.folder_container = QWidget()
        self.folder_layout = QHBoxLayout(self.folder_container)
        self.folder_layout.setContentsMargins(0, 0, 0, 0)
        self.folder_label = QLabel('📁 Folder:')
        self.folder_layout.addWidget(self.folder_label)

        # FOLDER BUTTON
        self.folder_button = QPushButton(self.project_folder if self.project_folder else 'Select project folder')
        self.folder_button.setStyleSheet(self.button_style)
        self.folder_button.clicked.connect(self._select_folder)
        self.folder_container.setVisible(self.is_open_project) # shows the folder button if a project is open, hides it if no project is open
        self.folder_layout.addWidget(self.folder_button)
        self.folder_layout.addStretch()
        layout.addWidget(self.folder_container)

        # SITES LABEL
        self.sites_label = QLabel('')
        self.sites_label.setVisible(False)
        layout.addWidget(self.sites_label)

        # MODALITIES LABEL
        self.modalities_section = QWidget()
        self.modalities_layout = QVBoxLayout(self.modalities_section)
        self.modalities_layout.setContentsMargins(0, 0, 0, 0)
        self.modalities_label = QLabel('🛰️ Modalities:')
        self.tags_container = QWidget()
        self.tags_layout = QHBoxLayout(self.tags_container)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)

        self.modalities_input = FocusLineEdit()
        self.modalities_input.setPlaceholderText('Enter a modality name (e.g. RGB, thermal, LiDAR)')
        self.modalities_input.textChanged.connect(self._update_modalities_width)
        self.modalities_input.returnPressed.connect(self._on_modality_added)
        self._update_modalities_width()
        
        self.add_modality_btn = QPushButton('+')
        self.add_modality_btn.setFixedSize(24, 24)
        self.add_modality_btn.setCursor(Qt.PointingHandCursor)
        self.add_modality_btn.setStyleSheet("""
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
            }
        """)
        self.add_modality_btn.clicked.connect(self._show_modality_input)
        
        self.modalities_input.setVisible(False)
        
        self.modalities_row = QHBoxLayout()
        self.modalities_row.setContentsMargins(0, 0, 0, 0)
        self.modalities_row.addWidget(self.modalities_label)
        self.modalities_row.addWidget(self.tags_container)
        self.modalities_row.addWidget(self.add_modality_btn)
        self.modalities_row.addStretch()
        
        self.modalities_layout.addLayout(self.modalities_row)
        self.modalities_layout.addWidget(self.modalities_input)
        self.modalities_section.setVisible(False)
        layout.addWidget(self.modalities_section)

        # SITES SECTION
        self.sites_box = QGroupBox('📍 Sites') 
        self.sites_box.setStyleSheet(self.section_style)
        self.sites_box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Maximum)

        self.sites_layout = QVBoxLayout(self.sites_box)
        self.sites_box.setVisible(False)
        layout.addWidget(self.sites_box)

        self.tables_layout = QVBoxLayout()
        self.sites_layout.addLayout(self.tables_layout)

        self.sites_fix_label = QLabel('')
        self.sites_fix_label.setWordWrap(True)
        self.sites_layout.addWidget(self.sites_fix_label)
        self.sites_fix_label.setVisible(False)

        # SETUP SECTION
        self.setup_section = QGroupBox('🛠️ Setup')
        self.setup_section.setStyleSheet(self.section_style)
        self.setup_section.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Maximum)

        self.setup_layout = QVBoxLayout(self.setup_section)
        self.setup_section.setVisible(False)
        layout.addWidget(self.setup_section)

        # SITES DROPDOWN
        self.dropdown_container = QWidget()
        self.dropdown_layout = QHBoxLayout(self.dropdown_container)
        self.dropdown_layout.setContentsMargins(0, 0, 0, 0)

        self.sites_dropdown = QComboBox()
        self.sites_dropdown.setStyleSheet(self.combo_style)
        self.sites_dropdown.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.sites_dropdown.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.dropdown_layout.addWidget(self.sites_dropdown)

        self.roi_done_button = QPushButton('Crop TIFFs to ROIs')
        self.roi_done_button.setStyleSheet(self.button_style)
        self.roi_done_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        self.roi_done_button.clicked.connect(self._on_roi_done_clicked)
        self.dropdown_layout.addWidget(self.roi_done_button)
        self.dropdown_layout.addStretch()
        self.dropdown_container.setVisible(False)
        self.setup_layout.addWidget(self.dropdown_container)

        # PATCH SIZE SELECTION
        self.patch_size_container = QWidget()
        patch_size_layout = QHBoxLayout(self.patch_size_container)
        patch_size_layout.setContentsMargins(0, 0, 0, 0)
        self.patch_size_label = QLabel('Patch size:')
        patch_size_layout.addWidget(self.patch_size_label)

        self.patch_size_input = FocusLineEdit('')
        self.patch_size_input.setFixedWidth(40)
        self.patch_size_input.setFocusPolicy(Qt.StrongFocus)
        patch_size_layout.addWidget(self.patch_size_input)

        self.pixels_label = QLabel('m')
        patch_size_layout.addWidget(self.pixels_label)

        # PATCHIFY BUTTON
        self.patchify_button = QPushButton('Patchify')
        self.patchify_button.setStyleSheet(self.button_style)
        self.patchify_button.clicked.connect(self._patchify)

        self.patchify_button.setVisible(False)
        patch_size_layout.addWidget(self.patchify_button)
        self.patch_size_container.setVisible(False)
        self.setup_layout.addWidget(self.patch_size_container)

        # PATCH SIZE ERROR MESSAGE
        self.patch_size_error = QLabel('')
        self.patch_size_error.setStyleSheet('color: red;')
        self.patch_size_error.setVisible(False)
        patch_size_layout.addWidget(self.patch_size_error)
        patch_size_layout.addStretch()

        # DOMAIN KNOWLEDGE
        self.domain_container = QWidget()
        domain_layout = QVBoxLayout(self.domain_container)
        domain_layout.setContentsMargins(0, 0, 0, 0)
        
        # Header Row: Label + Yes/No Buttons
        domain_header_layout = QHBoxLayout()
        domain_label = QLabel('Domain knowledge:')
        domain_header_layout.addWidget(domain_label)
        
        self.domain_yes = QRadioButton('Yes')
        self.domain_no = QRadioButton('No')
        domain_header_layout.addWidget(self.domain_yes)
        domain_header_layout.addWidget(self.domain_no)
        domain_header_layout.addStretch()
        domain_layout.addLayout(domain_header_layout)
        
        domain_question = QLabel("Are high or low values of any of the modalities associated with the object you're looking for? E.g., high LiDAR values are associated with trees.")
        domain_question.setWordWrap(True)
        domain_layout.addWidget(domain_question)
        
        # Condition selection container (hidden by default)
        self.domain_condition_container = QWidget()
        condition_layout = QHBoxLayout(self.domain_condition_container)
        condition_layout.setContentsMargins(0, 5, 0, 0)
        condition_layout.setSpacing(8)
        
        self.domain_modality_dropdown = QComboBox()
        self.domain_modality_dropdown.setStyleSheet(self.combo_style)
        self.domain_value_dropdown = QComboBox()
        self.domain_value_dropdown.setStyleSheet(self.combo_style)
        self.domain_value_dropdown.addItems(['', 'high', 'low'])
        
        condition_layout.addWidget(QLabel("If"))
        condition_layout.addWidget(self.domain_modality_dropdown)
        condition_layout.addWidget(QLabel("values are"))
        condition_layout.addWidget(self.domain_value_dropdown)
        condition_layout.addStretch()
        
        self.domain_condition_container.setVisible(False)
        domain_layout.addWidget(self.domain_condition_container)
        
        # Toggle visibility and save settings on change
        self.domain_yes.toggled.connect(self._on_domain_knowledge_toggled)
        self.domain_no.toggled.connect(self._save_domain_knowledge)
        self.domain_modality_dropdown.currentTextChanged.connect(self._save_domain_knowledge)
        self.domain_value_dropdown.currentTextChanged.connect(self._save_domain_knowledge)
        
        self.setup_layout.addWidget(self.domain_container)
        self.domain_container.setVisible(False)

        # MODE
        self.mode_container = QWidget()
        mode_layout = QHBoxLayout(self.mode_container)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        self.mode_label = QLabel('Mode:')
        mode_layout.addWidget(self.mode_label)

        self.mode_dropdown = QComboBox()
        self.mode_dropdown.setStyleSheet(self.combo_style)
        self.mode_dropdown.addItems(['Select...', 'Local', 'Remote'])

        self.mode_dropdown.setCurrentIndex(0)
        self.mode_dropdown.currentTextChanged.connect(self._on_mode_changed)
        mode_layout.addWidget(self.mode_dropdown)
        mode_layout.addStretch(1)

        self.mode_container.setVisible(False)
        self.setup_layout.addWidget(self.mode_container)

        # LABELING SECTION
        self.labeling_section = QGroupBox('🏷️ Labeling')
        self.labeling_section.setStyleSheet(self.section_style)
        self.labeling_section.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

        self.labeling_layout = QVBoxLayout(self.labeling_section)
        self.labeling_section.setVisible(False)
        layout.addWidget(self.labeling_section)

        # START LABELING BUTTON
        self.start_labeling_button = QPushButton('Start labeling')
        self.start_labeling_button.setStyleSheet(self.button_style)
        self.start_labeling_button.clicked.connect(self._start_labeling)

        self.start_labeling_button.setVisible(False)
        self.labeling_layout.addWidget(self.start_labeling_button)

        # LABELING INSTRUCTIONS LABEL
        self.labeling_instructions_label = QLabel('Instructions: Label patches by entering values in the "Label" column below<br><span style="color: green;"><b>1 &harr; positive</b></span>, <span style="color: red;"><b>-1 &harr; negative</b></span>, <span style="color: gray;"><b>0 &harr; unlabeled</b></span>')
        self.labeling_instructions_label.setVisible(False)
        self.labeling_layout.addWidget(self.labeling_instructions_label)

        # PROGRESS LABEL
        self.progress_label = QLabel('')
        self.progress_label.setVisible(False)
        self.labeling_layout.addWidget(self.progress_label)

        # PATCH LABELS TABLE
        self.patch_table = QTableWidget()
        self.patch_table.setColumnCount(2)
        self.patch_table.setHorizontalHeaderLabels(['Patch ID', 'Label'])
        self.patch_table.verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
        self.patch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents) # resizes the columns to fit their content
        self.patch_table.horizontalHeader().setStretchLastSection(False) # prevents the second column (label) from stretching to fill the remaining space
        self.patch_table.setVisible(False)
        self.patch_table.itemChanged.connect(self._on_patch_label_changed)
        self.patch_table.itemClicked.connect(self._on_patch_cell_clicked)
        self.labeling_layout.addWidget(self.patch_table)
        
        layout.addStretch(1) # adds a stretchable space at the bottom of the layout to push the content to the top
        container.setObjectName('geolabelContainer')
        container.setStyleSheet("""
            QWidget#geolabelContainer { 
                background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #23cccf, stop: 1 #00ff00); 
            }
            QGroupBox { 
                background-color: rgba(240, 240, 240, 0.8);; 
                border: 1px solid darkgray;
                border-radius: 4px;
                margin-top: 20px;
            }
        """)
        scroll.setWidget(container) # sets the container widget as the main content of the scroll area
        self.panel.setWidget(scroll) # sets the container widget as the main content of the panel
        self.panel.visibilityChanged.connect(self._sync_action_state) # connects the panel's visibility to the icon's checked state so that they stay in sync
        self.interface.addDockWidget(Qt.RightDockWidgetArea, self.panel) # adds the panel to the right side of the interface

        # EVENTS
        if self.is_open_project:
            self._on_project_loaded() # if a project is already open when the plugin is loaded, calls the method to update the project label and related UI elements accordingly
        
        self.project.projectSaved.connect(self._on_project_loaded) # connects the project's saved signal to the method that updates the project label
        self.project.readProject.connect(self._on_project_loaded) # connects the project's read signal to the method that updates the project label
        self.project.cleared.connect(self._on_project_cleared) # connects the project's cleared signal to the method that updates the project label
        self.project.layersAdded.connect(self._on_layer_added) # connects the project's layersAdded signal to update when new layers are added
        self.project.layersRemoved.connect(self._on_layer_removed) # connects the project's layersRemoved signal to update when layers are removed
        self.tree_model = self.interface.layerTreeView().layerTreeModel()
        self.tree_model.rowsInserted.connect(self._on_layer_moved)
        self.tree_model.rowsRemoved.connect(self._on_layer_moved)
        self.tree_model.dataChanged.connect(self._on_tree_data_changed)
        self.panel.installEventFilter(_ResizeFilter(self._update_patches_table_max_height))
        self._update_patches_table_max_height()
    
    def eventFilter(self, obj, event):
        if obj is self.panel and event.type() == QEvent.Resize:
            self._update_patches_table_max_height()

        return False

    def _update_patches_table_max_height(self):
        if not hasattr(self, 'patch_table') or self.patch_table is None:
            return
        
        self.patch_table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.patch_table.setFixedHeight(self.panel.height() - 50)

    def _sync_action_state(self, visible):
        if self.icon:
            self.icon.setChecked(visible)

    def _show_modality_input(self):
        self.modalities_input.setVisible(True)
        self.add_modality_btn.setVisible(False)
        # Short delay to ensure the widget is visible before focusing
        QTimer.singleShot(50, self._focus_modality_input)

    def _focus_modality_input(self):
        window = self.modalities_input.window()
        QApplication.setActiveWindow(window)
        window.raise_()
        window.activateWindow()
        self.modalities_input.setFocus(Qt.MouseFocusReason)

    def _update_modalities_width(self):
        text = self.modalities_input.text()
        if not text:
            text = self.modalities_input.placeholderText()
        
        fm = self.modalities_input.fontMetrics()
        width = fm.horizontalAdvance(text) + 20  # Add some padding for the cursor and margins
        self.modalities_input.setFixedWidth(width)

    def _on_modality_added(self):
        text = self.modalities_input.text().strip()
        if not text:
            self.modalities_input.setVisible(False)
            self.add_modality_btn.setVisible(True)
            return
            
        if text.lower() == 'done':
            self.modalities_input.clear()
            self.modalities_input.setVisible(False)
            self.add_modality_btn.setVisible(True)
            return

        if text not in self.modalities:
            self.modalities.append(text)
            self.modalities_input.clear()
            self.modalities_input.setVisible(False)
            self.add_modality_btn.setVisible(True)
            self._update_modalities_display()
        else:
            self.modalities_input.setVisible(False)
            self.add_modality_btn.setVisible(True)

    def _remove_modality(self, modality):
        if modality in self.modalities:
            self.modalities.remove(modality)
            self._update_modalities_display()

    def _edit_modality(self, modality):
        if modality in self.modalities:
            self.modalities.remove(modality)
            self.modalities_input.setText(modality)
            self.modalities_input.setVisible(True)
            self.modalities_input.setFocus()
            self.add_modality_btn.setVisible(False)
            self._update_modalities_display()

    def _update_modalities_display(self):
        # Clear existing tags
        while self.tags_layout.count():
            child = self.tags_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        
        for modality in self.modalities:
            tag = QWidget()
            tag_layout = QHBoxLayout(tag)
            tag_layout.setContentsMargins(8, 4, 8, 4)
            tag_layout.setSpacing(6)
            tag.setStyleSheet("""
                QWidget { 
                    background-color: #e3f2fd; 
                    border-radius: 12px; 
                    border: 1px solid #90caf9;
                }
                QWidget:hover {
                    background-color: #bbdefb;
                }
            """)
            
            lbl = QLabel(modality)
            lbl.setStyleSheet("border: none; background: transparent; font-weight: 500;")
            lbl.setCursor(Qt.PointingHandCursor)
            lbl.mousePressEvent = lambda e, m=modality: self._edit_modality(m)
            
            btn = QPushButton('×')
            btn.setFixedSize(18, 18)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet("""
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
            btn.clicked.connect(lambda _, m=modality: self._remove_modality(m))
            
            tag_layout.addWidget(lbl)
            tag_layout.addWidget(btn)
            self.tags_layout.addWidget(tag)
        
        self._update_modalities_width()
        
        # Update domain knowledge modality dropdown
        current_domain_modality = self.domain_modality_dropdown.currentText()
        self.domain_modality_dropdown.clear()
        self.domain_modality_dropdown.addItem('')
        self.domain_modality_dropdown.addItems(self.modalities)
        index = self.domain_modality_dropdown.findText(current_domain_modality)
        if index >= 0:
            self.domain_modality_dropdown.setCurrentIndex(index)
        else:
            self.domain_modality_dropdown.setCurrentIndex(0)
        
        self._update_mode_visibility()

        # Save to project scope
        if self.is_open_project:
            QgsExpressionContextUtils.setProjectVariable(self.project, 'modalities', json.dumps(self.modalities))
            self.sites_box.setVisible(bool(self.modalities)) # Update visibility when tags change
            if self.modalities and not self.patch_table.isVisible():
                QTimer.singleShot(0, self._populate_sites_tables)
    
    def _on_tree_data_changed(self, top_left, bottom_right, roles):
        # Group/layer names are edited via DisplayRole/EditRole
        if (roles and Qt.DisplayRole not in roles and Qt.EditRole not in roles) or not self.is_open_project:
            return

        for row in range(top_left.row(), bottom_right.row() + 1):
            idx = self.tree_model.index(row, 0, top_left.parent())
            node = self.tree_model.index2node(idx)  # QgsLayerTreeNode

            if isinstance(node, QgsLayerTreeGroup):
                QTimer.singleShot(0, self._populate_sites_tables)  # refresh UI once
                break
    
    def _on_project_loaded(self):        
        self.is_open_project = True
        self.scope = QgsExpressionContextUtils.projectScope(self.project)
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved
        self.project_label.setText(f'💻 Project: {self.project.baseName()}')
        self.folder_button.setText(self.project_folder if self.project_folder else 'Select project folder') # updates the folder button text with the saved folder path or prompts to select a folder if no path is saved
        self.folder_button.adjustSize()
        self.folder_container.setVisible(True) # shows the folder button when a project is loaded
        patch_size = self.scope.variable('patch_size')
        mode = self.scope.variable('mode')
        
        if patch_size:
            self.patch_size = patch_size
            self.patch_size_input.setText(patch_size)
        
        if mode:
            self.mode = mode
            self.mode_dropdown.setCurrentIndex(self.mode_dropdown.findText(mode))
        
        # Load modalities
        modalities = self.scope.variable('modalities')
        if modalities:
            try:
                self.modalities = json.loads(modalities)
            except json.JSONDecodeError:
                self.modalities = []
        else:
            self.modalities = []

        # Load TIFF modalities
        tiff_modalities = self.scope.variable('tiff_modalities')
        if tiff_modalities:
            try:
                self.tiff_modalities = json.loads(tiff_modalities)
            except json.JSONDecodeError:
                self.tiff_modalities = {}
        else:
            self.tiff_modalities = {}

        self._update_modalities_display()
        
        if self.project_folder:            
            # Filter groups to only those with TIFFs
            all_groups = self.project.layerTreeRoot().findGroups() if self.project.layerTreeRoot() else []
            valid_groups = []
            for group in all_groups:
                has_tiff = False
                for layer_node in group.findLayers():
                    l = layer_node.layer()
                    if isinstance(l, QgsRasterLayer) and l.source().lower().endswith(('.tif', '.tiff')):
                        has_tiff = True
                        break
                if has_tiff:
                    valid_groups.append(group)
            
            self.sites = [group.name() for group in valid_groups]
            self.num_sites = len(self.sites)


            # Load domain knowledge
            domain_enabled = self.scope.variable('domain_enabled')
            if domain_enabled == 'True':
                self.domain_yes.setChecked(True)
                self.domain_condition_container.setVisible(True)
                modality = self.scope.variable('domain_modality')
                value = self.scope.variable('domain_value')
                if modality:
                    self.domain_modality_dropdown.setCurrentText(modality)
                if value:
                    self.domain_value_dropdown.setCurrentText(value)
            elif domain_enabled == 'False':
                self.domain_no.setChecked(True)
                self.domain_condition_container.setVisible(False)
            else:
                # First time or unselected
                self.domain_condition_container.setVisible(False)

            if self.num_sites == 0:
                self.sites_label.setText('🗺️ Create a layer group for each site and add the corresponding TIFF(s).')
            elif self.num_sites == 1:
                self.sites_label.setText(f'🗺️ {self.num_sites} site: {self.sites[0]}')
            elif self.num_sites > 1:
                self.sites_label.setText(f'🗺️ {self.num_sites} sites: {", ".join(self.sites)}')
            
            self.sites_label.setVisible(True)
            self.modalities_section.setVisible(self._are_tiff_layers())

            if self._are_tiff_layers() and not self.patch_table.isVisible() and self.modalities:
                self._populate_sites_tables()
                self._zoom_to_first_tiff()
            
            self._update_mode_visibility()
    
    def _populate_sites_tables(self):
        if getattr(self, 'is_unloaded', False):
            return
            
        try:
            # Clear old widgets from the layout before rebuilding to prevent duplicates
            while self.tables_layout.count():
                child = self.tables_layout.takeAt(0)
                if child.widget():
                    child.widget().deleteLater()
        except (RuntimeError, AttributeError):
            # The plugin panel was closed or reloaded before the timer could finish
            return

        # Filter groups to only those with TIFFs
        all_groups = self.project.layerTreeRoot().findGroups() if self.project.layerTreeRoot() else []
        valid_groups = []
        for group in all_groups:
            has_tiff = False
            for layer_node in group.findLayers():
                l = layer_node.layer()
                if isinstance(l, QgsRasterLayer) and l.source().lower().endswith(('.tif', '.tiff')):
                    has_tiff = True
                    break
            if has_tiff:
                valid_groups.append(group)
        
        self.sites = [group.name() for group in valid_groups]
        self.num_sites = len(self.sites)

        if self.num_sites == 0:
            self.sites_label.setText('🗺️ Create a layer group for each site and add the corresponding TIFF(s).')
        elif self.num_sites == 1:
            self.sites_label.setText(f'🗺️ {self.num_sites} site: {self.sites[0]}')
        elif self.num_sites > 1:
            self.sites_label.setText(f'🗺️ {self.num_sites} sites: {", ".join(self.sites)}')

        self.tiffs = {}
        self.site_tables = {}
        self.selected_bands = {}
        self.resolutions = []
    
        for group in valid_groups:
            site = group.name()
            self.tiffs[site] = []

            self.selected_bands[site] = {}
            site_table = QTableWidget()
            site_table.setStyleSheet("""
                QTableWidget {
                    border: 1px solid #ced4da;
                    border-radius: 4px;
                    background-color: #ffffff;
                    gridline-color: #f1f3f5;
                    font-size: 12px;
                }
                QHeaderView::section {
                    background-color: #f1f3f5;
                    padding: 6px;
                    border: none;
                    border-bottom: 2px solid #dee2e6;
                    border-right: 1px solid #dee2e6;
                    font-weight: bold;
                    color: #495057;
                }
            """)
            headers = ['TIFF name', 'Modality', 'Bands', 'Resolution (m)', 'NaN value']
            site_table.setColumnCount(len(headers))
            site_table.setHorizontalHeaderLabels(headers)
            site_table.verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
            site_table.cellClicked.connect(lambda row, col, table=site_table, site=site: self._on_site_table_cell_clicked(row, col, table, site))
            site_table.cellChanged.connect(lambda row, col, table=site_table, site=site: self._on_site_table_cell_changed(row, col, table, site))
            site_table.setShowGrid(True)
            site_table.setAlternatingRowColors(True)
            site_table.setStyleSheet(site_table.styleSheet() + "QTableWidget { alternate-background-color: #fafbfc; }")
            site_table.blockSignals(True)

            for layer_node in group.findLayers():
                layer = layer_node.layer()

                if isinstance(layer, QgsRasterLayer):
                    if layer.source().lower().endswith(('.tif', '.tiff')):
                        self.tiffs[site].append(layer)
                        provider = layer.dataProvider()
                        tiff_name = layer.name()
                        num_bands = layer.bandCount()
                        resolution = str(round(layer.rasterUnitsPerPixelX(), 2))

                        if resolution not in self.resolutions:
                            self.resolutions.append(float(resolution))

                        nan_value = int(provider.sourceNoDataValue(1)) if provider.sourceHasNoDataValue(1) else 'None'
                        
                        if nan_value != 'None':
                            provider.setUseSourceNoDataValue(1, True)
                            provider.setUserNoDataValue(1, [QgsRasterRange(nan_value, nan_value)])
                            layer.triggerRepaint()
                        
                        rows = layer.height()
                        cols = layer.width()

                        row = site_table.rowCount()
                        site_table.insertRow(row)
                        site_table.setItem(row, 0, QTableWidgetItem(tiff_name))

                        # MODALITY POPULATION
                        source = layer.source()
                        found_modality = self.tiff_modalities.get(source)
                        
                        if not found_modality:
                            found_modality = next((m for m in self.modalities if m.lower() in tiff_name.lower()), None)
                            if found_modality:
                                self.tiff_modalities[source] = found_modality
                                # Save immediately if detected
                                if self.is_open_project:
                                    QgsExpressionContextUtils.setProjectVariable(self.project, 'tiff_modalities', json.dumps(self.tiff_modalities))

                        if found_modality:
                            item = QTableWidgetItem(found_modality)
                            item.setTextAlignment(Qt.AlignCenter)
                            site_table.setItem(row, 1, item)
                        else:
                            combo = QComboBox()
                            combo.setStyleSheet(self.combo_style)
                            combo.addItem('')
                            combo.addItems(self.modalities)
                            combo.currentTextChanged.connect(lambda text, r=row, t=site_table, s=site: self._on_modality_selected_in_table(text, r, t, s))
                            site_table.setCellWidget(row, 1, combo)

                        site_table.setCellWidget(row, 2, self._make_bands_checkboxes(site, tiff_name, row, num_bands)) # creates a cell widget with checkboxes for each band in the TIFF layer
                        site_table.setItem(row, 3, QTableWidgetItem(resolution))
                        site_table.setItem(row, 4, QTableWidgetItem(str(nan_value)))
    
            if site_table.rowCount() > 0:
                site_table.resizeRowsToContents()
                site_table.resizeColumnsToContents()
                site_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                site_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                site_table.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

                table_width = site_table.verticalHeader().width() + site_table.horizontalHeader().length() + 2 * site_table.frameWidth()
                table_height = site_table.verticalHeader().length() + site_table.horizontalHeader().height() + 2 * site_table.frameWidth()
                
                for r in range(site_table.rowCount()):
                    for c in range(site_table.columnCount()):
                        item = site_table.item(r, c)
                        
                        if item is not None:
                            item.setTextAlignment(Qt.AlignCenter)
                            item.setFlags(item.flags() & ~Qt.ItemIsEditable)  # makes all cells read-only

                site_table.setFixedSize(table_width, table_height)
                self.site_tables[site] = site_table
                
                site_label = QLabel(site)
                site_label.setStyleSheet("font-weight: bold; color: #2c3e50; margin-top: 2px; margin-bottom: 2px;")
                self.tables_layout.addWidget(site_label)
                self.tables_layout.addWidget(site_table)

        if self._are_tiff_layers():
            self.modalities_section.setVisible(True)
            self.sites_box.setVisible(bool(self.modalities))
            self.sites_box.adjustSize()
            self._check_setup_visibility()
            self._check_tiffs_no_data()
        else:
            self.modalities_section.setVisible(False)
            self.sites_box.setVisible(False)
            self.setup_section.setVisible(False)
            self.sites_label.setText('🗺️ Create a layer group for each site and add the corresponding TIFF(s).')
            self.patch_size_container.setVisible(False)
            self.domain_container.setVisible(False)
    
    def _on_project_cleared(self):
        self.is_open_project = False
        self.project_label.setText('Open an existing QGIS project or save a new one to get started.')
        self.folder_container.setVisible(False) # shows the folder button when a project is loaded
        self.sites_label.setVisible(False)
        self.patch_size_container.setVisible(False)
        self.patchify_button.setVisible(False)
        self.domain_container.setVisible(False)
        self.modalities = []
        self.tiff_modalities = {}
        self._update_modalities_display()
    
    def _select_folder(self):
        self.project_folder = QFileDialog.getExistingDirectory(self.panel, 'Select project folder', self.project.fileName()) # opens a dialog to select a folder, starting in the directory of the currently open project

        if self.project_folder:
            self.project.writeEntry('GeoLABEL', 'project_folder', self.project_folder) # saves the folder path to the project settings
            self._on_project_loaded() # reloads the project to update the UI with the new folder path and related elements
    
    def _make_bands_checkboxes(self, site, tiff_name, row, band_count):
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(6)

        self.selected_bands[site][tiff_name] = list(range(1, band_count + 1)) # default: all bands selected

        for band in range(1, band_count + 1):
            cb = QCheckBox(str(band))  # label is band number
            cb.setChecked(True)
            cb.stateChanged.connect(lambda state, site=site, tiff_name=tiff_name, band=band: self._on_band_checkbox_changed(site, tiff_name, band, state))
            layout.addWidget(cb)

        layout.addStretch(1)

        return container

    def _on_band_checkbox_changed(self, site, tiff_name, band, state):
        current = set(self.selected_bands[site][tiff_name])

        if state == Qt.Checked:
            current.add(band)
        else:
            current.discard(band)

        self.selected_bands[site][tiff_name] = sorted(current)

    def _check_tiffs_no_data(self):
        self.tiffs_missing_nan = {site: [[i, tiff.name()] for i, tiff in enumerate(self.tiffs[site]) if not tiff.dataProvider().sourceHasNoDataValue(1)] for site in self.sites}
        self.sites_fix_label.setVisible(True)

        for site in self.sites:
            if len(self.tiffs_missing_nan[site]) > 0:
                for i, tiff in enumerate(self.tiffs[site]):
                    if tiff.name() in [tiff_name for _, tiff_name in self.tiffs_missing_nan[site]]:
                        with rasterio.open(tiff.source()) as src:
                            rec_val = src.read(1, window=rasterio.windows.Window(0, 0, 1, 1))[0, 0]

                        self.sites_fix_label.setText(f'{tiff.name()} does not have a defined no data value. Enter a no data value to continue. Recommended: {rec_val}.')
                        self.sites_fix_label.setVisible(True)
                        table = self.site_tables[site]
                        cell = table.item(i, 4)
                        cell.setBackground(light_red)
                        cell.setFlags(cell.flags() | Qt.ItemIsEditable)
                        table.blockSignals(False)
                        QTimer.singleShot(100, lambda: (table.activateWindow(), table.setFocus(), table.setCurrentItem(cell)))
                        return

        self.sites_fix_label.setVisible(False)
        self.sites_dropdown.clear()
        self.sites_dropdown.addItem(roi_prompt)
        self.sites_dropdown.addItems(self.sites)
        self.sites_dropdown.setCurrentIndex(0)
        fm = QFontMetrics(self.sites_dropdown.font())
        texts = [roi_prompt, *self.sites]
        popup_width = max(fm.horizontalAdvance(t) for t in texts) + 35
        self.sites_dropdown.setMinimumWidth(popup_width)
        self.sites_dropdown.setMaximumWidth(popup_width)
        self.sites_dropdown.view().setMinimumWidth(popup_width)
        self.sites_dropdown.currentTextChanged.connect(self._on_site_selected)
        self.dropdown_container.setVisible(True)
        self.patch_size_container.setVisible(True)
        self.patchify_button.setVisible(True)

        all_patches_geojsons_exist = True

        for site in self.sites:
            group = self.project.layerTreeRoot().findGroup(site)
            patches_geojson_found = False

            for tree_layer in group.findLayers():
                if tree_layer.layer().name() == f'{site}_patches':
                    patches_geojson_found = True
                    break
            
            if not patches_geojson_found:
                all_patches_geojsons_exist = False
                break
        
        current_batch_patches = self.scope.variable('current_batch_patches')
        self.current_batch_patches = json.loads(current_batch_patches) if current_batch_patches else []
        current_batch_labels = self.scope.variable('current_batch_labels')
        self.current_batch_labels = json.loads(current_batch_labels) if current_batch_labels else []
        current_idx_in_batch = self.scope.variable('current_idx_in_batch')
        self.current_idx_in_batch = int(current_idx_in_batch) if current_idx_in_batch else 0
        current_batch = self.scope.variable('current_batch')
        self.current_batch = int(current_batch) if current_batch else 0
        QgsMessageLog.logMessage(f'Current batch patches loaded: {self.current_batch_patches}', 'GeoLABEL')
        QgsMessageLog.logMessage(f'Current batch labels loaded: {self.current_batch_labels}', 'GeoLABEL')
        QgsMessageLog.logMessage(f'Current index in batch loaded: {self.current_idx_in_batch}', 'GeoLABEL')
        QgsMessageLog.logMessage(f'Current batch number loaded: {self.current_batch}', 'GeoLABEL')
        self.patches_labeled = []

        if all_patches_geojsons_exist:
            self.domain_container.setVisible(True)
            self._update_mode_visibility()
            self.site_patch_ids = {site: [] for site in self.sites}
            self.site_patch_layers = {site: None for site in self.sites}
            self.num_patches = 0

            for site in self.sites:
                group = self.project.layerTreeRoot().findGroup(site)

                for tree_layer in group.findLayers():
                    layer = tree_layer.layer()

                    if layer.name() == f'{site}_patches':
                        patches = list(layer.getFeatures())
                        self.site_patch_ids[site].extend([patch['patch_id'] for patch in patches])
                        self.site_patch_layers[site] = layer
                        self.num_patches += len(patches)
                QgsMessageLog.logMessage(f'Patches loaded for site {site}: {len(self.site_patch_ids[site])}', 'GeoLABEL')

            self.patch_ids = range(self.num_patches)
            QgsMessageLog.logMessage(f'Total patches loaded: {self.num_patches}', 'GeoLABEL')
        
            for site in self.sites:
                group = self.project.layerTreeRoot().findGroup(site)

                for tree_layer in group.findLayers():
                    layer = tree_layer.layer()

                    if layer.name() == f'{site}_patches':
                        for patch in layer.getFeatures():
                            patch_label = patch['label']

                            if patch_label != 0:
                                patch_id = patch['patch_id']
                                self.patches_labeled.append(patch_id)

            self._populate_patch_table()

    def _on_modality_selected_in_table(self, text, row, table, site):
        if text != '':
            # Update and save association
            layer = self.tiffs[site][row]
            self.tiff_modalities[layer.source()] = text
            if self.is_open_project:
                QgsExpressionContextUtils.setProjectVariable(self.project, 'tiff_modalities', json.dumps(self.tiff_modalities))

            table.blockSignals(True)
            table.removeCellWidget(row, 1)
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignCenter)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            table.setItem(row, 1, item)
            table.blockSignals(False)
            table.resizeColumnsToContents()
            self._check_setup_visibility()

    def _check_setup_visibility(self):
        if not self._are_tiff_layers():
            self.setup_section.setVisible(False)
            return

        all_have_modality = True
        for site, layers in self.tiffs.items():
            for layer in layers:
                if layer.source() not in self.tiff_modalities:
                    all_have_modality = False
                    break
            if not all_have_modality:
                break
        
        self.setup_section.setVisible(all_have_modality)

    def _on_domain_knowledge_toggled(self, enabled):
        self.domain_condition_container.setVisible(enabled)
        self._save_domain_knowledge()

    def _save_domain_knowledge(self):
        if self.is_open_project:
            val = ''
            if self.domain_yes.isChecked():
                val = 'True'
            elif self.domain_no.isChecked():
                val = 'False'
            
            if val:
                QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_enabled', val)
            
            QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_modality', self.domain_modality_dropdown.currentText())
            QgsExpressionContextUtils.setProjectVariable(self.project, 'domain_value', self.domain_value_dropdown.currentText())
        
        self._update_mode_visibility()

    def _update_mode_visibility(self):
        # Mode only appears if patches are ready
        all_patches_exist = True
        for site in self.sites:
            group = self.project.layerTreeRoot().findGroup(site)
            found = False
            if group:
                for tl in group.findLayers():
                    if tl.layer().name() == f'{site}_patches':
                        found = True
                        break
            if not found:
                all_patches_exist = False
                break
        
        if not all_patches_exist:
            self.mode_container.setVisible(False)
            return

        # Show mode if: No is picked OR Yes is picked + modality + value are set
        show = False
        if self.domain_no.isChecked():
            show = True
        elif self.domain_yes.isChecked():
            mod = self.domain_modality_dropdown.currentText()
            val = self.domain_value_dropdown.currentText()
            if mod != '' and val != '':
                show = True
        
        self.mode_container.setVisible(show)

    def _on_site_table_cell_changed(self, row, column, table, site):

        if column != 4:
            return
        
        table.blockSignals(True)
        item = table.item(row, column)
        value = item.text()

        if not float(value).is_integer():
            item.setText('None')
            table.blockSignals(False)  # Unblock signals after reverting
            return

        value = int(float(value))
        tiff_layer = self.tiffs[site][row]

        with rasterio.open(tiff_layer.source(), 'r+') as src:
            src.nodata = value
        
        provider = tiff_layer.dataProvider()

        for band in range(1, provider.bandCount() + 1):
            provider.setUseSourceNoDataValue(band, True)
            provider.setUserNoDataValue(band, [QgsRasterRange(value, value)])

        tiff_layer.dataProvider().reloadData()
        tiff_layer.triggerRepaint()
        self.interface.mapCanvas().refresh()
        item.setBackground(Qt.white)  # reset background color after editing
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        table.clearSelection()
        self.tiffs_missing_nan[site] = [entry for entry in self.tiffs_missing_nan[site] if entry[0] != row] # removes the TIFF from the list of TIFFs missing no data values for that site
        QgsMessageLog.logMessage(f'Cell changed at row {row}, column {column}: {item.text()}', 'GeoLABEL')
        self._check_tiffs_no_data()

    def _on_site_selected(self, site):
        if not site or site == roi_prompt:
            return
        
        root = self.project.layerTreeRoot()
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
            group.addLayer(layer)
            self.interface.setActiveLayer(layer)
            self.interface.layerTreeView().setCurrentLayer(layer)
            layer.startEditing()

            for f in layer.getFeatures():
                layer.deleteFeature(f.id())

            QTimer.singleShot(100, lambda: self.interface.actionAddFeature().trigger())

    def _on_roi_done_clicked(self):
        # Save and stop editing any open ROI layers first
        for layer in self.project.mapLayers().values():
            if layer.name().endswith('_ROI') and layer.isEditable():
                layer.commitChanges()
        
        for site in self.sites:            
            QgsMessageLog.logMessage(f'Processing site: {site}', 'GeoLABEL')
            group = self.project.layerTreeRoot().findGroup(site)
            roi_layer = None

            for tree_layer in group.findLayers():
                if tree_layer.layer().name() == f'{site}_ROI':
                    roi_layer = tree_layer.layer()
                    break
            
            if not roi_layer:
                continue

            polygon = json.loads(next(roi_layer.getFeatures()).geometry().asJson())

            for tiff_layer in self.tiffs[site]:
                QgsMessageLog.logMessage(f'Applying ROI mask to TIFF layer: {tiff_layer.name()}', 'GeoLABEL')
                path = tiff_layer.source()

                with rasterio.open(path, 'r+') as src:
                    for _, window in src.block_windows(1):
                        data = src.read(window=window)
                        mask = rasterio.features.geometry_mask([polygon], out_shape=(window.height, window.width), transform=src.window_transform(window), invert=False)

                        for band in range(src.count):
                            data[band][mask] = src.nodata
                        
                        src.write(data, window=window)
                
                tiff_layer.dataProvider().reloadData()
                tiff_layer.triggerRepaint()
        
        self.interface.mapCanvas().refresh()

    def _are_tiff_layers(self):
        root = self.project.layerTreeRoot()
        if not root:
            return False
            
        for group in root.findGroups():
            for layer_node in group.findLayers():
                layer = layer_node.layer()
                if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                    return True
        return False

    def _zoom_to_first_tiff(self):
        layers = self.project.mapLayers()
        for layer in layers.values():
            if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                canvas = self.interface.mapCanvas()
                canvas.setExtent(layer.extent())
                canvas.refresh()
                break

    def _on_layer_added(self):
        if self.is_open_project:
            self.modalities_section.setVisible(self._are_tiff_layers())
            QTimer.singleShot(100, self._populate_sites_tables)

    def _on_layer_removed(self):
        if self.is_open_project:
            self.modalities_section.setVisible(self._are_tiff_layers())
            QTimer.singleShot(100, self._populate_sites_tables)
            self.sites_dropdown.clear()
            self.sites_dropdown.addItem(roi_prompt)
            self.sites_dropdown.addItems(self.sites)
    
    def _on_layer_moved(self, parent, first, last): 
        # Use a QTimer to debounce the signals and update after the move is complete
        try:
            self._move_timer.stop()
        except AttributeError:
            pass
        
        if self.is_open_project:
            self._move_timer = QTimer()
            self._move_timer.setSingleShot(True)
            self._move_timer.timeout.connect(self._populate_sites_tables)
            self._move_timer.start(100)
    
    def _patchify(self):
        patch_size = self.patch_size_input.text().strip()

        try:
            patch_size = float(patch_size)

            if patch_size <= 0 or any((patch_size / res) % 1 != 0 for res in self.resolutions):
                if patch_size <= 0:
                    self.patch_size_error.setText('Patch size must be positive.')
                else:
                    self.patch_size_error.setText('Patch size must be divisible by all resolutions.')

                self.patch_size_error.setVisible(True)
                return
        except:
            self.patch_size_error.setText('Patch size must be a number.')
            self.patch_size_error.setVisible(True)
            return

        self.patch_size_error.setVisible(False)
        self.patch_size = float(patch_size)
        QgsExpressionContextUtils.setProjectVariable(self.project, 'patch_size', str(self.patch_size))
        self.site_patch_ids = {site: [] for site in self.sites} # initializes a dictionary to store patch IDs for each site separately
        self.site_patch_layers = {site: None for site in self.sites} # initializes a dictionary to store the patch layers for each site separately
        patch_renderer = self._create_patch_renderer() # creates a QgsCategorizedSymbolRenderer to style the patches based on their labels (e.g., different colors for positive, negative, and unlabeled patches)
        QgsExpressionContextUtils.removeProjectVariable(self.project, 'focused_patch_id') # removes any existing focused patch variable to reset the state before patchification
        # self.patch_size_label.setText(f'Patch size used for patchification: {self.patch_size} m')
        # self.pixels_label.setVisible(False)  # hides the 'pixels' label after patchification since the patch size is now fixed and displayed in the patch_size_label
        next_patch_id = 0 # initializes patch ID counter to ensure unique IDs across all sites

        for site in self.sites:
            for tiff_layer in self.tiffs[site]:
                path = tiff_layer.source().split('|')[0]

                with rasterio.open(path, 'r+') as src:
                    masked = src.read(masked=True)  # masked by nodata
                    window = get_data_window(masked)

                    if window.width == src.width and window.height == src.height:
                        continue  # nothing to crop

                    data = src.read(window=window)
                    transform = src.window_transform(window)
                    profile = src.profile.copy()
                    profile.update(height=window.height, width=window.width, transform=transform)

                # write cropped copy, then replace original
                tmp_path = path + '.tmp.tif'
                with rasterio.open(tmp_path, 'w', **profile) as dst:
                    dst.write(data)

                os.replace(tmp_path, path)

                tiff_layer.dataProvider().reloadData()
                tiff_layer.triggerRepaint()

            group = self.project.layerTreeRoot().findGroup(site)
            extent = None

            for tree_layer in group.findLayers():
                layer = tree_layer.layer()

                if layer.name() == f'{site}_ROI':
                    extent = layer.extent()
            
            if not extent:
                extent = QgsRectangle(self.tiffs[site][0].extent())

                for tiff in self.tiffs[site][1:]:
                    extent.combineExtentWith(tiff.extent())

            # Create features for each patch
            features = []
            y = extent.yMaximum()  # Start from top

            while y > extent.yMinimum():
                x = extent.xMinimum()  # Start from left
        
                while x < extent.xMaximum():
                    rect = QgsRectangle(x, y - self.patch_size, x + self.patch_size, y)
                    feature = QgsFeature()
                    feature.setGeometry(QgsGeometry.fromRect(rect))
                    features.append(feature)
                    x += self.patch_size

                y -= self.patch_size
            
            features = self._remove_no_data_patches(site, features) # removes patches that fall entirely within no data areas by checking the raster values for each patch and only keeping those that contain valid data
            
            for i, feature in enumerate(features):
                feature.setAttributes([next_patch_id + i, 0])  # [patch_id, label]
            
            self.site_patch_ids[site] = list(range(next_patch_id, next_patch_id + len(features))) # stores the patch IDs for the current site in the site_patch_ids dictionary
            next_patch_id += len(features)
            QgsMessageLog.logMessage(f'Generated {len(features)} patches for site: {site}', 'GeoLABEL')

            # Create fields
            fields = QgsFields()
            fields.append(QgsField(name='patch_id', type=QMetaType.Type.Int, typeName='integer'))
            fields.append(QgsField(name='label', type=QMetaType.Type.Int, typeName='integer'))  # Field to store labels (e.g., 0 for unlabeled, 1 for positive, -1 for negative)
            
            # Create memory layer
            layer = QgsVectorLayer(f'Polygon?crs={self.tiffs[site][0].crs().authid()}', 'temp', 'memory')
            provider = layer.dataProvider()
            provider.addAttributes(fields)
            layer.updateFields()
            provider.addFeatures(features)
            
            # Save to GeoJSON
            self.patch_geojson_path = os.path.join(self.project_folder, f'{site}_patches.geojson')
            save_options = QgsVectorFileWriter.SaveVectorOptions()
            save_options.driverName = 'GeoJSON'
            save_options.fileEncoding = 'UTF-8'

            for tree_layer in group.findLayers():
                if tree_layer.layer().name() == f'{site}_patches':
                    group.removeLayer(tree_layer.layer()) # removes any existing patches layer for the site to prevent duplicates and ensure the latest patchification is displayed
            
            QgsVectorFileWriter.writeAsVectorFormatV3(layer, self.patch_geojson_path, QgsCoordinateTransformContext(), save_options)
            layer = QgsVectorLayer(self.patch_geojson_path, f'{site}_patches', 'ogr') # adds the layer to QGIS
            self.site_patch_layers[site] = layer # stores the reference to the patches layer for the site in the site_patch_layers dictionary for later use in labeling and table population
            self.site_patch_layers[site].setRenderer(patch_renderer)
            self.site_patch_layers[site].triggerRepaint()
            self.project.addMapLayer(layer, False)
            group.insertLayer(0, layer)
            self.interface.setActiveLayer(layer) # sets the newly created patches layer as the active layer in QGIS

        # self.interface.mapCanvas().setSelectionColor(Qt.yellow) # sets the selection color to yellow for better visibility of selected patches
        # self.patches_layer.selectionChanged.connect(self._on_patch_selected) # connects to the signal that is emitted when a patch is selected in the map canvas
        # self.identify_tool = QgsMapToolIdentifyFeature(self.interface.mapCanvas(), self.patches_layer) # creates a map tool that allows the user to click on patches in the map canvas to select them
        # self.identify_tool.featureIdentified.connect(self._on_patch_selected) # connects the featureIdentified signal of the identify tool to the method that handles patch selection
        # self.interface.mapCanvas().setMapTool(self.identify_tool) # sets the identify tool as the active map tool so that the user can click on patches to select them
        self.num_patches = next_patch_id # stores the total number of patches generated across all sites to keep track of progress and for use in labeling and table population
        self.patch_ids = range(self.num_patches) # stores the list of patch IDs for easy reference when updating labels based on user input in the table
        QgsMessageLog.logMessage(f'Total patches generated across all sites: {len(self.patch_ids)}', 'GeoLABEL')
        self._populate_patch_table() # populates the patch table with the generated patches and their initial labels for the user to start labeling

    def _remove_no_data_patches(self, site, features):
        filtered_features = []
        open_tiffs = [rasterio.open(tiff_layer.source().split('|')[0]) for tiff_layer in self.tiffs[site]] # opens all TIFF layers for the site using rasterio and stores the open dataset objects in a list for efficient access during patch filtering

        for feature in features:
            bbox = feature.geometry().boundingBox()
            keep_patch = False

            for src in open_tiffs:                
                window = rasterio.windows.from_bounds(bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum(), src.transform)
                masks = src.read_masks(window=window, boundless=True)
                valid_mask = np.any(masks > 0, axis=0)
                valid_ratio = np.count_nonzero(valid_mask) / valid_mask.size

                if valid_ratio >= 0.5:
                    keep_patch = True
                    break

            if keep_patch:
                filtered_features.append(feature)
        
        for src in open_tiffs:
            src.close()

        return filtered_features

    def _populate_patch_table(self):
        self.labeling_section.adjustSize()
        self.num_batches = math.ceil(self.num_patches / 8) # batch size 8
        QgsMessageLog.logMessage(f'Total patches generated across all sites: {self.num_patches}', 'GeoLABEL')
        QgsMessageLog.logMessage(f'Number of batches to label (batch size 8): {self.num_batches}', 'GeoLABEL')

        self.patchify_button.setVisible(False)
        self._update_mode_visibility()

        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {len(self.patches_labeled)}/{self.num_patches}')
        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when populating the table
        self.patch_table.setRowCount(self.num_patches)
        self.patch_id_to_fid = {} # dictionary to map patch_id to feature internal ID for easy updates later
        QgsMessageLog.logMessage(f'Populating patch table with {self.num_patches} patches', 'GeoLABEL')

        for site in self.sites:
            site_patches = list(self.site_patch_layers[site].getFeatures())

            for patch in site_patches:
                patch_id = patch['patch_id']
                label = patch['label']
                self.patch_id_to_fid[patch_id] = patch.id() # store the mapping of patch_id to feature ID
                id_cell = QTableWidgetItem(str(patch_id))
                id_cell.setFlags(id_cell.flags() ^ Qt.ItemIsEditable)  # makes patch_id column read-only
                self.patch_table.setItem(patch_id, 0, id_cell)
                label_cell = QTableWidgetItem(str(label))
                self.patch_table.setItem(patch_id, 1, label_cell)
                self._set_patch_row_color(patch_id, label)  # sets the initial row color based on the label value
        
        self.patch_table.blockSignals(False)  # Unblock signals after populating the table
        self.patch_table.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Expanding)
        self.patch_table.resizeColumnsToContents() # Shrink table to content width
        total_width = self.patch_table.verticalHeader().width()
        total_width += self.patch_table.horizontalHeader().length()
        total_width += self.patch_table.frameWidth() * 2
        total_width += self.patch_table.verticalScrollBar().sizeHint().width()
        self.patch_table.setFixedWidth(total_width)
        self._update_patches_table_max_height() # Adjust the maximum height of the patch table based on the number of patches and available space in the panel
        self.labeling_section.adjustSize()

    def _on_mode_changed(self, text):
        self.mode = text
        QgsExpressionContextUtils.setProjectVariable(self.project, 'mode', str(self.mode))
        self.start_labeling_button.setVisible(True)
        self.labeling_section.setVisible(True)

    def _start_labeling(self):
        self.start_labeling_button.setVisible(False)
        self.progress_label.setVisible(True)
        self.labeling_instructions_label.setVisible(True)
        self.patch_table.setVisible(True)
        self._start_docker_container()
        self._get_batch() # loads the first batch of patches to label
    
    def _start_docker_container(self):
        self._stop_geolabel_container()
        docker_run_command = [self.docker_path, 'run', '-d', '--name', 'geolabel', '-v', f'{self.project_folder}:/frontend', 'geolabel', 'tail', '-f', '/dev/null'] # starts a docker container that runs in the background from the geolabel image and keeps it running indefinitely
        result = subprocess.run(docker_run_command, capture_output=True, text=True, check=True)
        QgsMessageLog.logMessage(f'Docker container started with ID {result.stdout.strip()}', 'GeoLABEL')

    def _stop_geolabel_container(self):
        docker_check_running_command = [self.docker_path, 'ps', '-q', '-f', 'name=geolabel'] # checks if any docker containers with 'geolabel' in their name are currently running
        result = subprocess.run(docker_check_running_command, capture_output=True, text=True, check=True)

        if result.stdout.strip(): # if there is any output, it means there are running containers with 'geolabel' in their name
            QgsMessageLog.logMessage('Stopping existing GeoLABEL Docker container(s)...', 'GeoLABEL')
            docker_command = [self.docker_path, 'rm', '-f', 'geolabel'] 
            subprocess.run(docker_command, capture_output=True, text=True, check=True)
    
    def _get_site_for_patch(self, patch_id):
        for site in self.sites:
            if patch_id in self.site_patch_ids[site]:
                return site

    def _on_patch_label_changed(self, item):
        text = item.text().strip()
        valid_values = ['-1', '0', '1']
        
        if text not in valid_values:
            last_valid = item.data(Qt.UserRole)
            self.patch_table.blockSignals(True)  # Block signals to prevent infinite loop when reverting to last valid value
            item.setText(str(last_valid) if last_valid is not None else '0') # reverts to last valid value or default to '0'
            self.patch_table.blockSignals(False)  # Unblock signals after reverting
            return

        patch_id = int(self.patch_table.item(item.row(), 0).text())
        QgsMessageLog.logMessage(f'Label changed for patch ID {patch_id}: {text}', 'GeoLABEL')
        label_value = int(item.text())
        self._set_patch_row_color(item.row(), label_value)  # updates the row color based on the label value (green for positive, red for negative, default for unlabeled)

        if label_value == 0:
            return

        self.patches_labeled.append(patch_id)
        QgsMessageLog.logMessage(f'Patches labeled so far: {self.patches_labeled}', 'GeoLABEL')
        self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {len(self.patches_labeled)}/{self.num_patches}')
        self.patch_table.blockSignals(True)  # Block signals to prevent infinite loop when reverting to last valid value
        item.setData(Qt.UserRole, label_value) # stores the last valid value in UserRole data
        self.patch_table.blockSignals(False)  # Unblock signals after reverting
        fid = self.patch_id_to_fid[patch_id]
        site = self._get_site_for_patch(patch_id)
        self.site_patch_layers[site].startEditing()
        self.site_patch_layers[site].changeAttributeValue(fid, 1, label_value)  # update the 'label' field (index 1) of the corresponding feature in the layer
        self.site_patch_layers[site].commitChanges()
        self.site_patch_layers[site].triggerRepaint()
        self._remove_highlight(patch_id)

        # advance to next patch in batch
        if patch_id not in self.current_batch_patches:
            self.current_batch_patches.pop()
            self.current_batch_patches.insert(self.current_idx_in_batch, patch_id)
        
        QgsMessageLog.logMessage(f'Batch IDs: {self.current_batch_patches}', 'GeoLABEL')
        self.current_batch_labels.append(label_value)
        QgsMessageLog.logMessage(f'Batch labels: {self.current_batch_labels}', 'GeoLABEL')
        self.current_idx_in_batch += 1
        self._save_labeling_progress() # saves the current batch and index to the project settings to preserve state across sessions

        if self.current_idx_in_batch < len(self.current_batch_patches):
            self._focus_patch(self.current_batch_patches[self.current_idx_in_batch])
        else:
            self.current_batch += 1
            self.current_idx_in_batch = 0
            self.current_batch_patches = []
            self.progress_label.setText(f'Progress: Batch {self.current_batch+1}/{self.num_batches}, Patch {len(self.patches_labeled)}/{self.num_patches}')

            if self.current_batch < self.num_batches:
                self._get_batch()  # load the next batch of patches to label
    
    def _set_patch_row_color(self, row, label_value):
        if label_value == 1:
            bg = QColor(200, 255, 200)   # light green
        elif label_value == -1:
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

    def _get_batch(self):
        QgsMessageLog.logMessage(f'Current batch patches: {self.current_batch_patches}', 'GeoLABEL')
        if not self.current_batch_patches:
            unlabeled_patches = [pid for pid in self.patch_ids if pid not in self.patches_labeled]

            with open(os.path.join(self.project_folder, 'unlabeled_patches.json'), 'w') as f:
                json.dump(unlabeled_patches, f)

            docker_get_batch_command = [self.docker_path, 'exec', 'geolabel', 'python', 'get_batch.py']
            result = subprocess.run(docker_get_batch_command, capture_output=True, text=True)
            self.current_batch_patches = json.loads(result.stdout.strip())
            self.current_batch_labels = []
            self.current_idx_in_batch = 0

        QgsMessageLog.logMessage(f'Current batch patch IDs: {self.current_batch_patches}', 'GeoLABEL')
        self._save_labeling_progress() # saves the current batch and index to the project settings to preserve state across sessions
        self._focus_patch(self.current_batch_patches[self.current_idx_in_batch])  # Focus on the first patch in the batch
    
    def _save_labeling_progress(self):
        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch_patches', json.dumps(self.current_batch_patches)) # saves the current batch of patches to the project settings to preserve state across sessions
        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch_labels', json.dumps(self.current_batch_labels)) # saves the current batch of labels to the project settings to preserve state across sessions
        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_idx_in_batch', str(self.current_idx_in_batch)) # saves the current index in batch to the project settings to preserve state across sessions
        QgsExpressionContextUtils.setProjectVariable(self.project, 'current_batch', str(self.current_batch)) # saves the current batch number to the project settings to preserve state across sessions

    def _focus_patch(self, patch_id):
        QgsMessageLog.logMessage(f'Focusing on patch ID: {patch_id}', 'GeoLABEL')
        # fid = self.patch_id_to_fid[patch_id]
        # feature = self.patches.getFeature(fid)
        # feature = self.patches[patch_id] # retrieves the feature for the patch ID from the patches list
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
        QgsExpressionContextUtils.setProjectVariable(self.project, 'focused_patch_id', feature['patch_id']) # sets the focused patch ID variable for the data-defined renderer
        self.site_patch_layers[site].triggerRepaint()

    def _create_patch_renderer(self):
        def _outline_symbol(color, level):
            # sym = QgsSymbol.defaultSymbol(self.patches_layer.geometryType()) # creates a default symbol for the geometry type of the patches layer (which is polygon)
            sym = QgsSymbol.defaultSymbol(QgsWkbTypes.PolygonGeometry)
            sym.setColor(Qt.transparent)
            symbol_layer = sym.symbolLayer(0)
            symbol_layer.setStrokeColor(color)
            symbol_layer.setStrokeWidth(0.5)
            symbol_layer.setRenderingPass(level)
            symbol_layer.setDataDefinedProperty(symbol_layer.Property.StrokeColor, QgsProperty.fromExpression(f"if(\"patch_id\" = @focused_patch_id, 'blue', '{QColor(color).name()}')")) # adds data-defined stroke color that checks for focused patch

            return sym
    
        root_rule = QgsRuleBasedRenderer.Rule(None)

        # Gray patches (drawn first, on bottom)
        gray_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.gray, 0))
        gray_rule.setFilterExpression('"label" = 0')
        gray_rule.setLabel('Unlabeled (0)')
        root_rule.appendChild(gray_rule)

        # Focused unlabeled patch as child of gray (hidden from top-level legend)
        focused_gray_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.blue, 1))
        focused_gray_rule.setFilterExpression('"label" = 0 AND "patch_id" = @focused_patch_id')
        focused_gray_rule.setLabel('Focused')
        gray_rule.appendChild(focused_gray_rule)

        # Red patches (drawn on top)
        red_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.red, 1))
        red_rule.setFilterExpression('"label" = -1')
        red_rule.setLabel('Negative (-1)')
        root_rule.appendChild(red_rule)

        # Green patches (drawn on top)
        green_rule = QgsRuleBasedRenderer.Rule(_outline_symbol(Qt.green, 1))
        green_rule.setFilterExpression('"label" = 1')
        green_rule.setLabel('Positive (1)')
        root_rule.appendChild(green_rule)
        renderer = QgsRuleBasedRenderer(root_rule)

        return renderer

    def _remove_highlight(self, patch_id):
        # focused_patch_id = self.scope.variable('focused_patch_id')
        # QgsMessageLog.logMessage(f'Removing highlight from patch ID: {focused_patch_id}', 'GeoLABEL')
        # QgsExpressionContextUtils.setProjectVariable(self.project, 'focused_patch_id', -1) # resets the focused patch ID variable

        self.site_patch_layers[self._get_site_for_patch(patch_id)].triggerRepaint() # triggers a repaint of the patches layer for the site of the previously focused patch to remove the highlight

    def unload(self): # called when the plugin is unloaded (e.g., when QGIS is closed or the plugin is disabled)
        self.is_unloaded = True
        try:
            self.project.projectSaved.disconnect(self._on_project_loaded)
            self.project.readProject.disconnect(self._on_project_loaded)
            self.project.cleared.disconnect(self._on_project_cleared)
            self.project.layersAdded.disconnect(self._on_layer_added)
            self.project.layersRemoved.disconnect(self._on_layer_removed)
            
            tree_model = self.interface.layerTreeView().layerTreeModel()
            tree_model.rowsInserted.disconnect(self._on_layer_moved)
            tree_model.rowsRemoved.disconnect(self._on_layer_moved)
            tree_model.dataChanged.disconnect(self._on_tree_data_changed)
        except:
            pass

        self._stop_geolabel_container() # ensures any running GeoLABEL docker containers are stopped when the plugin is unloaded to free up system resources

        if self.panel:
            self.interface.removeDockWidget(self.panel) # removes the panel from the interface
            self.panel.deleteLater() # deletes the panel widget to free up resources
            self.panel = None

        if self.icon:
            self.interface.removeToolBarIcon(self.icon) # removes the toolbar icon from the interface
            self.interface.removePluginMenu('&GeoLABEL', self.icon) # removes the menu item from the plugin menu under the "GeoLABEL" submenu
            self.icon.deleteLater() # deletes the icon to free up resources
            self.icon = None

        QgsExpressionContextUtils.setProjectVariable(self.project, 'focused_patch_id', -1)
