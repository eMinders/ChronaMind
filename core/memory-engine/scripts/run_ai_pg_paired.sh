#!/usr/bin/env bash
# Run from core/memory-engine with the baseline or candidate batch and a new output path.
set -eu
if [[ ${1:-} != --timed ]]; then
    exec timeout --kill-after=10s 60m bash "$0" --timed "$@"
fi
shift
[[ $# == 2 && ( $1 == baseline || $1 == candidate ) && ! -e $2 ]]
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
export PYTHONPATH="$(pwd)/src:$(pwd)" UV_OFFLINE=1
uv run --no-sync python -m evaluation.pilot.ai_pg_paired "$@"
