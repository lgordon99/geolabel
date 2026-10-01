# IMPORTS #

from torch.utils.data import default_collate
import json
import numpy as np
import random
import torch

# FUNCTIONS #

def get_batch_patch_ids(active_learning_strategy, unlabeled_patch_ids, unlabeled_patch_ranks=None, model=None, datamodule=None):
    batch_size = min(8, len(unlabeled_patch_ids))

    if active_learning_strategy == 'Random':
        return random.sample(unlabeled_patch_ids, batch_size) # random sampling
    elif active_learning_strategy == 'Heuristic':
        pairs = list(zip(unlabeled_patch_ids, unlabeled_patch_ranks))
        pairs.sort(key=lambda x: x[1]) # sorting by ranks
        return [patch_id for patch_id, _ in pairs[:batch_size]]
    elif active_learning_strategy in ['Uncertainty', 'Certainty']:
        device = next(model.parameters()).device

        def generate():
            predictions = {}
            num_processed_patches = 0
            num_unlabeled_patches = len(datamodule.unlabeled_ids)
            model.eval()

            with torch.no_grad():
                for patch_ids, patch_dict, _ in datamodule.unlabeled_dataloader():
                    patch_dict = {modality: modality_patches.to(device) for modality, modality_patches in patch_dict.items()}
                    logits = model(patch_dict)

                    for patch_id, logit in zip(patch_ids, logits):
                        predictions[patch_id.item()] = logit.item()
                        num_processed_patches += 1
                        yield json.dumps({'progress': round(num_processed_patches / num_unlabeled_patches * 100)}) + '\n'

            if active_learning_strategy == 'Uncertainty':
                ranked = sorted(predictions.items(), key=lambda x: abs(x[1])) # sorts logits from lowest magnitude (most uncertain) to highest magnitude (least uncertain)
            else:
                ranked = sorted(predictions.items(), key=lambda x: x[1], reverse=True) # sorts logits from highest to lowest

            batch_patch_ids = [patch_id for patch_id, _ in ranked[:batch_size]]
            yield json.dumps({'batch_patch_ids': batch_patch_ids}) + '\n'

        return generate()
    elif active_learning_strategy == 'MultimodAL':
        device = next(model.parameters()).device

        def generate():
            pairs = list(zip(unlabeled_patch_ids, unlabeled_patch_ranks))
            pairs.sort(key=lambda x: x[1]) # sorting by ranks
            i = 0
            batch_patch_ids = []
            model.eval()

            while len(batch_patch_ids) < batch_size:
                patch_id = pairs[i][0]

                with torch.no_grad():
                    _, patch_dict, _ = datamodule.dataset[patch_id]
                    patch_dict_tensor = default_collate([patch_dict])
                    patch_dict = {modality: modality_patches.to(device) for modality, modality_patches in patch_dict_tensor.items()}
                    logit = model(patch_dict)
                    prediction = torch.sigmoid(logit).item()

                classification = np.random.binomial(1, prediction)
                i += 1

                if classification == 1:
                    batch_patch_ids.append(patch_id)
                    yield json.dumps({'progress': round(len(batch_patch_ids) / batch_size * 100)}) + '\n'

                if i == len(pairs):
                    break

            yield json.dumps({'batch_patch_ids': batch_patch_ids}) + '\n'

        return generate()
