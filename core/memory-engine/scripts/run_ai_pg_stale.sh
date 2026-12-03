#!/usr/bin/env bash
# From the engine workspace. Use only a new loopback-only, disposable cluster.
set -eu
export PYTHONPATH="$(pwd)/src:$(pwd)" UV_OFFLINE=1
if [[ ${1:-} != --timed ]]; then
    SECONDS=0
    results=$(mktemp -d "${TMPDIR:-/tmp}/ai-pg-stale.XXXXXXXX")
    journal="$results/cells"
    echo "Study journal: $journal" >&2
    uv run --no-sync python -m evaluation.pilot.ai_pg_stale --init "$journal"
    remaining=$((1800 - SECONDS))
    status=124
    if (( remaining > 0 )); then
        status=0
        timeout --kill-after=10s "${remaining}s" bash "$0" --timed "$journal" || status=$?
    fi
    uv run --no-sync python -m evaluation.pilot.ai_pg_stale --report "$journal" || {
        if (( status == 0 )); then exit 1; fi
    }
    exit "$status"
fi
image=pgvector/pgvector:0.8.7-pg16-bookworm
export POSTGRES_PASSWORD
POSTGRES_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
container=$(docker run --pull=never --rm --detach -e POSTGRES_PASSWORD -e POSTGRES_USER=cme_test \
    -e POSTGRES_DB=cme_compatibility -p 127.0.0.1::5432 "$image")
trap 'docker rm -fv "$container" >/dev/null' EXIT
trap 'exit 143' TERM INT
until docker exec "$container" pg_isready -q -U cme_test -d cme_compatibility; do sleep 1; done
port=$(docker port "$container" 5432/tcp)
export CME_TEST_DATABASE_URL="postgresql://cme_test:${POSTGRES_PASSWORD}@127.0.0.1:${port##*:}/cme_compatibility"
unset POSTGRES_PASSWORD CME_TEST_PREMIGRATED_DATABASE PYTEST_XDIST_WORKER
uv run --no-sync python -m evaluation.pilot.ai_pg_stale --run "$2"
