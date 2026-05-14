# IMPORTS #
from dataset import GeoLABELDataset
from lightning.pytorch import LightningDataModule
from torch.utils.data import DataLoader, Subset

class GeoLABELDataModule(LightningDataModule):
    def __init__(self, metadata_path, patch_paths, statistics):
        super().__init__()

        self.dataset = GeoLABELDataset(metadata_path, patch_paths, statistics)
        self.labeled_ids = []
        self.unlabeled_ids = list(range(len(self.dataset)))
        self.batch_size = 8

    def labeled_dataloader(self):
        return DataLoader(Subset(self.dataset, self.labeled_ids), batch_size=self.batch_size, shuffle=True)

    def unlabeled_dataloader(self):
        return DataLoader(Subset(self.dataset, self.unlabeled_ids), batch_size=self.batch_size)

    def update_labels(self, new_labels):
        self.dataset.labels.update(new_labels)
        new_labeled_ids = new_labels.keys()
        self.labeled_ids = list(set(self.labeled_ids) | new_labeled_ids)
        self.unlabeled_ids = list(set(self.unlabeled_ids) - new_labeled_ids)
