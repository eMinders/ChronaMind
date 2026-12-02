#!/usr/bin/env bash
# Run the design arithmetic and paired-runner controls in a source-only temporary tree.
set -euo pipefail
if (( $# )); then
  echo 'Usage: bash scripts/check_pre_w6.sh' >&2
  exit 2
fi
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if command -v uv >/dev/null 2>&1; then
  python=$(uv run --no-sync python -c 'import sys; print(sys.executable)')
else
  python=$(command -v python || command -v python3 || true)
  if [[ -z "$python" ]]; then
    echo 'check_pre_w6.sh requires Python 3.12 via uv, python, or python3' >&2
    exit 1
  fi
  python=$("$python" -c 'import sys; print(sys.executable)')
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
sources=(
  evaluation/__init__.py
  evaluation/harness/{__init__,artifacts,budget,config,dummy,guard,models,paths,replay_cache,runner}.py
  evaluation/harness/tests/{test_budget,test_config_contract,test_guard,test_guard_extended}.py
  evaluation/pilot/{w5_design_rehearsal,w5_paired}.py
  evaluation/pilot/tests/test_w5_paired.py
  evaluation/stats/{__init__,arithmetic,bootstrap,clopper_pearson,models,multiplicity,permutation}.py
)
for source in "${sources[@]}"; do
  install -D -m 644 "$source" "$work/$source"
done
cd "$work"
# Both Python processes see only the staged sources and the selected interpreter's dependencies.
# Ignore developer pytest options, Git configuration and project conftests in the outer checkout.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
unset PYTEST_ADDOPTS PYTEST_PLUGINS GIT_DIR GIT_WORK_TREE
"$python" -I -c 'import runpy, sys; sys.path.insert(0, "."); runpy.run_module("evaluation.pilot.w5_design_rehearsal", run_name="__main__")' > design.json
# W5_DESIGN_REHEARSAL.md records the reviewed output for the engine lockfile.
expected=b67ad10b85c023af138dfca716bd1ea6937c14e579907f2d09690858924a2e3e
printf '%s  design.json\n' "$expected" | sha256sum --check --status
sha256sum design.json
"$python" -I -m pytest -q --noconftest -c /dev/null -p no:cacheprovider \
  -o "pythonpath=$work" --basetemp="$work/tmp" \
  evaluation/harness/tests/{test_guard,test_guard_extended}.py evaluation/pilot/tests/test_w5_paired.py
echo 'Synthetic preflight passed. G5/G5b eligibility, freeze and execution authorization require independent review.'
