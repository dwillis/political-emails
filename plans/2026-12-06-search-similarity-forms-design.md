# A more useful political-emails site: search, similarity, tactics and a contribution-form archive

> **Update (Phase 1 as built):** Docker Spaces need a paid Hugging Face plan, so
> the search site runs on Fly.io instead (`datasette/`). The databases live on a
> Fly volume and are updated in place daily by `scripts/update_search_db.py`
> over `fly ssh`; the Hugging Face dataset only seeds an empty volume. Email
> text is in `email_text`, separate from `emails`, to keep searches fast. See
> the README's "Search Site" section.

## Context

The archive holds about 689,000 fundraising emails (2015–2026, 8.4 GB of daily JSONL), but the public site only shows aggregate charts, a committees/domains lookup and the last 24 hours. Nobody can search email text, open a single email, see which emails share copy, or see what the "donate" link actually led to. The goal is to let reporters and researchers study the *habits* of fundraising email: what is said, how often, by whom, with what pressure tactics, and where the money link goes.

Decisions already made:

- **Hosting:** add a Datasette backend over SQLite (FTS5) on a Hugging Face Docker Space, following the `dpwillis/congress-press-search` pattern: the Space holds no data, downloads the database from a Hugging Face dataset repo at startup, and a GitHub Action publishes the database daily and restarts the Space. The static dashboard stays on GitHub Pages and links into it.
- **Redirects:** the form archiver follows *all* donation-link redirects, accepting that each one registers a click.

Constraints found in the repo:

- No raw HTML is stored; `body` is html2text markdown, `clean_body` is stripped text, `urls` is the unique URL list (`scripts/process_email.py:338-348, 451-488`).
- Bodies and URLs contain the recipient's first name and tracking tokens. These are already public in the repo and downloads, but new pages and archived URLs should not amplify them.
- The repo is already about 15 GB in `.git`; nothing large should be added to it.
- Dependencies are managed with uv; tests run with `uv run pytest` (no CI runs them today).

## Phase 1 — Database, search and per-email pages

**New `scripts/build_db.py`** (stdlib `sqlite3`, plus `sqlite-utils` in a new `site-db` uv group):

- Reads `data/YYYY/MM/*.jsonl` and upserts by `unique_id`, so it works for a full build and for `--since DATE` daily increments.
- Tables:
  - `emails` — all existing fields; `urls` moved out.
  - `email_urls` — `email_id, url, host, anchor_text, is_donation` (reuse `donation_links()` and the `LINK` regex from `scripts/donation_pilot.py:24, 58-79`).
  - `committees` — loaded from `config/committee_registry.json`.
  - `emails_fts` — FTS5 external-content index on `subject, name, clean_body, committee`.
- Indexes on `date, committee_canonical, party, domain`.

**Datasette Space** (new Space repo, e.g. `political-emails-search`, mirroring `congress-press-search`):

- `Dockerfile` (python:3.12-slim, `datasette<1.0`, `datasette-search-all`, `datasette-json-html`, `huggingface_hub`), `fetch.py` (`hf_hub_download` of `emails.db` from a dataset repo, e.g. `political-emails-db`) and `start.sh` (same time-limit and row-limit settings, port 7860).
- `metadata.yml` and custom templates live in this GitHub repo under a new `datasette/` directory and are fetched at startup, as congress-press does with its `metadata.yml`. Facets: party, year, committee, domain, disclaimer. Plus canned queries and licence/source text.
- Custom templates: a search page (query, date range, party, committee) and an email page showing subject, sender name vs. committee, rendered body, links and "similar emails" (filled in Phase 3).

**Database size.** With both `body` and `clean_body` plus the FTS index, expect roughly 10 GB, which is much larger than a press-release database and slow to download on each Space restart. To keep it smaller, `emails.db` stores `clean_body` (searchable) and the markdown `body` goes in a second file, `bodies.db`, attached by Datasette and only read on email pages. Measure both on a one-year build before settling this.

**Daily update** (new `.github/workflows/publish-db.yml`, run after `collect.yml`):

