import json
import random

with open('/frontend/unlabeled_patches.json', 'r') as f:
    unlabeled_patches = json.load(f)

batch_size = min(8, len(unlabeled_patches))
batch_patches = random.sample(unlabeled_patches, batch_size)
print(json.dumps(sorted(batch_patches)))
