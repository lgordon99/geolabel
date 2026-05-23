# IMPORTS #
from rasterio.windows import from_bounds, Window
from torch.utils.data import Dataset
import json
import numpy as np
import rasterio

class GeoLABELDataset(Dataset):
    def __init__(self, metadata_path, patch_paths, statistics, patch_labels={}):
        self.metadata = json.load(open(metadata_path))
        self.patch_paths = patch_paths
        self.statistics = statistics
        self.site_tiff_metadata = {site: {} for site in self.metadata}
        self.patch_metadata = {}
        self.patch_labels = patch_labels # dictionary of patch IDs to labels

        for site in self.metadata:
            patches = json.load(open(patch_paths[site]))

            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                with rasterio.open(tiff_source) as src:
                    self.site_tiff_metadata[site][tiff_data['modality']] = {'source': tiff_source,
                                                                            'transform': src.transform,
                                                                            'window': Window(0, 0, src.width, src.height),
                                                                            'bands': tiff_data['selected_bands']}

            for feature in patches['features']:
                patch_dict = {}
                patch = feature['geometry']['coordinates'][0]
                x_coords = [point[0] for point in patch]
                y_coords = [point[1] for point in patch]
                patch_right = max(x_coords)
                patch_left = min(x_coords)
                patch_top = max(y_coords)
                patch_bottom = min(y_coords)

                for modality, tiff_metadata in self.site_tiff_metadata[site].items():
                    patch_window = from_bounds(patch_left, patch_bottom, patch_right, patch_top, tiff_metadata['transform'])
                    window = patch_window.intersection(tiff_metadata['window'])
                    patch_dict[modality] = {'site': site, 'window': window}

                self.patch_metadata[feature['properties']['patch_id']] = patch_dict

        print(f'Total patches: {len(self.patch_metadata)}')

    def __len__(self):
        return len(self.patch_metadata)

    def __getitem__(self, patch_id):
        patch_metadata = self.patch_metadata[patch_id]
        normalized_patch_dict = {}

        for modality, metadata in patch_metadata.items():
            site = metadata['site']

            with rasterio.open(self.site_tiff_metadata[site][modality]['source']) as src:
                patch = src.read(self.site_tiff_metadata[site][modality]['bands'], window=metadata['window'], masked=True)
                assert patch.shape[-1] == patch.shape[-2], f'Patch {patch_id} {modality} shape: {patch.shape}, window: {metadata["window"]}'

            means = np.array(self.statistics[modality]['means']).reshape(-1, 1, 1)
            stds = np.array(self.statistics[modality]['stds']).reshape(-1, 1, 1)
            normalized = (patch - means) / stds
            normalized_patch_dict[modality] = normalized.filled(0).astype(np.float32)

        return patch_id, normalized_patch_dict, self.patch_labels.get(patch_id, -1)