1. Sparse-checkout only the recent `data/` day files (a full checkout plus the database will not fit on a GitHub runner's disk).
2. Download the current database from the dataset repo, run `build_db.py --since`, upload it back, and call the Hugging Face restart-Space API.
3. A full local build (`uv run scripts/build_db.py`) seeds the dataset repo once.

Needs an `HF_TOKEN` repository secret with write access to the dataset and Space.

**Static site:** `scripts/build_site.py` gets a search box and links from the committees, domains and "past 24 hours" lists into the Datasette pages.

## Phase 2 — Contribution-form archive (start early; forms disappear)

Promote the pilot into **`scripts/archive_forms.py`**, run in `collect.yml` right after new emails are committed:

1. **Select** donation links from new emails with `donation_links()`. Never follow links matching the pilot's `EXCLUDE` patterns (unsubscribe, preferences, view-in-browser).
2. **Resolve** every redirect chain with a cookie-less client, recording each hop and the final URL.
3. **Canonicalise** the final URL: keep platform, form slug and `refcode`; drop recipient tokens and prefilled personal fields. The canonical URL is the form's key.
4. **Capture** each canonical form the first time it is seen, and again when its content hash changes: saved HTML plus a full-page screenshot, using Playwright (already in the `screenshots` group) instead of the pilot's Firecrawl CLI, so recipient-token URLs are not sent to a third party. Fresh browser context each time; never submit anything.
5. **Parse** what the form reveals:
   - platform, form title, headline copy
   - recipient committees and split (`embedded_actblue()` at `scripts/donation_pilot.py:119`; add WinRed and Anedot parsers)
   - suggested amounts and which is preselected
   - recurring-donation default and any pre-checked boxes
   - match or deadline claims on the form itself
6. **Store** snapshots outside git in a second Hugging Face dataset repo (e.g. `political-email-forms`), uploaded by the same workflow; store metadata in new tables `forms`, `form_captures` and `email_forms` (email → redirect chain → form).

Backfill: old tracking redirects are mostly dead, so backfill only direct `actblue.com` / `winred.com` / `anedot.com` URLs, plus redirects from the last few weeks.

Site additions: a form page (screenshot, parsed fields, every email that linked to it, capture history) and form facets on search ("emails whose form pre-checks monthly giving").

Optional, needs your say-so: also submit canonical (token-free) URLs to the Wayback Machine as an independent copy.

## Phase 3 — Similarity

**Near-duplicate copy** — new `scripts/build_similarity.py`, `datasketch` MinHash over word 5-shingles of `clean_body`, with LSH:

- `copy_clusters` — cluster id, size, first and last seen, number of committees.
- `email_similar` — top neighbours per email with Jaccard score.
- Incremental: new emails are hashed and queried against the saved LSH index daily.

What it shows: the same copy sent by different committees (shared vendors and consultants), copy recycled across years, and which committee used a template first.

**Semantic similarity** (later, optional): embed `subject + clean_body` locally with an open-source model, store with `sqlite-vec`, and precompute "more like this" neighbours. Query-time semantic search is left out, since it would need a model on the host.

## Phase 4 — Tactics and committee profiles

**New `scripts/email_features.py`**: tested, rule-based flags per email, stored in `email_features`:

- fake-reply subjects (`Re:`, `Fwd:`), all-caps and emoji subjects, recipient name in subject
- match claims ("500% match"), deadline language, "final notice" and membership-status language
- survey, poll and petition bait; merchandise offers; guilt lines ("we've emailed you 5 times")
- dollar amounts asked for; word count; number of donation links; send hour
- sender display name differs from committee (emails "from" a celebrity or official)

**Pages built on those flags:**

- **Committee profile:** volume over time, send-hour heatmap, tactic mix, typical asks, forms used, sender names used, committees it shares copy with.
- **Tactics explorer:** each tactic's rate by party and year, with example emails.
- **Cadence view:** sends per day around FEC quarter-end deadlines and election days.
- **Networks:** who raises money with whom (from joint-fundraising form splits) and who shares copy (from clusters).
- **For researchers:** canned SQL queries, CSV/JSON API, and documented table schemas.

## Order and independence

Phase 1 comes first; everything else attaches to its database. Phase 2 can start alongside it, because form capture only needs new emails and loses data every day it waits. Phases 3 and 4 are independent of each other.

## Critical files

- New: `scripts/build_db.py`, `scripts/archive_forms.py`, `scripts/build_similarity.py`, `scripts/email_features.py`, `datasette/` (metadata, templates, and the Space's `Dockerfile`, `fetch.py`, `start.sh` kept here as the source of truth), `.github/workflows/publish-db.yml`, matching `tests/test_*.py`.
- Changed: `scripts/build_site.py` (links and search box), `scripts/donation_pilot.py` (extract shared link/parse helpers), `.github/workflows/collect.yml` (form capture), `pyproject.toml` (new uv groups), `README.md`.
- Outside this repo (need your go-ahead when we reach them): creating the Space and the two dataset repos on Hugging Face, and adding the `HF_TOKEN` secret.
- First step on approval: save this design as `plans/2026-12-06-search-similarity-forms-design.md`, matching the repo's existing `plans/` convention.

## Verification

- `uv run pytest` — new unit tests for URL canonicalisation, redirect-chain recording (mocked), form parsers (saved fixture HTML), feature flags and shingling.
- Build a one-month database (`build_db.py --since 2026-11-01`), run Datasette locally, and check in the browser: a body-text search returns expected emails, facets filter, an email page renders, similar-email links resolve.
- Run `archive_forms.py` on one day of emails in dry-run mode (resolve but do not capture), inspect the canonical URLs for leftover recipient tokens, then capture a handful and review screenshots and parsed fields.
- Re-run the daily increment twice and confirm row counts do not change (idempotent upsert).

## Open items

- Names for the Space and dataset repos, and whether the free Space tier copes with the database size (startup download time and memory); if not, split or trim as described in Phase 1.
- Whether to submit forms to the Wayback Machine.
- Whether email pages should mask the recipient's first name in bodies.
