#!/usr/bin/env bash
# Give this worktree its own Postgres database.
#
# Every worktree points at the same Postgres container on 127.0.0.1:5432, so
# sharing one database means whichever worktree migrates last re-stamps
# alembic_version and breaks the others ("Can't locate revision identified
# by ..."). One database per worktree keeps each branch's migration lineage
# independent.
#
# Idempotent — safe to run repeatedly. Invoked automatically by
# .githooks/post-checkout; run by hand any time with:
#     bash scripts/setup-worktree-db.sh
set -euo pipefail

PGUSER=nexus
PGPASSWORD=nexus
PGPORT=5432

repo_root=$(git rev-parse --show-toplevel)
worktree_name=$(basename "$repo_root")

# nexus -> nexus, nexus-member-profiles -> nexus_member_profiles
db_name=$(printf '%s' "$worktree_name" | tr '[:upper:]-' '[:lower:]_' | tr -cd 'a-z0-9_')
[[ $db_name == nexus* ]] || db_name="nexus_${db_name}"

env_file="$repo_root/backend/.env"
db_url="postgresql://${PGUSER}:${PGPASSWORD}@127.0.0.1:${PGPORT}/${db_name}"

# On a checkout, trust a matching DATABASE_URL: checking that the database still
# exists takes about a second. Run by hand, recreate it if it's gone.
if [[ ${1:-} == --on-checkout && -f $env_file ]] && grep -qx "DATABASE_URL=${db_url}" "$env_file"; then
  exit 0
fi

# Every worktree's compose project is named after its backend/ folder, so this
# finds the shared container whichever worktree started it.
container=$(docker compose -f "$repo_root/backend/docker-compose.yaml" ps --format '{{.Name}}' db 2>/dev/null | head -n1)
if [[ -z $container ]]; then
  echo "worktree-db: no postgres container running; start it with" >&2
  echo "  docker compose -f backend/docker-compose.yaml up -d" >&2
  echo "worktree-db: then re-run: bash scripts/setup-worktree-db.sh" >&2
  exit 0   # don't fail the checkout
fi

# CREATE DATABASE can't run inside a transaction, so this can't be an
# idempotent DO block — check for existence first instead.
exists=$(docker exec "$container" psql -U "$PGUSER" -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname='${db_name}'")
if [[ $exists != 1 ]]; then
  docker exec "$container" psql -U "$PGUSER" -d postgres \
    -c "CREATE DATABASE \"${db_name}\" OWNER \"${PGUSER}\"" >/dev/null
  echo "worktree-db: created database ${db_name}"
fi

if [[ ! -f $env_file ]]; then
  cp "$repo_root/backend/.env.example" "$env_file"
  echo "worktree-db: seeded backend/.env from .env.example"
fi

# Replace only the DATABASE_URL line so the rest of .env survives.
if grep -q '^DATABASE_URL=' "$env_file"; then
  tmp=$(mktemp)
  sed "s|^DATABASE_URL=.*|DATABASE_URL=${db_url}|" "$env_file" >"$tmp"
  mv "$tmp" "$env_file"
else
  printf '\nDATABASE_URL=%s\n' "$db_url" >>"$env_file"
fi

echo "worktree-db: ${worktree_name} -> ${db_name}"
echo "worktree-db: schema is applied on app startup (init_db runs alembic upgrade head)"
