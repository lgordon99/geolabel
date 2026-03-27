# imports
from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer, QgsFeature, QgsGeometry, QgsRectangle, QgsFields, QgsField, QgsVectorFileWriter, QgsCoordinateTransformContext, QgsSymbol, QgsRendererCategory, QgsCategorizedSymbolRenderer, QgsMessageLog, QgsExpressionContextUtils, QgsProperty, QgsRuleBasedRenderer
from qgis.gui import QgsMapToolIdentifyFeature
from qgis.PyQt.QtCore import Qt, QMetaType, QVariant, QTimer
from qgis.PyQt.QtGui import QIcon, QColor
from qgis.PyQt.QtWidgets import QAction, QLabel, QVBoxLayout, QWidget, QDockWidget, QPushButton, QFileDialog, QComboBox, QHBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractScrollArea
import math
import os
import random
import rasterio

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
        container = QWidget() # creates a container widget to hold the panel's content
        layout = QVBoxLayout(container) # creates a vertical box layout and sets it as the layout for the container widget
        
        # PROJECT LABEL
        self.project_label = QLabel(f'Project: {self.project.baseName()}' if self.is_open_project else 'Open an existing QGIS project or save a new one to get started.') # creates a label to display the name of the currently open project, or a message prompting the user to open or save a project if no project is currently open
        self.project_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.project_label)

        # FOLDER BUTTON
        self.folder_button = QPushButton(f'Folder: {self.project_folder}' if self.project_folder else 'Select project folder')
        self.folder_button.clicked.connect(self._select_folder)
        self.folder_button.setVisible(self.is_open_project) # shows the folder button if a project is open, hides it if no project is open
        layout.addWidget(self.folder_button)

        # TIFF LABEL
        self.tiff_label = QLabel('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')
        self.tiff_label.setVisible(self.are_tiff_layers) # shows the TIFF label if there are TIFF layers in the project, hides it if there are no TIFF layers
        layout.addWidget(self.tiff_label)

        # NO DATA VALUE LABEL
        self.nan_label = QLabel()
        self.nan_label.setVisible(False)
        layout.addWidget(self.nan_label)

        # PATCH SIZE SELECTION
        self.patch_size_container = QWidget()
        patch_size_layout = QHBoxLayout(self.patch_size_container)
        patch_size_layout.setContentsMargins(0, 0, 0, 0)
        self.patch_size_label = QLabel('Patch size used for patchification:')
        patch_size_layout.addWidget(self.patch_size_label)

        self.patch_size_dropdown = QComboBox()
        self.patch_size_dropdown.addItems(['64', '128', '256', '512', '1024'])
        self.patch_size_dropdown.setCurrentIndex(0)  # 64 selected by default
        patch_size_layout.addWidget(self.patch_size_dropdown)

        self.pixels_label = QLabel('pixels')
        patch_size_layout.addWidget(self.pixels_label)

        self.patch_size_container.setVisible(False)
        layout.addWidget(self.patch_size_container)

        # PATCHIFY BUTTON
        self.patchify_button = QPushButton('Patchify')
        self.patchify_button.clicked.connect(self._patchify)
        self.patchify_button.setVisible(False)
        layout.addWidget(self.patchify_button)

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

        self.panel.setWidget(container) # sets the container widget as the main content of the panel
        self.panel.visibilityChanged.connect(self._sync_action_state) # connects the panel's visibility to the icon's checked state so that they stay in sync
        self.interface.addDockWidget(Qt.RightDockWidgetArea, self.panel) # adds the panel to the right side of the interface
        
        # EVENTS
        self.project.projectSaved.connect(self._on_project_loaded) # connects the project's saved signal to the method that updates the project label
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
        self.folder_button.setVisible(True) # shows the folder button when a project is loaded
        self.are_tiff_layers = self._are_tiff_layers()
        self.tiff_label.setText('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')
        
        if self.project_folder:
            self.tiff_label.setVisible(True)
        
        if self.are_tiff_layers:
            self._zoom_to_first_tiff()

    def _on_project_cleared(self):
        self.is_open_project = False
        self.project_label.setText('Open an existing QGIS project or save a new one to get started.')
        self.folder_button.setVisible(False) # shows the folder button when a project is loaded
        self.folder_button.setText('Select project folder') # resets the folder button text when the project is cleared
        self.tiff_label.setVisible(False)
        self.nan_label.setVisible(False)
        self.patch_size_container.setVisible(False)
        self.patchify_button.setVisible(False)
    
    def _select_folder(self):
        self.project_folder = QFileDialog.getExistingDirectory(self.panel, 'Select project folder', self.project.fileName()) # opens a dialog to select a folder, starting in the directory of the currently open project

        if self.project_folder:
            self.folder_button.setText(f'Folder: {self.project_folder}') # updates the folder path label with the selected folder path
            self.project.writeEntry('GeoLABEL', 'project_folder', self.project_folder) # saves the folder path to the project settings
            self.tiff_label.setVisible(True)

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

        if not self.selected_tiff:
            self.tiff_label.setText('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')

    def _on_layer_removed(self):
        self.are_tiff_layers = self._are_tiff_layers()
        self.tiff_label.setText('Select a TIFF layer to get started.' if self.are_tiff_layers else 'Add a TIFF layer to get started.')
    
    def _on_layer_selected(self):
        selected_layers = self.interface.layerTreeView().selectedLayers() # gets the currently selected layers in the layer tree

        if selected_layers:
            layer = selected_layers[0] # takes the first selected layer (if multiple layers are selected, only the first one will be considered)

            if isinstance(layer, QgsRasterLayer) and layer.source().lower().endswith(('.tif', '.tiff')): # checks if the selected layer is a raster layer with a .tif or .tiff extension
                self.selected_tiff = layer
                self.tiff_label.setText(f'Selected TIFF: {self.selected_tiff.name()}')
                provider = layer.dataProvider()

                if provider.sourceHasNoDataValue(1): # checks if the layer has a defined no data value for the first band
                    self.nan_value = provider.sourceNoDataValue(1)
                    self.nan_label.setText(f'No data value: {self.nan_value}') # gets the no data value for the first band
                    self.nan_label.setVisible(True)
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
            bg = QColor(255, 200, 200)   # light red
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
