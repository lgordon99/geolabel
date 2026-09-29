# IMPORTS #
from lightning.pytorch import LightningModule
import numpy as np
import timm
import torch
import torch.nn as nn
import types

class ConvNeXtV2AEncoder(nn.Module):
    def __init__(self, num_bands):
        super().__init__()

        self.model = timm.create_model('convnextv2_atto.fcmae', in_chans=num_bands, num_classes=0, global_pool='', pretrained=True)

        for module in self.model.modules():
            if (dwconv := getattr(module, 'conv_dw', None)) is not None:
                dwconv.forward = types.MethodType((lambda self, x, *args, **kwargs: type(self).forward(self, x.contiguous(), *args, **kwargs)), dwconv)

        self.model.requires_grad_(False)

    def forward(self, images):
        _, _, height, width = images.shape

        if height < 32 or width < 32:
            images = nn.functional.interpolate(images, size=(32, 32), mode='bilinear', align_corners=False)

        embeddings = self.model(images) # extracts the final block's embeddings

        return embeddings

class LinearDecoder(nn.Module):
    def __init__(self):
        super().__init__()

        embedding_dim = 320 # the embedding dimension of the ConvNeXtV2A encoder

        self.decoder = nn.Sequential(nn.AdaptiveAvgPool2d(output_size=1), # global average pooling over the spatial dimensions
                                     nn.Flatten(), # collapses the spatial dimensions
                                     nn.LayerNorm(normalized_shape=embedding_dim, eps=1e-6), # normalizes across the embedding dimension
                                     nn.Linear(in_features=embedding_dim, out_features=1)) # collapses the embedding dimension to the number of classes

    def forward(self, embeddings):
        return self.decoder(embeddings)

class ModalityEncoders(nn.Module):
    def __init__(self, modality_num_bands):
        super().__init__()

        self.encoders = nn.ModuleDict({modality: ConvNeXtV2AEncoder(num_bands) for modality, num_bands in modality_num_bands.items()})

    def forward(self, patch_dict):
        embeddings = {modality: self.encoders[modality](patches) for modality, patches in patch_dict.items()}

        return embeddings

class Decoders(nn.Module):
    def __init__(self, modality_num_bands):
        super().__init__()

        self.decoders = nn.ModuleDict({modality: LinearDecoder() for modality in modality_num_bands})

    def forward(self, embeddings):
        return {modality: self.decoders[modality](modality_embeddings) for modality, modality_embeddings in embeddings.items()}

class GeoLABELModel(nn.Module):
    def __init__(self, modality_num_bands, modality_weights):
        super().__init__()

        self.encoders = ModalityEncoders(modality_num_bands)
        self.decoders = Decoders(modality_num_bands)
        self.modality_weights = modality_weights

    def forward(self, patch_dict):
        predictions = self.decoders(self.encoders(patch_dict))
        weighted_predictions = {modality: predictions[modality] * self.modality_weights[modality] for modality in predictions}
        logits = sum(weighted_predictions.values()).squeeze(-1)
        print(logits.shape)

        return logits

class Model(LightningModule):
    def __init__(self, modality_num_bands, modality_weights):
        super().__init__()

        self.save_hyperparameters()

        self.model = GeoLABELModel(modality_num_bands, modality_weights)
        self.criterion = nn.BCEWithLogitsLoss()

    def configure_optimizers(self):
        return torch.optim.AdamW(self.model.parameters())

    def forward(self, patch_dict):
        return self.model(patch_dict)

    def training_step(self, batch):
        patch_ids, patch_dict, labels = batch
        logit_dict = self.model.decoders(self.model.encoders(patch_dict))
        loss = sum(self.criterion(modality_logits.squeeze(-1), labels.float()) for modality_logits in logit_dict.values())

        return loss
