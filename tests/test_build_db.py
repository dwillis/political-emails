import json
import sqlite3

from build_db import build


def rec(uid, day, subject='Hello', body='Body text', urls=None, **extra):
    r = {
        'unique_id': uid, 'message_id': f'<{uid}@x>', 'name': 'Sender', 'email': 's@example.org',
        'subject': subject, 'domain': 'example.org', 'party': 'D', 'disclaimer': True,
        'disclaimer_text': 'Paid for by Example PAC', 'date': f'{day}T12:00:00+00:00',
        'year': int(day[:4]), 'month': int(day[5:7]), 'day': int(day[8:]), 'hour': 12, 'minute': 0,
        'body': body, 'clean_body': body, 'urls': urls or [], 'committee': 'Example PAC',
        'committee_source': 'disclaimer', 'committee_fec_id': 'C001', 'committee_canonical': 'Example PAC',
        'party_source': 'committee-name',
    }
    r.update(extra)
    return r


def write_day(data_dir, day, records):
    path = data_dir / day[:4] / day[5:7] / f'{day}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in records))


def paths(tmp_path):
    return tmp_path / 'data', tmp_path / 'emails.db', tmp_path / 'bodies.db'


def test_emails_and_bodies_split(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', body='**Bold** text')])
    build(data, db, bodies)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = conn.execute('select * from emails').fetchone()
    assert row['unique_id'] == 'a1'
    assert row['committee_canonical'] == 'Example PAC'
    assert row['disclaimer'] == 1
    assert 'body' not in row.keys()
    assert 'clean_body' not in row.keys()
    text = conn.execute('select t.unique_id, t.clean_body from email_text t where t.rowid = ?', (row['rowid'] if 'rowid' in row.keys() else conn.execute('select rowid from emails').fetchone()[0],)).fetchone()
    assert tuple(text) == ('a1', '**Bold** text')
    assert sqlite3.connect(bodies).execute('select body from bodies where unique_id = ?', ('a1',)).fetchone()[0] == '**Bold** text'


def test_urls_with_anchor_and_donation_flag(tmp_path):
    data, db, bodies = paths(tmp_path)
    give = 'https://secure.actblue.com/donate/test'
    unsub = 'https://example.org/unsubscribe'
    body = f'[Chip in]({give}) [Unsubscribe]({unsub})'
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', body=body, urls=[give, unsub])])
    build(data, db, bodies)
    rows = sqlite3.connect(db).execute(
        'select host, url, anchor_text, is_donation from email_urls order by host').fetchall()
    assert rows == [
        ('example.org', None, 'Unsubscribe', 0),
        ('secure.actblue.com', give, 'Chip in', 1),
    ]
    assert sqlite3.connect(db).execute('select url_count, donation_link_count from emails').fetchone() == (2, 1)
    assert sqlite3.connect(db).execute('select distinct year from email_urls').fetchall() == [(2026,)]


def test_full_text_search(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', body='The deadline is midnight'),
                                   rec('a2', '2026-11-01', body='Thank you for your support')])
    build(data, db, bodies)
    hits = sqlite3.connect(db).execute(
        "select e.unique_id from emails_fts f join emails e on e.rowid = f.rowid where emails_fts match 'deadline'"
    ).fetchall()
    assert hits == [('a1',)]


def test_rebuild_is_idempotent_and_updates_index(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', subject='Old subject',
                                       urls=['https://example.org/x'])])
    build(data, db, bodies)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', subject='Fresh subject',
                                       urls=['https://example.org/x'])])
    build(data, db, bodies)
    conn = sqlite3.connect(db)
    assert conn.execute('select count(*) from emails').fetchone()[0] == 1
    assert conn.execute('select count(*) from email_urls').fetchone()[0] == 1
    assert conn.execute("select count(*) from emails_fts where emails_fts match 'fresh'").fetchone()[0] == 1
    assert conn.execute("select count(*) from emails_fts where emails_fts match 'old'").fetchone()[0] == 0
    assert conn.execute("pragma integrity_check").fetchone()[0] == 'ok'


