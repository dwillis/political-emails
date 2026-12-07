#!/bin/sh
# Bring the databases on the Fly volume up to date, then serve them.
set -e
DATA_DIR="${DATA_DIR:-/data}"
python /app/fetch.py
exec datasette serve "$DATA_DIR/emails.db" "$DATA_DIR/bodies.db" \
  -m /app/metadata.yml \
  --template-dir /app/templates \
  -h 0.0.0.0 -p "${PORT:-8080}" \
  --setting sql_time_limit_ms 8000 \
  --setting max_returned_rows 2000 \
  --setting facet_time_limit_ms 3000 \
  --setting suggest_facets off \
  --setting default_page_size 50
