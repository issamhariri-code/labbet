#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image='python:3.13.18-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534'

docker pull "$image"
docker run --rm --network none --read-only \
  --workdir /work \
  --mount "type=bind,src=$root/review/entry_placebo.py,dst=/work/review/entry_placebo.py,readonly" \
  --mount "type=bind,src=$root/strategies/session_drift.py,dst=/work/strategies/session_drift.py,readonly" \
  --mount "type=bind,src=$root/tests/test_entry_placebo.py,dst=/work/tests/test_entry_placebo.py,readonly" \
  --mount "type=bind,src=$root/tests/test_session_drift.py,dst=/work/tests/test_session_drift.py,readonly" \
  --env PYTHONPATH=.:tests \
  "$image" python -B -m unittest -v test_entry_placebo test_session_drift
