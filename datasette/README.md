# Search site

Datasette app on [Fly.io](https://fly.io) serving full-text and faceted search
over the political-emails archive at https://political-emails-search.fly.dev.

- `fly.toml`: one shared-CPU machine (1 GB) that stops when idle and wakes on
  request, with a 30 GB volume mounted at `/data` holding the databases.
- `fetch.py`: run at every start; seeds `/data` from the
  `dpwillis/political-emails-db` Hugging Face dataset only when the databases
  are missing.
- `start.sh`: runs `fetch.py`, then Datasette.
- `metadata.yml`, `templates/`: facets, saved queries and the email page.
- `deploy.sh`: copies `scripts/update_search_db.py` and its imports into the
  image, then runs `flyctl deploy`. Always deploy with it.

The `publish-db` workflow updates the databases in place daily by running
`/app/scripts/update_search_db.py` over `fly ssh`; the `deploy-search`
workflow redeploys when this directory or those scripts change. See the main
README for first-time setup.
