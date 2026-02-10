# imports
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QLabel, QVBoxLayout, QWidget, QDockWidget
from qgis.core import Qgis
import os

class GeoLABEL:
    def __init__(self, interface):
        self.interface = interface
        self.icon_path = os.path.join(os.path.dirname(__file__), 'icon.png')
        self.icon = None
        self.panel = None

    def unload(self):
        if self.panel:
            self.interface.removeDockWidget(self.panel) # removes the panel from the interface
            self.panel.deleteLater() # deletes the panel widget to free up resources
            self.panel = None

        if self.icon:
            self.interface.removeToolBarIcon(self.icon) # removes the toolbar icon from the interface
            self.interface.removePluginMenu('&GeoLABEL', self.icon) # removes the menu item from the plugin menu under the "GeoLABEL" submenu
            self.icon.deleteLater() # deletes the icon to free up resources
            self.icon = None

    def _sync_action_state(self, visible):
        if self.icon:
            self.icon.setChecked(visible)

    def _create_panel(self):
        if self.panel:
            return

        self.panel = QDockWidget('GeoLABEL', self.interface.mainWindow()) # creates a dockable panel with the title 'GeoLABEL' and sets the main window as its parent
        self.panel.setWindowIcon(QIcon(self.icon_path)) # sets the panel's icon to the plugin's icon

        container = QWidget() # creates a container widget to hold the panel's content
        layout = QVBoxLayout(container) # creates a vertical box layout and sets it as the layout for the container widget
        layout.addWidget(QLabel('Hello from the GeoLABEL panel!'))
        layout.addStretch(1) # adds a stretchable space at the bottom of the layout to push the label to the top

        self.panel.setWidget(container) # sets the container widget as the main content of the panel
        self.panel.visibilityChanged.connect(self._sync_action_state) # connects the panel's visibility to the icon's checked state so that they stay in sync
        self.interface.addDockWidget(Qt.RightDockWidgetArea, self.panel) # adds the panel to the right side of the interface

    def _toggle_panel(self, checked):
        self.panel.setVisible(checked)

    def initGui(self): # called when the plugin is loaded
        if self.icon or self.panel: # if the icon or panel have been created
            self.unload() # cleans up any existing UI elements before creating new ones

        self._create_panel()

        self.icon = QAction(QIcon(self.icon_path), 'GeoLABEL', self.interface.mainWindow()) # creates the toolbar icon
        self.icon.setCheckable(True) # makes it so that clicking the icon opens and closes the panel
        self.icon.toggled.connect(self._toggle_panel) # connects the icon's toggled signal to the method that shows/hides the panel

        self.interface.addToolBarIcon(self.icon) # adds the icon to the toolbar
        self.interface.addPluginToMenu("&GeoLABEL", self.icon) # adds the icon to the plugin menu under the "GeoLABEL" submenu
