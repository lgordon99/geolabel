# IMPORTS
from rasterio.windows import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from torch.utils.data import Dataset
import json
import math
import numpy as np
import rasterio

# CLASS
class GeoLABELDataset(Dataset):
    def __init__(self, metadata_path, patch_paths, statistics, patch_labels={}):
        self.metadata = json.load(open(metadata_path))
        self.patch_paths = patch_paths
        self.statistics = statistics
        self.site_tiff_metadata = {site: {} for site in self.metadata}
        self.patch_metadata = {}
        self.patch_labels = patch_labels # dictionary of patch IDs to labels
        self._vrt_dict = {} # (site, modality) -> (src, vrt)

        # for all sites
        for site in self.metadata:
            patches = json.load(open(patch_paths[site]))['features']

            # Get site bounds from its patches
            all_patch_x_coordinates = [point[0] for patch in patches for point in patch['geometry']['coordinates'][0]]
            all_patch_y_coordinates = [point[1] for patch in patches for point in patch['geometry']['coordinates'][0]]
            extent_left, extent_right = min(all_patch_x_coordinates), max(all_patch_x_coordinates)
            extent_bottom, extent_top = min(all_patch_y_coordinates), max(all_patch_y_coordinates)

            # for all TIFFs in the site
            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                resolution = tiff_data['resolution']

                self.site_tiff_metadata[site][tiff_data['modality']] = {
                    'source': tiff_source.split('|')[0],
                    'transform': from_origin(extent_left, extent_top, resolution, resolution),
                    'width': int(round((extent_right - extent_left) / resolution)),
                    'height': int(round((extent_top - extent_bottom) / resolution)),
                    'bands': tiff_data['selected_bands']
                }

            # for all patches in the site
            for patch in patches:
                patch_vertices = patch['geometry']['coordinates'][0]
                patch_left = min(point[0] for point in patch_vertices)
                patch_right = max(point[0] for point in patch_vertices)
                patch_bottom = min(point[1] for point in patch_vertices)
                patch_top = max(point[1] for point in patch_vertices)
                patch_dict = {}

                # for all modalities in the site
                for modality, tiff_metadata in self.site_tiff_metadata[site].items():
                    patch_dict[modality] = {'site': site,
                                            'window': from_bounds(patch_left, patch_bottom, patch_right, patch_top, tiff_metadata['transform']).round_offsets().round_lengths()}

                self.patch_metadata[patch['properties']['patch_id']] = patch_dict

    def _get_vrt(self, site, modality):
        key = (site, modality)

        if key not in self._vrt_dict:
            tiff_metadata = self.site_tiff_metadata[site][modality]
            src = rasterio.open(tiff_metadata['source'])
            vrt = WarpedVRT(src,
                            crs=src.crs,
                            transform=tiff_metadata['transform'],
                            width=tiff_metadata['width'],
                            height=tiff_metadata['height'],
                            resampling=Resampling.nearest)
            self._vrt_dict[key] = (src, vrt)

        return self._vrt_dict[key][1]

    def __len__(self):
        return len(self.patch_metadata)

    def __getitem__(self, patch_id):
        patch_metadata = self.patch_metadata[patch_id]
        normalized_patch_dict = {}

        for modality, patch_modality_metadata in patch_metadata.items():
            site = patch_modality_metadata['site']
            vrt = self._get_vrt(site, modality)
            bands = self.site_tiff_metadata[site][modality]['bands']
            patch = vrt.read(bands, window=patch_modality_metadata['window'], masked=True)
            assert patch.shape[-1] == patch.shape[-2], f'Patch {patch_id} {modality} shape: {patch.shape}'

            means = np.array(self.statistics[modality]['means'], dtype=np.float32).reshape(-1, 1, 1)
            stds = np.array(self.statistics[modality]['stds'], dtype=np.float32).reshape(-1, 1, 1)
            normalized = (patch - means) / stds
            normalized_patch_dict[modality] = normalized.filled(0).astype(np.float32)

        return patch_id, normalized_patch_dict, self.patch_labels.get(patch_id, -1)
