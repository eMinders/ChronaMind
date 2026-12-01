#!/usr/bin/env bash
# Exercise Docker's context matcher on an invented tree, including an unknown edition directory.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
context="$work/context"
mkdir -p "$context"
cp .dockerignore "$context/.dockerignore"
allowed=(pyproject.toml uv.lock src/engine/module.py src/engine/schema/migration.sql src/custom_memory_engine/profiles/test.json scripts/worker.py)
excluded=(w5-prospective/P/labels.json w5-runs/claim.json future-edition/events.json src/engine/.env scripts/.env.local src/engine/cache.bin src/engine/log.json)
for path in "${allowed[@]}" "${excluded[@]}"; do
  install -D -m 644 /dev/null "$context/$path"
done
docker build --quiet --output "type=local,dest=$work/output" -f - "$context" <<'EOF'
FROM scratch
COPY . /
EOF
for path in "${allowed[@]}"; do
  test -f "$work/output/$path" || { echo "Missing worker build input $path" >&2; exit 1; }
done
for path in "${excluded[@]}"; do
  test ! -e "$work/output/$path" || { echo "Unexpected worker build input $path" >&2; exit 1; }
done
