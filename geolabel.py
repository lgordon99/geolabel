# imports
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer, QgsFeature, QgsGeometry, QgsRectangle, QgsFields, QgsField, QgsVectorFileWriter, QgsCoordinateTransformContext, QgsSymbol, QgsRendererCategory, QgsCategorizedSymbolRenderer, QgsMessageLog, QgsExpressionContextUtils, QgsProperty, QgsRuleBasedRenderer, QgsRasterRange
from qgis.gui import QgsMapToolIdentifyFeature
from qgis.PyQt.QtCore import Qt, QMetaType, QVariant, QTimer
from qgis.PyQt.QtGui import QIcon, QColor, QFontMetrics
from qgis.PyQt.QtWidgets import QAction, QLabel, QVBoxLayout, QWidget, QDockWidget, QPushButton, QFileDialog, QComboBox, QHBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractScrollArea, QGroupBox, QSizePolicy, QAbstractItemView, QCheckBox, QScrollArea, QApplication
import json
import math
import os
import random
import rasterio
import rasterio.features
import rasterio.mask

light_red = QColor(255, 200, 200)
roi_prompt = 'Select a site if you want to draw a region of interest'

class GeoLABEL:
    def __init__(self, interface):
        self.interface = interface
        self.icon_path = os.path.join(os.path.dirname(__file__), 'icon.png')
        self.project = QgsProject.instance() # gets the currently active project in QGIS
        self.is_open_project = bool(self.project.fileName()) # returns True if a project is currently open (i.e., if the project has a file name), otherwise returns False
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved
        self.are_tiff_layers = self._are_tiff_layers()
        self.selected_tiff = None
        self.num_patches = 0
        self.num_batches = 0
        self.patches_labeled = []
        self.current_batch = 0
        self.icon = None
        self.panel = None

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
        self.icon.toggled.connect(self._toggle_panel) # connects the icon's toggled signal to the method that shows/hides the panel
        self.interface.addToolBarIcon(self.icon) # adds the icon to the toolbar
        self.interface.addPluginToMenu("&GeoLABEL", self.icon) # adds the icon to the plugin menu under the "GeoLABEL" submenu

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
        
        # PROJECT LABEL
        self.project_label = QLabel(f'Project: {self.project.baseName()}' if self.is_open_project else 'Open an existing QGIS project or save a new one to get started.') # creates a label to display the name of the currently open project, or a message prompting the user to open or save a project if no project is currently open
        layout.addWidget(self.project_label)

        # FOLDER BUTTON
        self.folder_button = QPushButton(f'Folder: {self.project_folder}' if self.project_folder else 'Select project folder')
        self.folder_button.setStyleSheet('text-align: left; padding: 5px;') # aligns the text to the left and adds some padding for better appearance
        self.folder_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.folder_button.clicked.connect(self._select_folder)
        self.folder_button.setVisible(self.is_open_project) # shows the folder button if a project is open, hides it if no project is open
        layout.addWidget(self.folder_button)

        # LAYER GROUPS LABEL
        self.layer_groups_label = QLabel('')
        self.layer_groups_label.setVisible(False)
        layout.addWidget(self.layer_groups_label)

        # SITES SECTION
        self.sites_box = QGroupBox('Sites') 
        self.sites_layout = QVBoxLayout(self.sites_box)
        self.sites_box.setVisible(False)
        layout.addWidget(self.sites_box)

        self.tables_layout = QVBoxLayout()
        self.sites_layout.addLayout(self.tables_layout)

        self.sites_fix_label = QLabel('')
        self.sites_fix_label.setWordWrap(True)
        self.sites_layout.addWidget(self.sites_fix_label)
        self.sites_fix_label.setVisible(False)

        # SITES DROPDOWN
        self.dropdown_container = QWidget()
        self.dropdown_layout = QHBoxLayout(self.dropdown_container)
        self.dropdown_layout.setContentsMargins(0, 0, 0, 0)

        self.sites_dropdown = QComboBox()
        self.sites_dropdown.setStyleSheet('text-align: left; padding: 5px;') # aligns the text to the left and adds some padding for better appearance
        self.sites_dropdown.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.sites_dropdown.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.dropdown_layout.addWidget(self.sites_dropdown)

        self.roi_done_button = QPushButton('Crop TIFFs to ROIs')
        self.roi_done_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.roi_done_button.clicked.connect(self._on_roi_done_clicked)
        self.dropdown_layout.addWidget(self.roi_done_button)
        self.dropdown_layout.addStretch()
        self.dropdown_container.setVisible(False)
        self.sites_layout.addWidget(self.dropdown_container)

        # PATCH SIZE SELECTION
        self.patch_size_container = QWidget()
        patch_size_layout = QHBoxLayout(self.patch_size_container)
        patch_size_layout.setContentsMargins(0, 0, 0, 0)
        self.patch_size_label = QLabel('Patch size used for patchification:')
        patch_size_layout.addWidget(self.patch_size_label)

        self.patch_size_dropdown = QComboBox()
        self.patch_size_dropdown.addItems(['64', '128', '256', '512', '1024'])
        self.patch_size_dropdown.setCurrentIndex(0)  # 64 selected by default
        self.patch_size_dropdown.setSizeAdjustPolicy(QComboBox.AdjustToContents) # adjusts width to match the text length
        self.patch_size_dropdown.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        patch_size_layout.addWidget(self.patch_size_dropdown)

        self.pixels_label = QLabel('pixels')
        patch_size_layout.addWidget(self.pixels_label)

        # PATCHIFY BUTTON
        self.patchify_button = QPushButton('Patchify')
        self.patchify_button.clicked.connect(self._patchify)
        self.patchify_button.setVisible(False)
        patch_size_layout.addWidget(self.patchify_button)
        patch_size_layout.addStretch()
        self.patch_size_container.setVisible(False)
        layout.addWidget(self.patch_size_container)

        # MODE
        self.mode_container = QWidget()
        mode_layout = QHBoxLayout(self.mode_container)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        self.mode_label = QLabel('Mode:')
        mode_layout.addWidget(self.mode_label)

        self.mode_dropdown = QComboBox()
        self.mode_dropdown.addItems(['Select...', 'Local', 'Remote'])
        self.mode_dropdown.setCurrentIndex(0)
        self.mode_dropdown.currentTextChanged.connect(self._on_mode_changed)
        mode_layout.addWidget(self.mode_dropdown)
        mode_layout.addStretch(1)

        self.mode_container.setVisible(False)
        layout.addWidget(self.mode_container)

        # START LABELING BUTTON
        self.start_labeling_button = QPushButton('Start labeling')
        self.start_labeling_button.clicked.connect(self._start_labeling)
        self.start_labeling_button.setVisible(False)
        layout.addWidget(self.start_labeling_button)

        # LABELING INSTRUCTIONS LABEL
        self.labeling_instructions_label = QLabel('Label patches by entering values in the "Label" column below: 1 for positive and -1 for negative. 0 means unlabeled.')
        self.labeling_instructions_label.setWordWrap(True)
        self.labeling_instructions_label.setVisible(False)
        layout.addWidget(self.labeling_instructions_label)

        # PATCHES LABELED LABEL
        self.patches_labeled_label = QLabel(f'Patches labeled: {len(self.patches_labeled)}/{self.num_patches}')
        self.patches_labeled_label.setVisible(False)
        layout.addWidget(self.patches_labeled_label)

        # BATCH LABEL
        self.batch_label = QLabel(f'Batch {self.current_batch+1}/{self.num_batches}')
        self.batch_label.setVisible(False)
        layout.addWidget(self.batch_label)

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
        layout.addWidget(self.patch_table)
        
        layout.addStretch(1) # adds a stretchable space at the bottom of the layout to push the content to the top
        scroll.setWidget(container) # sets the container widget as the main content of the scroll area
        self.panel.setWidget(scroll) # sets the container widget as the main content of the panel
        self.panel.visibilityChanged.connect(self._sync_action_state) # connects the panel's visibility to the icon's checked state so that they stay in sync
        self.interface.addDockWidget(Qt.RightDockWidgetArea, self.panel) # adds the panel to the right side of the interface
        
        # EVENTS
        if self.is_open_project:
            self._on_project_loaded() # if a project is already open when the plugin is loaded, calls the method to update the project label and related UI elements accordingly
        
        # self.project.projectSaved.connect(self._on_project_loaded) # connects the project's saved signal to the method that updates the project label
        self.project.readProject.connect(self._on_project_loaded) # connects the project's read signal to the method that updates the project label
        self.project.cleared.connect(self._on_project_cleared) # connects the project's cleared signal to the method that updates the project label
        self.project.layersAdded.connect(self._on_layer_added) # connects the project's layersAdded signal to update when new layers are added
        self.project.layersRemoved.connect(self._on_layer_removed) # connects the project's layersRemoved signal to update when layers are removed
        self.interface.layerTreeView().currentLayerChanged.connect(self._on_layer_selected) # connects to the signal that is emitted when the selected layer changes
    
    def _sync_action_state(self, visible):
        if self.icon:
            self.icon.setChecked(visible)

    def _on_project_loaded(self):        
        self.is_open_project = True
        self.project_folder = self.project.readEntry('GeoLABEL', 'project_folder', '')[0] if self.is_open_project else None # returns the saved project folder path from the project settings, or an empty string if no folder has been saved
        self.project_label.setText(f'Project: {self.project.baseName()}')
        self.folder_button.setText(f'Folder: {self.project_folder}' if self.project_folder else 'Select project folder') # updates the folder button text with the saved folder path or prompts to select a folder if no path is saved
        self.folder_button.adjustSize()
        self.folder_button.setVisible(True) # shows the folder button when a project is loaded
        self.are_tiff_layers = self._are_tiff_layers()
        
        if self.project_folder:
            # Clear old widgets from the layout before rebuilding to prevent duplicates and crashes
            while self.tables_layout.count():
                child = self.tables_layout.takeAt(0)
                if child.widget():
                    child.widget().deleteLater()

            # CREATE SITES TABLES
            self.num_sites = len(self.project.layerTreeRoot().findGroups()) if self.project.layerTreeRoot() else 0
            self.sites = [group.name() for group in self.project.layerTreeRoot().findGroups()] if self.project.layerTreeRoot() else []

            if self.num_sites == 0:
                self.layer_groups_label.setText('Create a layer group for each site and add the corresponding TIFF(s).')
            elif self.num_sites == 1:
                self.layer_groups_label.setText(f'{self.num_sites} site: {self.sites[0]}')
            elif self.num_sites > 1:
                self.layer_groups_label.setText(f'{self.num_sites} sites: {", ".join(self.sites)}')

            self.layer_groups_label.setVisible(True)
            self.tiffs = {}
            self.site_tables = {}
            self.selected_bands = {}
        
            for group in self.project.layerTreeRoot().findGroups():
                site = group.name()
                self.tiffs[site] = []
                self.selected_bands[site] = {}
                self.tables_layout.addWidget(QLabel(site))
                site_table = QTableWidget()
                headers = ['TIFF name', 'Bands', 'Resolution (m)', 'NaN value', 'Rows', 'Columns']
                site_table.setColumnCount(len(headers))
                site_table.setHorizontalHeaderLabels(headers)
                site_table.verticalHeader().setVisible(False) # hides the vertical header (row numbers) of the table
                site_table.cellClicked.connect(lambda row, col, table=site_table, site=site: self._on_site_table_cell_clicked(row, col, table, site))
                site_table.cellChanged.connect(lambda row, col, table=site_table, site=site: self._on_site_table_cell_changed(row, col, table, site))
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
                            site_table.setCellWidget(row, 1, self._make_bands_checkboxes(site, tiff_name, row, num_bands)) # creates a cell widget with checkboxes for each band in the TIFF layer
                            site_table.setItem(row, 2, QTableWidgetItem(resolution))
                            site_table.setItem(row, 3, QTableWidgetItem(str(nan_value)))
                            site_table.setItem(row, 4, QTableWidgetItem(str(rows)))
                            site_table.setItem(row, 5, QTableWidgetItem(str(cols)))
        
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
                self.tables_layout.addWidget(site_table)
                        
            self.sites_box.setVisible(True)
            self.tiffs_missing_nan = {site: [[i, tiff.name()] for i, tiff in enumerate(self.tiffs[site]) if not tiff.dataProvider().sourceHasNoDataValue(1)] for site in self.sites}
            self.sites_fix_label.setVisible(True)
        
        if self.are_tiff_layers:
            self._zoom_to_first_tiff()
        
        self._check_tiffs_no_data()
    
    def _on_project_cleared(self):
        self.is_open_project = False
        self.project_label.setText('Open an existing QGIS project or save a new one to get started.')
        self.folder_button.setVisible(False) # shows the folder button when a project is loaded
        self.folder_button.setText('Select project folder') # resets the folder button text when the project is cleared
        self.layer_groups_label.setVisible(False)
        self.patch_size_container.setVisible(False)
        self.patchify_button.setVisible(False)
    
    def _select_folder(self):
        self.project_folder = QFileDialog.getExistingDirectory(self.panel, 'Select project folder', self.project.fileName()) # opens a dialog to select a folder, starting in the directory of the currently open project

        if self.project_folder:
            self.folder_button.setText(f'Folder: {self.project_folder}') # updates the folder path label with the selected folder path
            self.project.writeEntry('GeoLABEL', 'project_folder', self.project_folder) # saves the folder path to the project settings
            self.layer_groups_label.setVisible(False)
    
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
        for site in self.sites:
            if len(self.tiffs_missing_nan[site]) > 0:
                for i, tiff in enumerate(self.tiffs[site]):
                    if tiff.name() in [tiff_name for _, tiff_name in self.tiffs_missing_nan[site]]:
                        with rasterio.open(tiff.source()) as src:
                            rec_val = src.read(1, window=rasterio.windows.Window(0, 0, 1, 1))[0, 0]

                        # min_value = float('inf')
                        # max_value = float('-inf')
                    
                        # # Get min and max across all bands using QGIS provider statistics
                        # for band in range(1, tiff.bandCount()+1):
                        #     stats = tiff.dataProvider().bandStatistics(band)

                        #     if stats.minimumValue < min_value:
                        #         min_value = stats.minimumValue
                        #     if stats.maximumValue > max_value:
                        #         max_value = stats.maximumValue

                        self.sites_fix_label.setText(f'{tiff.name()} does not have a defined no data value. Enter a no data value to continue. Recommended: {rec_val}.')
                        self.sites_fix_label.setVisible(True)
                        table = self.site_tables[site]
                        cell = table.item(i, 3)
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

    def _on_site_table_cell_changed(self, row, column, table, site):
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
        self._check_tiffs_no_data()
        QgsMessageLog.logMessage(f'Cell changed at row {row}, column {column}: {item.text()}', 'GeoLABEL')

    def _on_site_selected(self, site):
        if site == roi_prompt:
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
                    # out_image, _ = rasterio.mask.mask(dataset=src, shapes=[polygon], crop=False, filled=True, nodata=src.nodata)
                    # src.write(out_image)
                
                tiff_layer.dataProvider().reloadData()
                tiff_layer.triggerRepaint()
        
        self.interface.mapCanvas().refresh()

    def _are_tiff_layers(self):
        layers = self.project.mapLayers() # gets all the layers in the currently open project
        tiff_layers = [layer for layer in layers.values() if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff'))] if layers else None # filters the layers to only include raster layers with a .tif or .tiff extension                
        return True if tiff_layers else False

    def _zoom_to_first_tiff(self):
        layers = self.project.mapLayers()
        for layer in layers.values():
            if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')):
                canvas = self.interface.mapCanvas()
                canvas.setExtent(layer.extent())
                canvas.refresh()
                break

    def _on_layer_added(self):
        self.are_tiff_layers = self._are_tiff_layers()

        # if not self.selected_tiff:
        #     self.tiff_label.setText('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')

    def _on_layer_removed(self):
        self.are_tiff_layers = self._are_tiff_layers()
        # self.tiff_label.setText('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')
    
    def _on_layer_selected(self):
        selected_layers = self.interface.layerTreeView().selectedLayers() # gets the currently selected layers in the layer tree

        if selected_layers:
            layer = selected_layers[0] # takes the first selected layer (if multiple layers are selected, only the first one will be considered)

            if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')): # checks if the selected layer is a raster layer with a .tif or .tiff extension
                self.selected_tiff = layer
                # self.tiff_label.setText(f'Selected TIFF: {self.selected_tiff.name()}')
                provider = layer.dataProvider()

                if provider.sourceHasNoDataValue(1): # checks if the layer has a defined no data value for the first band
                    self.nan_value = provider.sourceNoDataValue(1)
                    self.patch_size_container.setVisible(True)
                    self.patchify_button.setVisible(True)
    
    def _patchify(self):
        QgsExpressionContextUtils.removeProjectVariable(self.project, 'focused_patch_id') # removes any existing focused patch variable to reset the state before patchification
        self.patch_size = int(self.patch_size_dropdown.currentText())
        self.patch_size_label.setText(f'Patch size used for patchification: {self.patch_size} pixels')
        self.patch_size_dropdown.setVisible(False)  # hides the dropdown after patchification to prevent changing patch size mid-process
        self.pixels_label.setVisible(False)  # hides the 'pixels' label after patchification since the patch size is now fixed and displayed in the patch_size_label

        # Get raster extent and pixel size
        extent = self.selected_tiff.extent()
        x_res = self.selected_tiff.rasterUnitsPerPixelX()
        y_res = self.selected_tiff.rasterUnitsPerPixelY()
        
        # Calculate patch size in map units
        patch_width = self.patch_size * x_res
        patch_height = self.patch_size * y_res
        
        # Create features for each patch
        features = []
        patch_id = 0
        
        y = extent.yMaximum()  # Start from top

        while y > extent.yMinimum():
            x = extent.xMinimum()  # Start from left
    
            while x < extent.xMaximum():
                # Create rectangle for this patch
                rect = QgsRectangle(x, y - patch_height, x + patch_width, y)
                feature = QgsFeature()
                feature.setGeometry(QgsGeometry.fromRect(rect))
                feature.setAttributes([patch_id, 0])  # Initialize label to 0 (unlabeled)
                features.append(feature)
                
                patch_id += 1
                x += patch_width

            y -= patch_height
        
        features = self._remove_no_data_patches(features) # removes patches that fall entirely within no data areas by checking the raster values for each patch and only keeping those that contain valid data
        self.num_patches = len(features)  # stores the number of patches generated
        self.num_batches = math.ceil(self.num_patches / 8) # batch size 8

        # Create fields
        fields = QgsFields()
        fields.append(QgsField(name='patch_id', type=QMetaType.Type.Int, typeName='integer'))
        fields.append(QgsField(name='label', type=QMetaType.Type.Int, typeName='integer'))  # Field to store labels (e.g., 0 for unlabeled, 1 for positive, -1 for negative)
        
        # Create memory layer
        layer = QgsVectorLayer(f'Polygon?crs={self.selected_tiff.crs().authid()}', 'temp', 'memory')
        provider = layer.dataProvider()
        provider.addAttributes(fields)
        layer.updateFields()
        provider.addFeatures(features)
        
        # Save to GeoJSON
        self.patch_geojson_path = os.path.join(self.project_folder, f'{self.selected_tiff.name()}_patches.geojson')
        save_options = QgsVectorFileWriter.SaveVectorOptions()
        save_options.driverName = 'GeoJSON'
        save_options.fileEncoding = 'UTF-8'
        
        QgsVectorFileWriter.writeAsVectorFormatV3(layer, self.patch_geojson_path, QgsCoordinateTransformContext(), save_options)
        layer = QgsVectorLayer(self.patch_geojson_path, f'{self.selected_tiff.name()}_patches', 'ogr') # adds the layer to QGIS
        self.patches_layer = layer
        self._apply_patch_renderer()

        QgsProject.instance().addMapLayer(layer)
        self.interface.setActiveLayer(layer) # sets the newly created patches layer as the active layer in QGIS
        # self.interface.mapCanvas().setSelectionColor(Qt.yellow) # sets the selection color to yellow for better visibility of selected patches
        # self.patches_layer.selectionChanged.connect(self._on_patch_selected) # connects to the signal that is emitted when a patch is selected in the map canvas
        # self.identify_tool = QgsMapToolIdentifyFeature(self.interface.mapCanvas(), self.patches_layer) # creates a map tool that allows the user to click on patches in the map canvas to select them
        # self.identify_tool.featureIdentified.connect(self._on_patch_selected) # connects the featureIdentified signal of the identify tool to the method that handles patch selection
        # self.interface.mapCanvas().setMapTool(self.identify_tool) # sets the identify tool as the active map tool so that the user can click on patches to select them
        
        self.patchify_button.setVisible(False)
        self.mode_container.setVisible(True)
        self.patches_labeled_label.setText(f'Patches labeled: 0/{self.num_patches}')
        self.batch_label.setText(f'Batch {self.current_batch+1}/{self.num_batches}')

        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when populating the table
        self.patch_table.setRowCount(self.num_patches)
        patches = list(self.patches_layer.getFeatures())
        self.patch_id_to_fid = {} # dictionary to map patch_id to feature internal ID for easy updates later

        for row, patch in enumerate(patches):
            patch_id = patch['patch_id']
            label = patch['label']
            self.patch_id_to_fid[patch_id] = patch.id() # store the mapping of patch_id to feature ID
    
            id_cell = QTableWidgetItem(str(patch_id))
            id_cell.setFlags(id_cell.flags() ^ Qt.ItemIsEditable)  # makes patch_id column read-only
            self.patch_table.setItem(row, 0, id_cell)

            label_cell = QTableWidgetItem(str(label))
            self.patch_table.setItem(row, 1, label_cell)
        
        self.patch_table.blockSignals(False)  # Unblock signals after populating the table

        # Shrink table to content width
        self.patch_table.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        self.patch_table.resizeColumnsToContents()
        total_width = self.patch_table.verticalHeader().width()
        total_width += self.patch_table.horizontalHeader().length()
        total_width += self.patch_table.frameWidth() * 2
        total_width += self.patch_table.verticalScrollBar().sizeHint().width()
        self.patch_table.setFixedWidth(total_width)
    
    def _remove_no_data_patches(self, features):
        filtered_features = []

        with rasterio.open(self.selected_tiff.source()) as tiff:
            for feature in features:
                bbox = feature.geometry().boundingBox()
                window = rasterio.windows.from_bounds(bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum(), tiff.transform)
                data = tiff.read(1, window=window)  # read the first band for the patch area

                if not (data == self.nan_value).all():  # check if all values in the patch are equal to the no data value
                    filtered_features.append(feature)  # keep the patch if it contains any valid data
        
        return filtered_features

    def _on_mode_changed(self, text):
        self.mode = text
        self.start_labeling_button.setVisible(True)

    def _start_labeling(self):
        self.start_labeling_button.setVisible(False)
        self.batch_label.setVisible(True)
        self.patches_labeled_label.setVisible(True)
        self.labeling_instructions_label.setVisible(True)
        self.patch_table.setVisible(True)
        self._start_docker_container()
        self._get_batch() # loads the first batch of patches to label
    
    def _start_docker_container(self):
        # TODO: HERE
        docker_command = ['docker', 'run', '-d', '-v', f'{self.project_folder}:/app', 'geolabel', 'tail', '-f', '/dev/null'] # starts a docker container that runs in the background from the geolabel image and keeps it running indefinitely
        result = subprocess.run(docker_command, capture_output=True, text=True, check=True)
        QgsMessageLog.logMessage(f'Docker container started with result: {result.stdout.strip()}', 'GeoLABEL')
    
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
        self.patches_labeled.append(patch_id)
        self.patches_labeled_label.setText(f'Patches labeled: {len(self.patches_labeled)}/{self.num_patches}')
        self.patch_table.blockSignals(True)  # Block signals to prevent infinite loop when reverting to last valid value
        item.setData(Qt.UserRole, label_value) # stores the last valid value in UserRole data
        self.patch_table.blockSignals(False)  # Unblock signals after reverting
        fid = self.patch_id_to_fid[patch_id]
        self.patches_layer.startEditing()
        self.patches_layer.changeAttributeValue(fid, 1, label_value)  # update the 'label' field (index 1) of the corresponding feature in the layer
        self.patches_layer.commitChanges()
        self.patches_layer.triggerRepaint()
        self._remove_highlight()
        self._set_patch_row_color(item.row(), label_value)  # updates the row color based on the label value (green for positive, red for negative, default for unlabeled)

        # advance to next patch in batch
        if patch_id not in self.current_batch_patches:
            self.current_batch_patches.pop()
            self.current_batch_patches.insert(self.current_idx_in_batch, patch_id)
        
        QgsMessageLog.logMessage(f'{self.current_batch_patches}', 'GeoLABEL')
        self.current_batch_labels.append(label_value)
        QgsMessageLog.logMessage(f'{self.current_batch_labels}', 'GeoLABEL')
        self.current_idx_in_batch += 1

        if self.current_idx_in_batch < len(self.current_batch_patches):
            self._focus_patch(self.current_batch_patches[self.current_idx_in_batch])
        else:
            self.current_batch += 1
            self.batch_label.setText(f'Batch {self.current_batch+1}/{self.num_batches}')

            if self.current_batch < self.num_batches:
                self._get_batch()  # load the next batch of patches to label
    
    def _set_patch_row_color(self, row, label_value):
        if label_value == 1:
            bg = QColor(200, 255, 200)   # light green
        elif label_value == -1:
            bg = light_red   # light red
        else:
            bg = QColor(255, 255, 255)   # unlabeled/default
        
        self.patch_table.blockSignals(True)  # Block signals to prevent triggering itemChanged when updating the background color
        self.patch_table.item(row, 0).setBackground(bg)  # Update the background color of the first column (patch_id) of the row
        self.patch_table.item(row, 1).setBackground(bg)  # Update the background color of the second column (label) of the row
        self.patch_table.blockSignals(False)

    def _on_patch_cell_clicked(self, item):
        self._focus_patch(int(self.patch_table.item(item.row(), 0).text()))
    
    # def _on_patch_selected(self, feature):
    #     self.patches_layer.selectByIds([feature.id()])  # selects the feature in the layer based on its internal ID
    #     patch_id = feature['patch_id']
    #     self.patch_table.selectRow(patch_id)  # Select the corresponding row in the table based on patch_id
    #     self.patch_table.scrollToItem(self.patch_table.item(patch_id, 0))

    def _get_batch(self):
        self.patch_ids = [patch['patch_id'] for patch in list(self.patches_layer.getFeatures())]
        unlabeled_patches = [pid for pid in self.patch_ids if pid not in self.patches_labeled]
        batch_size = min(8, len(unlabeled_patches))
        self.current_batch_patches = random.sample(unlabeled_patches, batch_size)
        self.current_batch_labels = []
        self.current_idx_in_batch = 0
        QgsMessageLog.logMessage(f'Current batch patch IDs: {self.current_batch_patches}', 'GeoLABEL')
        self._focus_patch(self.current_batch_patches[0])  # Focus on the first patch in the batch
    
    def _focus_patch(self, patch_id):
        QgsMessageLog.logMessage(f'Focusing on patch ID: {patch_id}', 'GeoLABEL')
        fid = self.patch_id_to_fid[patch_id]
        feature = self.patches_layer.getFeature(fid)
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
        self.patches_layer.triggerRepaint()

    def _apply_patch_renderer(self):
        def _outline_symbol(color, level):
            sym = QgsSymbol.defaultSymbol(self.patches_layer.geometryType()) # creates a default symbol for the geometry type of the patches layer (which is polygon)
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
        self.patches_layer.setRenderer(renderer)
        self.patches_layer.triggerRepaint()
    
    def _remove_highlight(self):
        # Clear the focused patch ID variable
        QgsExpressionContextUtils.setProjectVariable(self.project, 'focused_patch_id', -1)

        if self.patches_layer:
            self.patches_layer.triggerRepaint()

    def unload(self): # called when the plugin is unloaded (e.g., when QGIS is closed or the plugin is disabled)
        # self.project.projectSaved.disconnect(self._on_project_loaded)
        # self.project.readProject.disconnect(self._on_project_loaded)
        # self.project.cleared.disconnect(self._on_project_cleared)
        # self.project.layersAdded.disconnect(self._on_layer_added)
        # self.project.layersRemoved.disconnect(self._on_layer_removed)
        # self.interface.layerTreeView().currentLayerChanged.disconnect(self._on_layer_selected)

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