def test_since_skips_older_files(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-10-31', [rec('old', '2026-10-31')])
    write_day(data, '2026-11-01', [rec('new', '2026-11-01')])
    stats = build(data, db, bodies, since='2026-11-01')
    assert stats['emails'] == 1
    assert sqlite3.connect(db).execute('select unique_id from emails').fetchall() == [('new',)]


def test_missing_unique_id_gets_stable_fallback(tmp_path):
    data, db, bodies = paths(tmp_path)
    r = rec(None, '2026-11-01')
    del r['unique_id']
    write_day(data, '2026-11-01', [r])
    build(data, db, bodies)
    build(data, db, bodies)
    ids = sqlite3.connect(db).execute('select unique_id from emails').fetchall()
    assert len(ids) == 1 and len(ids[0][0]) == 64


def test_committees_from_registry(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01')])
    registry = tmp_path / 'registry.json'
    registry.write_text(json.dumps({'entities': [
        {'id': 'C001', 'fec_id': 'C001', 'name': 'Example PAC', 'aliases': ['EPAC'],
         'party': 'D', 'status': 'human', 'type': 'federal-pac'}]}))
    build(data, db, bodies, registry_path=registry)
    row = sqlite3.connect(db).execute('select id, name, aliases, type from committees').fetchone()
    assert row == ('C001', 'Example PAC', '["EPAC"]', 'federal-pac')


def test_rebuilding_a_day_removes_records_no_longer_in_it(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('keep', '2026-11-01'), rec('gone', '2026-11-01', urls=['https://example.org/x'])])
    write_day(data, '2026-11-02', [rec('other', '2026-11-02')])
    build(data, db, bodies)
    write_day(data, '2026-11-01', [rec('keep', '2026-11-01')])
    build(data, db, bodies, since='2026-11-01')
    conn = sqlite3.connect(db)
    assert sorted(r[0] for r in conn.execute('select unique_id from emails')) == ['keep', 'other']
    assert conn.execute("select count(*) from email_urls where unique_id = 'gone'").fetchone()[0] == 0
    assert sorted(r[0] for r in conn.execute('select unique_id from email_text')) == ['keep', 'other']
    assert conn.execute("select count(*) from emails_fts where emails_fts match 'body'").fetchone()[0] == 2
    assert conn.execute('select count(*) from emails e join email_text t on t.rowid = e.rowid where t.unique_id = e.unique_id').fetchone()[0] == 2
    assert sqlite3.connect(bodies).execute("select count(*) from bodies where unique_id = 'gone'").fetchone()[0] == 0
    assert conn.execute("pragma integrity_check").fetchone()[0] == 'ok'


def test_explicit_file_list(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-10-01', [rec('a', '2026-10-01')])
    write_day(data, '2026-11-01', [rec('b', '2026-11-01')])
    stats = build(data, db, bodies, files=[data / '2026' / '10' / '2026-10-01.jsonl'])
    assert stats['emails'] == 1
    assert sqlite3.connect(db).execute('select unique_id, source_day from emails').fetchall() == [('a', '2026-10-01')]


def test_fts_rowids_are_email_rowids(tmp_path):
    data, db, bodies = paths(tmp_path)
    write_day(data, '2026-11-01', [rec('a1', '2026-11-01', body='alpha'), rec('a2', '2026-11-01', body='beta')])
    build(data, db, bodies)
    write_day(data, '2026-11-01', [rec('a2', '2026-11-01', body='gamma'), rec('a3', '2026-11-01', body='alpha')])
    build(data, db, bodies)
    conn = sqlite3.connect(db)
    hits = conn.execute(
        "select e.unique_id from emails e where e.rowid in (select rowid from emails_fts where emails_fts match 'alpha')"
    ).fetchall()
    assert hits == [('a3',)]
    assert conn.execute("pragma integrity_check").fetchone()[0] == 'ok'
    conn.execute("insert into emails_fts(emails_fts, rank) values ('integrity-check', 1)")
