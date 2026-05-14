# IMPORTS #
from rasterio.windows import from_bounds, Window
from torch.utils.data import Dataset
import json
import numpy as np
import rasterio

class GeoLABELDataset(Dataset):
    def __init__(self, metadata_path, patch_paths, statistics, labels={}):
        self.metadata = json.load(open(metadata_path))
        self.patch_paths = patch_paths
        self.statistics = statistics
        self.patches = {}
        self.labels = labels # dictionary of patch IDs to labels

        for site in self.metadata:
            patches = json.load(open(patch_paths[site]))

            for tiff_source, tiff_data in self.metadata[site]['tiffs'].items():
                modality = tiff_data['modality']

                if modality not in self.patches:
                    self.patches[modality] = []

                with rasterio.open(tiff_source) as src:
                    raster_window = Window(0, 0, src.width, src.height)
                    raster_bounds = src.bounds

                    for feature in patches['features']:
                        patch = feature['geometry']['coordinates'][0]
                        x_coords = [point[0] for point in patch]
                        y_coords = [point[1] for point in patch]
                        patch_right = max(x_coords)
                        patch_left = min(x_coords)
                        patch_top = max(y_coords)
                        patch_bottom = min(y_coords)
                        patch_window = from_bounds(patch_left, patch_bottom, patch_right, patch_top, src.transform)
                        array = src.read(tiff_data['selected_bands'], window=patch_window.intersection(raster_window), masked=True)
                        self.patches[modality].append(array)
                        assert array.shape[-1] == array.shape[-2]

        self.patches = {modality: np.ma.stack(patches, axis=0) for modality, patches in self.patches.items()}

        for modality, patches in self.patches.items():
            print(modality, patches.shape)

    def __len__(self):
        return len(self.patches[list(self.patches.keys())[0]])

    def __getitem__(self, patch_id):
        patch_dict = {modality: patches[patch_id] for modality, patches in self.patches.items()}
        normalized_patch_dict = {}

        for modality, patch in patch_dict.items():
            means = np.array(self.statistics[modality]['means']).reshape(-1, 1, 1)
            stds = np.array(self.statistics[modality]['stds']).reshape(-1, 1, 1)
            normalized = (patch - means) / stds
            normalized_patch_dict[modality] = normalized.filled(0).astype(np.float32)

        return patch_id, normalized_patch_dict, self.labels.get(patch_id, -1)
