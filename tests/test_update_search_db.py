import base64
import gzip
import json
import sqlite3

import pytest

from build_db import build
from tests.test_build_db import rec, write_day
from update_search_db import RAW, decode_days, read_state, update

COMMIT = 'a' * 40


def encode(days):
    return base64.b64encode(gzip.compress('\n'.join(days).encode())).decode()


def seed(tmp_path, records_by_day):
    data = tmp_path / 'seed-data'
    for day, records in records_by_day.items():
        write_day(data, day, records)
    live = tmp_path / 'live'
    live.mkdir()
    build(data, live / 'emails.db', live / 'bodies.db')
    (live / 'publish_state.json').write_text(json.dumps({'commit': 'b' * 40}))
    return live


def fake_fetch(files):
    """files maps repo path -> text; anything else is a 404 (None)."""
    calls = []

    def fetch(url):
        calls.append(url)
        for path, text in files.items():
            if url == RAW.format(repo='dwillis/political-emails', commit=COMMIT, path=path):
                return text.encode()
        return None
    fetch.calls = calls
    return fetch


def jsonl(records):
    return ''.join(json.dumps(r) + '\n' for r in records)


REGISTRY = json.dumps({'entities': [{'id': 'C001', 'name': 'Example PAC', 'aliases': []}]})


def test_decode_days_round_trip_and_rejects_bad_input():
    assert decode_days(encode(['2026-12-05', '2026-12-06'])) == ['2026-12-05', '2026-12-06']
    with pytest.raises(ValueError):
        decode_days(encode(['2026-12-05', '../../etc/passwd']))


def test_update_upserts_changed_days_and_records_commit(tmp_path):
    live = seed(tmp_path, {'2026-12-05': [rec('a', '2026-12-05', subject='Old')]})
    fetch = fake_fetch({
        'data/2026/12/2026-12-05.jsonl': jsonl([rec('a', '2026-12-05', subject='New')]),
        'data/2026/12/2026-12-06.jsonl': jsonl([rec('b', '2026-12-06')]),
        'config/committee_registry.json': REGISTRY,
    })
    stats = update(live, COMMIT, ['2026-12-05', '2026-12-06'], fetch=fetch)
    conn = sqlite3.connect(live / 'emails.db')
    assert conn.execute('select unique_id, subject from emails order by unique_id').fetchall() == [('a', 'New'), ('b', 'Hello')]
    assert conn.execute("select count(*) from emails_fts where emails_fts match 'new'").fetchone()[0] == 1
    assert read_state(live)['commit'] == COMMIT
    assert stats['emails'] == 2
    assert conn.execute('pragma journal_mode').fetchone()[0] == 'delete'


def test_deleted_day_file_removes_its_rows(tmp_path):
    live = seed(tmp_path, {'2026-12-05': [rec('a', '2026-12-05')], '2026-12-06': [rec('b', '2026-12-06')]})
    fetch = fake_fetch({'config/committee_registry.json': REGISTRY})
    update(live, COMMIT, ['2026-12-05'], fetch=fetch)
    rows = sqlite3.connect(live / 'emails.db').execute('select unique_id from emails').fetchall()
    assert rows == [('b',)]


def test_failed_download_leaves_state_unchanged(tmp_path):
    live = seed(tmp_path, {'2026-12-05': [rec('a', '2026-12-05')]})

    def broken(url):
        raise OSError('network down')
    with pytest.raises(OSError):
        update(live, COMMIT, ['2026-12-05'], fetch=broken)
    assert read_state(live)['commit'] == 'b' * 40
    assert sqlite3.connect(live / 'emails.db').execute('select count(*) from emails').fetchone()[0] == 1


def test_rejects_bad_commit(tmp_path):
    live = seed(tmp_path, {'2026-12-05': [rec('a', '2026-12-05')]})
    with pytest.raises(ValueError):
        update(live, 'main; rm -rf /', ['2026-12-05'], fetch=fake_fetch({}))
