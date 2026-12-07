"""Apply changed day files to the search databases on the Fly volume.

Runs on the Fly machine (see .github/workflows/publish-db.yml), next to the
databases Datasette is serving. For one commit of this repo it downloads only
the named day files (plus the committee registry) from GitHub, upserts them
with build_db.build(live=True), and records the commit in
publish_state.json. A day file that no longer exists at that commit has its
rows removed.

Every download happens before the databases are touched, so a network failure
leaves them and publish_state.json unchanged.

Usage (days are gzip-compressed, base64-encoded, newline-separated YYYY-MM-DD):
    python update_search_db.py --commit <sha> --days-gz <base64> [--data-dir /data]
"""
import argparse
import base64
import gzip
import json
import re
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from build_db import build

REPO = 'dwillis/political-emails'
RAW = 'https://raw.githubusercontent.com/{repo}/{commit}/{path}'
REGISTRY_PATH = 'config/committee_registry.json'
DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SHA = re.compile(r'^[0-9a-f]{40}$')


def decode_days(value):
    days = [d.strip() for d in gzip.decompress(base64.b64decode(value)).decode().splitlines() if d.strip()]
    bad = [d for d in days if not DAY.match(d)]
    if bad:
        raise ValueError(f'not YYYY-MM-DD: {bad[:3]}')
    return days


def day_path(day):
    return f'data/{day[:4]}/{day[5:7]}/{day}.jsonl'


def fetch_url(url):
    """Return the body, or None for a 404 (the file was deleted at that commit)."""
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def read_state(data_dir):
    path = Path(data_dir) / 'publish_state.json'
    return json.loads(path.read_text()) if path.exists() else {}


def update(data_dir, commit, days, fetch=fetch_url, repo=REPO):
    if not SHA.match(commit):
        raise ValueError(f'not a full commit sha: {commit!r}')
    data_dir = Path(data_dir)
    with tempfile.TemporaryDirectory(dir=data_dir) as stage:
        stage = Path(stage)
        files = []
        for day in days:
            path = day_path(day)
            body = fetch(RAW.format(repo=repo, commit=commit, path=path))
            target = stage / path
            if body is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
            files.append(target)
        registry = fetch(RAW.format(repo=repo, commit=commit, path=REGISTRY_PATH))
        registry_path = None
        if registry is not None:
            registry_path = stage / REGISTRY_PATH
            registry_path.parent.mkdir(parents=True, exist_ok=True)
            registry_path.write_bytes(registry)
        stats = build(stage / 'data', data_dir / 'emails.db', data_dir / 'bodies.db',
                      files=files, registry_path=registry_path, live=True)
    state = {'commit': commit, 'published_at': datetime.now(timezone.utc).isoformat(), 'stats': stats}
    tmp = data_dir / 'publish_state.json.tmp'
    tmp.write_text(json.dumps(state))
    tmp.replace(data_dir / 'publish_state.json')
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--commit', required=True)
    parser.add_argument('--days-gz', required=True)
    parser.add_argument('--data-dir', default='/data')
    parser.add_argument('--repo', default=REPO)
    args = parser.parse_args()
    stats = update(args.data_dir, args.commit, decode_days(args.days_gz), repo=args.repo)
    print(json.dumps(stats))


if __name__ == '__main__':
    main()
