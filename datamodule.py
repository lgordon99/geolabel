# IMPORTS #
from dataset import GeoLABELDataset
from lightning.pytorch import LightningDataModule
from torch.utils.data import DataLoader, Sampler, Subset
import random

class BalancedSampler(Sampler):
    def __init__(self, dataset, labeled_ids):
        self.dataset = dataset
        self.labeled_ids = labeled_ids

    def __iter__(self):
        detection_ids = [patch_id for patch_id, label in self.dataset.patch_labels.items() if label == 1]
        empty_ids = [patch_id for patch_id, label in self.dataset.patch_labels.items() if label == 0]

        if len(detection_ids) > 0 and len(empty_ids) > len(detection_ids):
            empty_ids = random.sample(empty_ids, len(detection_ids))

        patch_ids = detection_ids + empty_ids
        random.shuffle(patch_ids)

        return iter(patch_ids)

    def __len__(self):
        num_detection_ids = sum(1 for patch_id, label in self.dataset.patch_labels.items() if label == 1)
        num_empty_ids = sum(1 for patch_id, label in self.dataset.patch_labels.items() if label == 0)

        return num_detection_ids + min(num_detection_ids, num_empty_ids) if num_detection_ids > 0 else num_empty_ids

class GeoLABELDataModule(LightningDataModule):
    def __init__(self, metadata_path, patch_paths, statistics):
        super().__init__()

        self.dataset = GeoLABELDataset(metadata_path, patch_paths, statistics)
        self.labeled_ids = []
        self.unlabeled_ids = list(range(len(self.dataset)))
        self.batch_size = 8

    def labeled_dataloader(self):
        return DataLoader(self.dataset, batch_size=self.batch_size, sampler=BalancedSampler(self.dataset, self.labeled_ids))

    def unlabeled_dataloader(self):
        return DataLoader(Subset(self.dataset, self.unlabeled_ids), batch_size=self.batch_size)

    def update_labels(self, patch_labels):
        self.dataset.patch_labels = patch_labels
        self.labeled_ids = [patch_id for patch_id, label in patch_labels.items() if label != -1]
        self.unlabeled_ids = [patch_id for patch_id, label in patch_labels.items() if label == -1]
