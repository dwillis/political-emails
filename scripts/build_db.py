"""Build the SQLite databases behind the Datasette search site.

Writes two files:

* ``emails.db``: one row per email in ``emails`` (metadata only, so the table
  stays small enough to cache), its text in ``email_text`` (same rowid), an
  FTS5 index over subject, sender name, clean body and committee whose rowids
  are ``emails`` rowids, the links in each email, and the committee registry.
* ``bodies.db``: the html2text markdown body of each email, keyed by
  ``unique_id``. It is kept apart so the searchable database stays small; only
  single-email pages read it.

Rows are upserted by ``unique_id``, so the same command handles a full build
and a daily increment (``--since YYYY-MM-DD``).

Usage:
    uv run python scripts/build_db.py [--since 2026-11-01] [--db emails.db] [--bodies-db bodies.db]
"""
import argparse
import hashlib
import html
import json
import sqlite3
import time
from pathlib import Path

from donation_pilot import LINK, donation_links, host
from utils import DATA_DIR

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / 'config' / 'committee_registry.json'

EMAIL_COLUMNS = [
    'unique_id', 'source_day', 'message_id', 'date', 'year', 'month', 'day', 'hour', 'minute',
    'name', 'email', 'domain', 'subject', 'party', 'party_source',
    'disclaimer', 'disclaimer_text', 'committee', 'committee_source',
    'committee_fec_id', 'committee_canonical',
    'url_count', 'donation_link_count',
]
TEXT_COLUMNS = ['unique_id', 'subject', 'name', 'clean_body', 'committee']

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    unique_id TEXT PRIMARY KEY,
    source_day TEXT,
    message_id TEXT,
    date TEXT,
    year INTEGER, month INTEGER, day INTEGER, hour INTEGER, minute INTEGER,
    name TEXT,
    email TEXT,
    domain TEXT,
    subject TEXT,
    party TEXT,
    party_source TEXT,
    disclaimer INTEGER,
    disclaimer_text TEXT,
    committee TEXT,
    committee_source TEXT,
    committee_fec_id TEXT,
    committee_canonical TEXT,
    url_count INTEGER,
    donation_link_count INTEGER
);
CREATE INDEX IF NOT EXISTS emails_date ON emails(date);
CREATE INDEX IF NOT EXISTS emails_committee_canonical ON emails(committee_canonical);
CREATE INDEX IF NOT EXISTS emails_committee_fec_id ON emails(committee_fec_id);
CREATE INDEX IF NOT EXISTS emails_party ON emails(party);
CREATE INDEX IF NOT EXISTS emails_domain ON emails(domain);
CREATE INDEX IF NOT EXISTS emails_year ON emails(year);
CREATE INDEX IF NOT EXISTS emails_source_day ON emails(source_day);

-- Text for search and display, kept out of emails so that table stays small.
-- rowid always equals the email's rowid in emails.
CREATE TABLE IF NOT EXISTS email_text (
    rowid INTEGER PRIMARY KEY,
    unique_id TEXT NOT NULL UNIQUE REFERENCES emails(unique_id),
    subject TEXT,
    name TEXT,
    clean_body TEXT,
    committee TEXT
);

CREATE TABLE IF NOT EXISTS email_urls (
    unique_id TEXT NOT NULL REFERENCES emails(unique_id),
    year INTEGER,
    host TEXT,
    url TEXT,
    anchor_text TEXT,
    is_donation INTEGER,
    selection_reason TEXT
);
CREATE INDEX IF NOT EXISTS email_urls_unique_id ON email_urls(unique_id);
CREATE INDEX IF NOT EXISTS email_urls_host ON email_urls(host);
CREATE INDEX IF NOT EXISTS email_urls_donation ON email_urls(year, host, unique_id) WHERE is_donation = 1;

