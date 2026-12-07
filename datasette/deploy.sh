#!/bin/bash
# Deploy the search site to Fly. Copies the scripts the on-machine update needs
# (scripts/update_search_db.py and its imports) into the build context first.
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build_scripts
mkdir build_scripts
for f in update_search_db build_db donation_pilot utils committee_utils committee_extract; do
  cp "../scripts/$f.py" build_scripts/
done
flyctl deploy --remote-only "$@"
