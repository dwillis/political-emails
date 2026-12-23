# Political Email Archive

An archive of political fundraising emails, with daily updates via IMAP.

Data is stored as daily JSONL files organized by date: `data/YYYY/MM/YYYY-MM-DD.jsonl`

## Setup

### Prerequisites

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) for dependency management
- Gmail account with [App Password](https://support.google.com/accounts/answer/185833) enabled

### Install

```bash
uv sync
```

### Environment Variables

```bash
export GMAIL_USER="your-email@gmail.com"
export GMAIL_APP_PASSWORD="your-app-password"
```

## Scripts

### Initial Migration

Convert an existing MBOX file into daily JSONL files:

```bash
cd scripts
uv run python migrate_mbox.py --mbox-path /path/to/your.mbox
```

### Daily Collection

Fetch new emails via IMAP since the last watermark:

```bash
cd scripts
uv run python collect_emails.py
```

Options:
- `--since YYYY-MM-DD` — override the start date
- `--dry-run` — count messages without processing
- `--folder "INBOX"` — specify IMAP folder (default: `"[Gmail]/All Mail"`)

### Build Site

Generate the static index page and download archives:

```bash
cd scripts
uv run python build_site.py
```

The dashboard includes a per-day line chart of emails mentioning tracked
keywords, split by party. Keywords and their match patterns live in
[`config/tracked_keywords.json`](config/tracked_keywords.json) — add an entry to
track another term.

The build also writes `committees.html` and `committees.json`: monthly email
counts for every committee that has an identified `committee` (with or without
a disclaimer), grouped by FEC ID where known and by normalized name otherwise.
The page has a searchable, sortable table with period and party filters, plus a
concentration curve and a new-committees chart. The dashboard shows static
all-time versions of both charts.

Each committee's **Subject lines** link opens `subjects.html` with its full
archive history. The page loads `subjects/<id>.json` on demand. Use **Exact**
to compare original strings, **Normalized** (the default) to group case,
spacing, punctuation and emoji variants, or **Near match** to include one
word added, removed or replaced. Both phrases must have 4–80 words for a
word edit. Within each committee the most frequent normalized wording gets
first choice of direct matches. Variants cannot pull in further variants.

Sort by first or last appearance, emails, distinct days, active months,
longest gap between uses in days, or number of original variants. Expand
a subject for monthly counts by wording and links to the underlying emails.
Dates use the archive's daily files. Blank subjects are excluded. A first
appearance means the earliest record in this collection. The matching code
lives in [scripts/subject_lines.py](scripts/subject_lines.py).

The build also writes `domains.html`: the reverse lookup — for a given sender
domain, the identified committees that have sent from it. It reuses
`committees.json` and `committee_domains.json` client-side (no new data file).
The default view lists the top 50 domains by volume; search covers every
committee-linked domain, and each selection deep-links as
`domains.html?d=<domain>`. Counts cover committee-identified emails only.

The build also writes `mention-trend.html` and `mention_trend.json`: for each
person in [`config/tracked_people.json`](config/tracked_people.json), the share
of disclaimer emails from Republican and Democratic committees that mention
them, comparing the last 6, 7 or 8 complete weeks with the 14 weeks before.
The page separates committees changing their own messages from new committees
joining the mix, breaks the change down by committee type, and lists every
committee with at least 10 emails in both periods. Mentions are matched before
the disclaimer and footer, so a committee's own name is not a mention. The
analysis lives in [`scripts/mention_trend.py`](scripts/mention_trend.py).

### Search Site (Datasette on Fly.io)

Full-text and faceted search over every email runs as a
[Datasette](https://datasette.io/) app on Fly.io
(https://political-emails-search.fly.dev); the dashboard's search box and "Full
email" links point there. Its code, metadata and templates are in
[`datasette/`](datasette/).

[`scripts/build_db.py`](scripts/build_db.py) builds two SQLite files from `data/`:

- `emails.db` — `emails` (metadata only, kept small so it stays in memory on
  the server), `email_text` (subject, sender, clean body and committee, same
  rowid as `emails`), an FTS5 index over `email_text`, `email_urls` (one row
  per link: year, host, link text, donation flag; the full URL only for
  donation links) and `committees` from the registry.
- `bodies.db` — the markdown `body` of each email, read only by single-email
  pages.

Rows are upserted by `unique_id` and tagged with their day file, so rebuilding
a day also removes emails that are no longer in it.

```bash
# Full build (about 2.5 minutes per year of data)
uv run python scripts/build_db.py
# Only some days
uv run python scripts/build_db.py --since 2026-11-01
uv run python scripts/build_db.py --files-from changed.txt
# Try it locally
uvx --with datasette-render-markdown --from 'datasette<1.0' datasette emails.db bodies.db \
  -m datasette/metadata.yml --template-dir datasette/templates
```

**How updates flow:** the databases live on a 30 GB Fly volume. The machine
stops when idle and wakes on the next request. After each daily collection,
`publish-db.yml` lists the day files changed since the commit recorded in the
volume's `publish_state.json`, and runs
[`scripts/update_search_db.py`](scripts/update_search_db.py) on the machine
over `fly ssh`. It downloads just those files from GitHub and upserts them in
place while Datasette keeps serving. The `dpwillis/political-emails-db`
Hugging Face dataset is used only once, to seed an empty volume
(`datasette/fetch.py`). `deploy-search.yml` redeploys the app (through
`datasette/deploy.sh`, which copies the update scripts into the image) when
`datasette/` or those scripts change.

**First-time setup:**

1. Create the `dpwillis/political-emails-db` dataset on Hugging Face.
2. Create the Fly app and its volume, from `datasette/`:
   `fly apps create political-emails-search`, then
   `fly volumes create emails_data --size 30 --region iad -a political-emails-search`.
3. Add the `FLY_API_TOKEN` repository secret
   (`fly tokens create deploy -a political-emails-search`).
4. Build locally and seed the dataset:

```bash
uv run python scripts/build_db.py
echo "{\"commit\": \"$(git rev-parse HEAD)\"}" > publish_state.json
uvx --from huggingface_hub hf upload dpwillis/political-emails-db emails.db --repo-type dataset
uvx --from huggingface_hub hf upload dpwillis/political-emails-db bodies.db --repo-type dataset
uvx --from huggingface_hub hf upload dpwillis/political-emails-db publish_state.json --repo-type dataset
```

5. Deploy: `datasette/deploy.sh`. The first start downloads about 12 GB from
   the dataset, so the site takes several minutes to come up. After that the
   dataset is not needed and can be deleted.

### Committee Enrichment

The `committee` field records which political committee sent each email. It is
populated in two ways, both run **locally** (never in GitHub Actions):

**One-time backfill** from a pre-computed export. `ijson` streams the multi-GB
JSON array and its committee assignments are joined onto the archive by
`(email, subject, date)`:

```bash
cd scripts
uv run --with ijson python backfill_committees.py --dry-run   # preview stats
uv run --with ijson python backfill_committees.py             # write changes
```

**Monthly top-up** for newly collected emails. Scans records whose `committee`
is still `null` and runs each through
[`scripts/identify_committee.py`](scripts/identify_committee.py), a DSPy module
that first parses the "Paid for by ..." disclaimer deterministically and falls
back to an LLM (via a local [Ollama](https://ollama.com)) only when that fails:

```bash
uv run --group enrich python scripts/enrich_committees.py --month 2026-02
```

Options:
- `--month YYYY-MM` — month to process (default: previous calendar month)
- `--since / --until YYYY-MM-DD` — explicit date range instead of `--month`
- `--model` — model id for the LLM fallback (default: `qwen3.5:9b`)
- `--api-base` — LLM API base URL (default: `http://localhost:11434`, a local
  [Ollama](https://ollama.com); pass `https://api.siliconflow.com/v1` to use
  [SiliconFlow](https://siliconflow.com) instead)
- `--api-key` — API key (default: `$SILICONFLOW_API_KEY`; only needed for remote providers)
- `--workers N` — concurrent LLM workers per day (default: `4`; with Ollama, also
  set `OLLAMA_NUM_PARALLEL` to at least this)
- `--limit N` — cap records processed, useful for a smoke test
- `--allow-thinking` — keep model reasoning on (for non-thinking instruct models)
- `--dry-run` — identify committees but don't write files

Requires the `enrich` dependency group (`uv sync --group enrich`) and a local
Ollama serving the model (`ollama pull qwen3.5:9b`). To use SiliconFlow instead,
pass `--api-base https://api.siliconflow.com/v1` with `SILICONFLOW_API_KEY` set.
Each day file is rewritten as it finishes, so an interrupted run resumes cleanly.
Unknown results are stored as `null` (indistinguishable from "not yet
processed"), so re-running a month retries any records still unresolved.

**Model choice matters a lot.** Only ~25% of records reach the LLM fallback, but
those calls dominate runtime. Thinking is disabled by default (SiliconFlow's
`enable_thinking: false`, or Ollama's `think: false` when pointed at a local
model), which cuts a call from minutes to well under a second — a reasoning model
left in "thinking" mode is ~200x slower and tends to emit rambling non-answers.
Pass `--allow-thinking` only for a plain instruct model that rejects those flags.

To scrub garbage committee values (rambling model essays, adapter-marker
leakage) that predate the stricter `normalize_committee`, run the cleanup — it
re-normalizes every record and nulls rejects so they can be re-enriched:

```bash
uv run python scripts/clean_committees.py --dry-run   # preview
uv run python scripts/clean_committees.py             # apply
```

### Committee provenance & validation

Every record carries `committee_source` recording how its committee was derived:

| value | meaning |
|-------|---------|
| `human` | set by a person during review (most authoritative) |
| `disclaimer` | parsed from the email's "Paid for by ..." text (authoritative) |
| `llm:<model>` | produced by the LLM fallback during enrichment |
| `backfill` | pre-existing label whose disclaimer doesn't confirm it |
| `null` | committee is null (not determined) |

The deterministic extractor lives in
[`scripts/committee_extract.py`](scripts/committee_extract.py) (pure, no deps).
Because a disclaimer names the committee by law, when one is present the
committee comes from the disclaimer text *only* — never the sender's name.

**Measuring accuracy** against the 1,000-row hand-labeled gold set
([LLM-Extraction-Challenge](https://github.com/dwillis/LLM-Extraction-Challenge)):

```bash
uv run python scripts/eval_committees.py                          # stored + regex + entity
uv run --group enrich python scripts/eval_committees.py --model qwen3:4b
```

The `entity` section scores *identity* resolution: whether the stored
`committee_fec_id`/`committee_canonical` on each gold-joined record resolves to
the same entity the gold committee resolves to — grouping accuracy, not string
equality.

**One-time data sweep** — adds `committee_source`, recovers committees from
missed disclaimers, nulls garbage (idempotent; run the dry-run first):

```bash
uv run python scripts/apply_committee_fixes.py --dry-run
uv run python scripts/apply_committee_fixes.py
```

**FEC cross-reference** — matches committee names to the FEC committee master
(a confidence signal; the auto tiers — exact and the unique strip/subset
ladder — are trusted, ambiguous ones are review hints):

```bash
uv run python scripts/fec_match.py            # writes state/fec/fec_matches.csv
```

**Persisting the FEC ID** — [`scripts/backfill_fec_ids.py`](scripts/backfill_fec_ids.py)
stores each record's resolved committee as `committee_fec_id` plus the entity's
frozen display name as `committee_canonical` (both `null` when there's no
committee or no confident match). Resolution is **registry-first**: a name whose
normalized form is an alias in `config/committee_registry.json` always wins, so
human decisions survive recomputation; otherwise the guarded tier ladder in
[`scripts/fec_match.py`](scripts/fec_match.py) runs (exact → strip-unique →
subset-unique → acronym-unique → cand-link), cycle- and office-guarded, with
multiple candidates at any tier stopping the ladder as `ambiguous`. Review-only
tiers (acronym-unique, cand-link) and ambiguous/none results never auto-set —
unresolved names land in a frequency-ordered review CSV instead. This gives
every federal committee a canonical identity, so downstream aggregation groups
name variants that resolve to the same real committee. Idempotent; the daily
collection workflow runs it automatically.

```bash
uv run python scripts/backfill_fec_ids.py --dry-run   # report only
uv run python scripts/backfill_fec_ids.py             # write the fields
```

**Committee registry** — [`config/committee_registry.json`](config/committee_registry.json)
is the source of truth for canonical entities, federal or not. Each entity has
an `id` (FEC ID, or `nfd:<slug>` for non-federal), a `type` (federal-candidate,
federal-pac, party-committee, joint-fundraising, state-party, state-candidate,
newsletter, c4, other, noise), a frozen display `name`, `party`, and verbatim
`aliases`. Two normalized aliases resolving to different entities are a hard
error (the "SAVE AMERICA" registered-twice case stays ambiguous rather than
silently picking one). [`scripts/build_committee_registry.py`](scripts/build_committee_registry.py)
seeds `status: auto` federal entities from one archive scan and clusters the
unresolved names into `state/validation/registry_proposals.csv`; auto rebuilds
never overwrite `status: human` entries.

**Entity review loop** — triage the proposals in a browser, commit the decisions:

```bash
uv run python scripts/build_committee_registry.py          # refresh registry + proposals
uv run python scripts/build_entity_review.py --queue-cap 500
# open state/validation/entity_review.html, triage, "Export decisions CSV"
uv run python scripts/apply_registry_decisions.py --decisions entity_decisions.csv
git add config/committee_registry.json && git commit
```

Decisions: **A** adopt an FEC candidate · **N** new non-federal entity (+type) ·
**M** merge into an existing registry entity · **X** noise · **S** skip.
Every applied decision is upgraded to `status: human`; then rerun
`backfill_fec_ids.py` to propagate it to the archive.

**Validation report** — tiers every labeled record and builds a review queue,
with the archive's canonical-coverage headline (share of records carrying a
resolved identity):

```bash
uv run python scripts/validate_committees.py  # state/validation/{report.md,review_queue.csv}
```

Tiers: **CONFIRMED** (disclaimer-sourced or exact FEC match) · **CONSISTENT**
(matches the dominant committee on a candidate-owned domain) · **SUSPECT**
(review queue — the sharpest signal is *contradicts-disclaimer*: the stored
label disagrees with what the "Paid for by" text says) · **UNVERIFIED** (labeled
but unconfirmable — an honest "don't know", not an error claim).

**Reviewing SUSPECT records** — generate a self-contained HTML page (no server;
open it in a browser) that shows each record's full body with the disclaimer
highlighted and stored-vs-disclaimer side by side. Review with the keyboard
(keep / use disclaimer / correct / skip); decisions persist in the browser and
export to a CSV, which `apply_corrections.py` writes back as `committee_source=human`:

```bash
uv run python scripts/build_review_site.py --reason contradicts-disclaimer
# open state/validation/review.html, review, click "Export decisions CSV"
uv run python scripts/apply_corrections.py committee_decisions.csv --dry-run
uv run python scripts/apply_corrections.py committee_decisions.csv
```

### Party derivation

`party` (D/R/I/G or null) is derived with committee-grounded signals taking
precedence over the sender domain, since the committee is disclaimer-grounded.
`party_source` records which signal won:

| value | meaning |
|-------|---------|
| `human` | set by a person during review (most authoritative) |
| `override` | curated [`config/committee_party_overrides.csv`](config/committee_party_overrides.csv) (`NONE` blocks derivation and clears any existing non-human label) |
| `fec` | FEC committee master, preferring the linked candidate's registered party across cycles |
| `fec-candidate` | matched a person named in the committee/sender to the FEC candidate master (full name, or nickname via first-initial) |
| `committee-name` | committee-name keyword (only for disclaimer/human/FEC-matched committees) |
| `committee-majority` | dominant party of the committee's other emails (≥20 records, ≥95%) |
| `domain-map` | [`config/domain_party_mapping.csv`](config/domain_party_mapping.csv) |
| `platform` | ActBlue/NGP VAN (D) vs WinRed (R) link counts |
| `null` | party is null |

Precedence: `human > override > fec > committee-name > committee-majority >
fec-candidate > domain-map > platform`. `fec-candidate` and `domain-map` fill
only null records (they never overwrite a stronger committee-derived label).
Media/newsletter senders (Trump Train News, BizPac Review, …) stay null —
`party` means the sender committee's affiliation, not a partisan lean. New
emails get a provisional domain/platform party at collection; committee- and
candidate-derived party is applied at enrichment and by the sweep.

**Hand-curating the remainder.** After the sweep, the leftover party-null
records are mostly media orgs (legitimately null) plus state-level candidates
and blank-party JFCs the FEC files can't resolve. Generate a review CSV:

```bash
uv run python scripts/suggest_party_overrides.py   # -> state/validation/party_suggestions.csv
```

Paste accepted committee rows into
[`config/committee_party_overrides.csv`](config/committee_party_overrides.csv)
(`party,NONE` blocks a committee) and domain rows into
[`config/domain_party_mapping.csv`](config/domain_party_mapping.csv) — the domain
map is applied **retroactively** by the sweep — then rerun `apply_party_fixes.py`.

**Interactive party review** — instead of (or alongside) the suggestions CSV,
review party-null committees one card at a time and assign a party by keyboard:

    uv run python scripts/build_review_site.py --mode party   # -> state/validation/review.html

One card per committee (highest party-null volume first; raise the floor with
`--min-records N`). Keys: `D`/`R`/`I`/`G` assign a party, `N` blocks derivation
(`NONE`), `S` skips. "Export overrides CSV" downloads rows in the
[`config/committee_party_overrides.csv`](config/committee_party_overrides.csv)
schema — paste the accepted rows in and rerun `apply_party_fixes.py`.

**One-time sweep** — derives party from committees, fills nulls, corrects
contradictions (rented-domain contamination), adds `party_source`; idempotent:

```bash
uv run python scripts/apply_party_fixes.py --dry-run
uv run python scripts/apply_party_fixes.py
```

Needs the FEC cache (`scripts/fec_match.py --download`, which now also fetches
the candidate master `cn*.zip`). Score against the gold set's party column via
`scripts/eval_committees.py`. Note: I and G still render as "unknown" in
`build_site.py` party buckets — a known follow-up.

### Screenshot Emails

Render faithful PNG screenshots of archived emails matching a keyword. Because
the archive stores only cleaned text, this re-fetches the raw message from Gmail
by `Message-ID`, so `GMAIL_USER` / `GMAIL_APP_PASSWORD` must be set.

One-time setup (Playwright is an optional dependency group):

```bash
uv sync --group screenshots
uv run playwright install chromium
```

Run it:

```bash
cd scripts
uv run python screenshot_emails.py --keyword datacenter
```

Options:
- `--keyword NAME` — a keyword from `config/tracked_keywords.json`
- `--pattern REGEX` — an arbitrary case-insensitive regex instead of a keyword
- `--year YYYY` — limit to a calendar year (defaults to the current year)
- `--all-years` — do not restrict by year
- `--past-day` — only emails from the past day (yesterday and today)
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD` — inclusive date range (overrides `--year`)
- `--party D|R` — filter by party
- `--disclaimer` — only emails with a campaign disclaimer
- `--limit N` — cap the number of emails (default 25; `0` means all)

By default only the current year's emails are considered.

PNGs are written to `screenshots/<keyword>/<date>_<unique_id>.png` (git-ignored).

Note: rendering loads remote images, so senders may register email "opens".

### Topic Pages

The site publishes a page per tracked keyword at `topic/<keyword>/` (e.g.
`https://thescoop.org/political-emails/topic/datacenter/`) showing up to 3
recent emails — with a campaign disclaimer — from the most recent day that has
any, as a scrolling view of screenshots with each email's date, sender, and
party. These are built once a day by the deploy workflow after the main site.

To build them locally (needs the `screenshots` setup and Gmail credentials):

```bash
cd scripts
uv run python build_topic_pages.py
```

Pages and their PNGs are written under `docs/topic/<keyword>/` (git-ignored).
The build is resilient — a Gmail or render failure logs a warning and is
skipped rather than failing the deploy.

## Data Format

Each line in a JSONL file is a JSON record with these fields:

| Field | Type | Description |
|-------|------|-------------|
| `message_id` | string | Email Message-ID header |
| `name` | string | Sender display name |
| `email` | string | Sender email address |
| `subject` | string | Email subject line |
| `domain` | string | Sender domain |
| `party` | string/null | Political party (D, R, or null) |
| `disclaimer` | boolean | Has "Paid for by" disclaimer |
| `disclaimer_text` | string | Full disclaimer text |
| `date` | string | ISO 8601 datetime |
| `year` | integer | Year |
| `month` | integer | Month (1-12) |
| `day` | integer | Day of month |
| `hour` | integer | Hour (0-23) |
| `minute` | integer | Minute (0-59) |
| `body` | string | Lightly cleaned email body |
| `clean_body` | string | Aggressively cleaned body (no HTML, no boilerplate) |
| `urls` | array | URLs found in the email body |
| `committee` | string/null | Political committee that sent the email (LLM-extracted; `null` when unknown or not yet determined) |
| `committee_source` | string/null | How `committee` was derived: `disclaimer`, `llm:<model>`, `backfill`, or `null` |
| `committee_fec_id` | string/null | Canonical FEC committee ID, resolved registry-first then via the guarded tier ladder (see Committee registry below); `null` when no committee, no match, or a review-only match |
| `committee_canonical` | string/null | The resolved entity's frozen display name from `config/committee_registry.json` (e.g. `DNC` for every Democratic National Committee variant); `null` when unresolved or the entity is typed `noise` |
| `party_source` | string/null | How `party` was derived (see Party derivation below) |

## Automation

GitHub Actions runs daily:
1. **Collect** (10am UTC): Fetches new emails via IMAP, commits to `data/`
2. **Publish search database** (after Collect succeeds): applies the day files
   changed since the last published commit to the databases on the Fly machine
3. **Deploy** (11:30am UTC): Builds the static site and deploys to GitHub Pages

## License

MIT

### Donation-link pilot

See [DONATION_PILOT.md](DONATION_PILOT.md) for a local, resumable pilot that
selects disclaimer-bearing emails with identified committees, captures linked
fundraising pages, and extracts recipient and explicit equal-split evidence into
separate JSON files. Run `uv run python scripts/donation_pilot.py select` to start.

### Entity extraction sidecars

[ENTITY_EXTRACTION.md](ENTITY_EXTRACTION.md) documents local, evidence-backed
entity extraction into monthly JSON sidecars. It defaults to Ollama
`qwen3.8:latest` with thinking disabled and leaves source emails unchanged:

```bash
uv run python scripts/extract_entities.py --limit 100
```