CREATE TABLE IF NOT EXISTS committees (
    id TEXT PRIMARY KEY,
    fec_id TEXT,
    name TEXT,
    aliases TEXT,
    party TEXT,
    type TEXT,
    status TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS emails_fts USING fts5(
    subject, name, clean_body, committee,
    content='email_text', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS email_text_ai AFTER INSERT ON email_text BEGIN
    INSERT INTO emails_fts(rowid, subject, name, clean_body, committee)
    VALUES (new.rowid, new.subject, new.name, new.clean_body, new.committee);
END;
CREATE TRIGGER IF NOT EXISTS email_text_ad AFTER DELETE ON email_text BEGIN
    INSERT INTO emails_fts(emails_fts, rowid, subject, name, clean_body, committee)
    VALUES ('delete', old.rowid, old.subject, old.name, old.clean_body, old.committee);
END;
CREATE TRIGGER IF NOT EXISTS email_text_au AFTER UPDATE ON email_text BEGIN
    INSERT INTO emails_fts(emails_fts, rowid, subject, name, clean_body, committee)
    VALUES ('delete', old.rowid, old.subject, old.name, old.clean_body, old.committee);
    INSERT INTO emails_fts(rowid, subject, name, clean_body, committee)
    VALUES (new.rowid, new.subject, new.name, new.clean_body, new.committee);
END;
"""

BODIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS bodies (
    unique_id TEXT PRIMARY KEY,
    body TEXT
);
"""

UPSERT_EMAIL = (
    f"INSERT INTO emails ({', '.join(EMAIL_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in EMAIL_COLUMNS)}) "
    f"ON CONFLICT(unique_id) DO UPDATE SET "
    + ', '.join(f'{c} = excluded.{c}' for c in EMAIL_COLUMNS if c != 'unique_id')
)
UPSERT_TEXT = (
    f"INSERT INTO email_text (rowid, {', '.join(TEXT_COLUMNS)}) "
    f"VALUES (?, {', '.join('?' for _ in TEXT_COLUMNS)}) "
    f"ON CONFLICT(rowid) DO UPDATE SET "
    + ', '.join(f'{c} = excluded.{c}' for c in TEXT_COLUMNS)
)


def email_id(record, line):
    """The record's unique_id, or a stable hash for the few records without one."""
    if record.get('unique_id'):
        return record['unique_id']
    basis = record.get('message_id') or line
    return hashlib.sha256(basis.encode()).hexdigest()


def link_rows(uid, record):
    """One row per URL in the email: host, anchor text and donation flag.

    The full URL is kept only for donation links. Other links are mostly
    tracking redirects that average ~390 characters, carry recipient tokens and
    would more than double the database; their host and link text remain.
    """
    body = record.get('body') or ''
    anchors = {}
    for match in LINK.finditer(body):
        url = html.unescape(match[2])
        if match[1].strip():
            anchors.setdefault(url, []).append(match[1].strip())
    donations = {link['url']: link['selection_reason'] for link in donation_links(record)}
    urls = {html.unescape(u) for u in record.get('urls') or []} | set(anchors)
    rows = []
    for url in sorted(urls):
        hostname = host(url)
        if not hostname:
            continue
        anchor = ' | '.join(dict.fromkeys(anchors.get(url, []))) or None
        reason = donations.get(url)
        is_donation = reason is not None
        rows.append((uid, record.get('year'), hostname, url if is_donation else None, anchor, int(is_donation), reason))
    return rows


def email_row(uid, source_day, record, links):
    values = dict(record)
    values['unique_id'] = uid
    values['source_day'] = source_day
    values['disclaimer'] = None if record.get('disclaimer') is None else int(bool(record['disclaimer']))
    values['url_count'] = len(links)
    values['donation_link_count'] = sum(row[5] for row in links)
    return [values.get(c) for c in EMAIL_COLUMNS]


def load_committees(conn, registry_path):
    entities = json.loads(Path(registry_path).read_text()).get('entities', [])
    conn.execute('DELETE FROM committees')
    conn.executemany(
        'INSERT OR REPLACE INTO committees (id, fec_id, name, aliases, party, type, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
        [(e.get('id'), e.get('fec_id'), e.get('name'), json.dumps(e.get('aliases') or [], ensure_ascii=False),
          e.get('party'), e.get('type'), e.get('status')) for e in entities if e.get('id')],
    )
    return len(entities)


def day_files(data_dir, since=None):
    for path in sorted(Path(data_dir).glob('*/*/*.jsonl')):
        if since and path.stem < since:
            continue
        yield path


def remove_stale(conn, bodies, source_day, keep):
    """Delete rows from a day file that the file no longer contains."""
    stale = [uid for (uid,) in conn.execute('SELECT unique_id FROM emails WHERE source_day = ?', (source_day,))
             if uid not in keep]
    for uid in stale:
        conn.execute('DELETE FROM email_urls WHERE unique_id = ?', (uid,))
        conn.execute('DELETE FROM email_text WHERE unique_id = ?', (uid,))
        conn.execute('DELETE FROM emails WHERE unique_id = ?', (uid,))
        bodies.execute('DELETE FROM bodies WHERE unique_id = ?', (uid,))
    return len(stale)


def connect(db_path, schema, live=False):
    """Open a database for writing.

    A full build uses WAL for speed. ``live`` is for a database that Datasette
    is serving: it keeps the rollback journal (Datasette's read-only
    connections cannot open a WAL database reliably) and waits for readers.
    """
    conn = sqlite3.connect(db_path, timeout=60 if live else 5)
    if not live:
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute('PRAGMA synchronous = NORMAL')
    conn.executescript(schema)
    return conn


def build(data_dir, db_path, bodies_path, since=None, files=None, registry_path=None, verbose=False, live=False):
    """Upsert day files into the databases.

    ``files`` (an explicit list of day-file paths) takes precedence over
    ``since``. A listed file that no longer exists has all its rows removed.
    ``live`` updates databases that are being served (see ``connect``).
    """
    conn = connect(db_path, SCHEMA, live)
    bodies = connect(bodies_path, BODIES_SCHEMA, live)
    stats = {'files': 0, 'emails': 0, 'urls': 0, 'removed': 0}
    started = time.time()
    paths = [Path(f) for f in files] if files is not None else day_files(data_dir, since)
    for path in paths:
        seen = set()
        if not path.exists():
            stats['removed'] += remove_stale(conn, bodies, path.stem, seen)
            conn.commit()
            bodies.commit()
            continue
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                uid = email_id(record, line)
                seen.add(uid)
                links = link_rows(uid, record)
                conn.execute(UPSERT_EMAIL, email_row(uid, path.stem, record, links))
                (rowid,) = conn.execute('SELECT rowid FROM emails WHERE unique_id = ?', (uid,)).fetchone()
                conn.execute(UPSERT_TEXT, [rowid, uid] + [record.get(c) for c in TEXT_COLUMNS[1:]])
                conn.execute('DELETE FROM email_urls WHERE unique_id = ?', (uid,))
                conn.executemany('INSERT INTO email_urls VALUES (?, ?, ?, ?, ?, ?, ?)', links)
                bodies.execute('INSERT OR REPLACE INTO bodies (unique_id, body) VALUES (?, ?)',
                               (uid, record.get('body')))
                stats['emails'] += 1
                stats['urls'] += len(links)
        stats['removed'] += remove_stale(conn, bodies, path.stem, seen)
        conn.commit()
        bodies.commit()
        stats['files'] += 1
        if verbose and stats['files'] % 100 == 0:
            print(f"{path.stem}: {stats['emails']:,} emails, {time.time() - started:.0f}s", flush=True)
    if registry_path:
        stats['committees'] = load_committees(conn, registry_path)
        conn.commit()
    if live:
        conn.close()
        bodies.close()
        return stats
    conn.execute("INSERT INTO emails_fts(emails_fts) VALUES ('optimize')")
    conn.commit()
    for c in (conn, bodies):
        c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        c.execute('PRAGMA journal_mode = DELETE')
        c.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--data-dir', default=DATA_DIR)
    parser.add_argument('--db', default=str(ROOT / 'emails.db'))
    parser.add_argument('--bodies-db', default=str(ROOT / 'bodies.db'))
    parser.add_argument('--since', help='only read day files dated on or after YYYY-MM-DD')
    parser.add_argument('--files-from', help='read the day files listed in this file, one path per line '
                        '(a missing file removes its rows); overrides --since')
    parser.add_argument('--registry', default=str(REGISTRY))
    args = parser.parse_args()
    files = None
    if args.files_from:
        files = [line.strip() for line in Path(args.files_from).read_text().splitlines() if line.strip()]
    stats = build(args.data_dir, args.db, args.bodies_db, since=args.since, files=files,
                  registry_path=args.registry, verbose=True)
    print(json.dumps(stats))


if __name__ == '__main__':
    main()
