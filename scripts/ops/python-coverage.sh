#!/usr/bin/env bash
# Runs every Python test suite under one coverage measurement, writes coverage.json and checks each
# folder against its floor (kb/coverage-floors.json, kb/tools/coverage_floors.py).
#   scripts/ops/python-coverage.sh            check
#   scripts/ops/python-coverage.sh --rewrite  raise the floors to what was measured
set -euo pipefail
cd "$(dirname "$0")/../.."
export COVERAGE_RCFILE=kb/coverage.ini
# ocfl-py checks the archive layout; pyarrow is needed only by the Parquet export.
run=(uv run --quiet --with ocfl-py==2.1.0 --with pyarrow==22.0.0 coverage run)
rm -f .coverage .coverage.* coverage.json
# The store database the kb tests read, built and checked as in data.yml.
"${run[@]}" kb/migrate.py --check
"${run[@]}" kb/curate.py
"${run[@]}" kb/board.py
# The discrepancy report and the content audits, as in data.yml; the query tests read the report.
"${run[@]}" kb/discrepancies.py --release unreleased --out kb/build/discrepancies.json
"${run[@]}" kb/audit.py
# The site's prepared database, built from the real store. The release folder holds only a manifest.
mkdir -p kb/build/coverage-release
echo '{"release_id":"unreleased","schema_version":"1.0","released_at":"2026-01-01T00:00:00Z","coverage":{},"catalogue_sha256":""}' \
  > kb/build/coverage-release/manifest.json
"${run[@]}" kb/serving.py --db kb/build/kb.sqlite --release-dir kb/build/coverage-release \
  --discrepancies kb/build/discrepancies.json --out kb/build/coverage-serving.sqlite
rm -f kb/build/coverage-serving.sqlite
"${run[@]}" -m pytest -q -p no:cacheprovider kb/pipeline/tests
"${run[@]}" -m pytest -q -p no:cacheprovider kb/gold/tests kb/experiments/tests kb/works/tests \
  kb/extractor/tests kb/linking/tests kb/compare/tests kb/intake/tests kb/format/tests \
  kb/outside/tests
"${run[@]}" -m pytest -q -p no:cacheprovider kb/archive/tests
"${run[@]}" -m unittest discover -s kb/tests
"${run[@]}" -m unittest discover -s scripts/tests
"${run[@]}" -m unittest discover -s scripts/omics/tests -p "test_*.py"
"${run[@]}" -m unittest discover -s scripts/runs/tests -p "test_*.py"
uv run --quiet coverage combine -q
uv run --quiet coverage json -q
python3 kb/tools/coverage_floors.py coverage.json "$@"
