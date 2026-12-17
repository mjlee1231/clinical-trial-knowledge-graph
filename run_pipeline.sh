#!/usr/bin/env bash
# Rebuild everything from public sources, up to the graph tables.
# Load into Neo4j afterwards with: .venv/bin/python src/kg/load_neo4j.py
set -euo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python
$PY src/fetch_trials.py
$PY src/map_tickers.py
$PY src/fetch_announcements.py
$PY src/event_study.py              # registry events + SEC announcements
$PY src/kg/build_tables.py
$PY src/kg/analytics.py
