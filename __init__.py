from .geolabel import GeoLABEL

def classFactory(iface):
    return GeoLABEL(iface)