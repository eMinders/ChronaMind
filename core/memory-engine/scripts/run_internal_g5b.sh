#!/usr/bin/env bash
# From anywhere in the checkout. Supply a new results directory.
set -euo pipefail
engine=$(cd "$(dirname "$0")/.." && pwd)
root=$(realpath -m "${1:?supply a new results directory}")
if [[ ${2:-} != --timed ]]; then
    mkdir -m 700 "$root"
    frozen=$(mktemp -d)
    trap 'if [[ -s "$frozen/container" ]]; then docker rm -fv "$(<"$frozen/container")" >/dev/null || true; fi; rm -rf "$frozen"' EXIT
    status=0
    timeout --kill-after=10s 4h bash "$0" "$root" --timed "$frozen" || status=$?
    if (( status != 0 )); then
        echo "$status" > "$root/run_exit_status.txt"
        if [[ -f "$frozen/core/memory-engine/evaluation/pilot/internal_g5b.py" ]]; then
            cd "$frozen/core/memory-engine"
        else
            cd "$engine"
        fi
        PYTHONPATH="$PWD/src:$PWD" "$engine/.venv/bin/python" -m evaluation.pilot.internal_g5b partial "$root"
    fi
    exit "$status"
fi
rev=977686195934e3f94f7e093e6c1f1004890c0a7e
frozen=$3
image=pgvector/pgvector:0.8.7-pg16-bookworm
export POSTGRES_PASSWORD
POSTGRES_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
container=$(docker run --cidfile="$frozen/container" --pull=never --rm -d -e POSTGRES_PASSWORD -e POSTGRES_USER=cme_test -e POSTGRES_DB=cme_compatibility -p 127.0.0.1::5432 "$image")
until docker exec "$container" pg_isready -q -U cme_test -d cme_compatibility; do sleep 1; done
port=$(docker port "$container" 5432/tcp)
export CME_TEST_DATABASE_URL="postgresql://cme_test:${POSTGRES_PASSWORD}@127.0.0.1:${port##*:}/cme_compatibility"
unset POSTGRES_PASSWORD CME_TEST_PREMIGRATED_DATABASE PYTEST_XDIST_WORKER
source_tree=$(git -C "$engine" rev-parse --show-toplevel)
# Export only engine sources and the synthetic runner's import/fixture dependencies.
files=(src uv.lock tests/init_extensions.sql tests/__init__.py
    tests/integration/{__init__,schema,rollbacks,test_migration_m1,test_api_wiring_lifecycle_db,test_api_wiring_structure,test_hybrid_recall_db}.py
    evaluation/__init__.py evaluation/harness/{__init__,config,models,paths,replay_cache}.py
    evaluation/pilot/{custody,semantic_adapters}.py
    evaluation/pilot/w5_{design_rehearsal,execution_evidence,execution_observer,gate_analysis,input_bounds,p_provider,pattern_publisher,prospective_generator,public_personalization,publisher,release_package,sealed_scorer,user_publisher}.py
    evaluation/stats/{__init__,arithmetic,bootstrap,clopper_pearson,models,multiplicity,permutation}.py
    evaluation/user_model/{__init__,baselines,metrics}.py)
git -C "$source_tree" archive "$rev" "${files[@]/#/core/memory-engine/}" | tar -x -C "$frozen"
cd "$frozen/core/memory-engine"
cp "$engine/evaluation/pilot/internal_g5b.py" evaluation/pilot/
export PYTHONPATH="$PWD/src:$PWD" UV_OFFLINE=1
{
    date -u --iso-8601=seconds
    docker inspect --format '{{.Image}}' "$container"
    docker exec "$container" postgres --version
    "$engine/.venv/bin/python" --version
    sha256sum evaluation/pilot/internal_g5b.py uv.lock
} > "$root/runtime.txt"
for phase in generate publish commit score; do
    "$engine/.venv/bin/python" -m evaluation.pilot.internal_g5b "$phase" "$root"
done
