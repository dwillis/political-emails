"""Seed the Fly volume with the search databases on first start.

The databases are downloaded once from the Hugging Face dataset repo. After
that they live on the volume and are updated in place by
scripts/update_search_db.py (run by the publish-db workflow), so a file that
already exists is never downloaded again: that would overwrite the updates.
"""
import os
from pathlib import Path

from huggingface_hub import hf_hub_download

DATASET = os.environ.get("HF_DATASET", "dpwillis/political-emails-db")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))

for filename in ("publish_state.json", "bodies.db", "emails.db"):
    if (DATA_DIR / filename).exists():
        print(f"present: {filename}", flush=True)
        continue
    print(f"seeding {filename} from {DATASET}", flush=True)
    hf_hub_download(repo_id=DATASET, filename=filename, repo_type="dataset", local_dir=DATA_DIR)
