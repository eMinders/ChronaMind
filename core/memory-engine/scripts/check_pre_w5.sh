#!/usr/bin/env bash
# Local, synthetic verification only. Full CI and authorized G-TS regeneration are separate.
set -euo pipefail
cd "$(dirname "$0")/.."
python="$PWD/.venv/bin/python"
"$python" -I scripts/check_frozen_git_identity.py

# Preserve normal package imports, but give the benchmark loaders no repository inputs,
# generators, manifests, cached downloads or project conftest in their source tree.
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
sources=(
  scripts/check_frozen_git_identity.py tests/test_frozen_git_identity.py
  tests/__init__.py tests/test_benchmarks_public.py
  research/__init__.py research/benchmarks/__init__.py
  research/benchmarks/{locomo,longmemeval}/{__init__,fetch}.py
  src/custom_memory_engine/{__init__,protocols}.py
)
for source in "${sources[@]}"; do
  install -D "$source" "$fixture/$source"
done
cd "$fixture"
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "$python" -I -m pytest --noconftest -c /dev/null -p no:cacheprovider \
  -o "pythonpath=$fixture $fixture/src" -q \
  tests/test_frozen_git_identity.py \
  tests/test_benchmarks_public.py::test_locomo_counts_on_synthetic_conversations \
  tests/test_benchmarks_public.py::test_longmemeval_d23_s_replay_schedule_and_timestamp_anomaly_audit
