# Sourced by start-api.sh and start-worker.sh from the checkout root.
#
# A checkout's .env is optional: settings every checkout shares can come from the shell.
# Without HINDSIGHT_API_DATABASE_URL, each checkout (git worktree) gets a database of its own:
# its own embedded Postgres, data in .local-db/dev of the checkout. The API and the worker of
# one checkout share it; two checkouts never do. Removing the checkout removes the database.
if [ -f .env ]; then
  echo "Loading environment from .env"
  set -a
  source .env
  set +a
fi

if [ -z "${HINDSIGHT_API_DATABASE_URL:-}" ]; then
  _checkout=$(pwd -P)
  _slug=$(printf %s "${_checkout##*/}" | tr -c 'A-Za-z0-9-' '-' | cut -c1-30)
  _hash=$(printf %s "$_checkout" | shasum -a 256 | cut -c1-6)
  export HINDSIGHT_API_DATABASE_URL="pg0://hindsight-dev-$_slug-$_hash?data_dir=$_checkout/.local-db/dev"
  unset _checkout _slug _hash
fi
echo "Database: $HINDSIGHT_API_DATABASE_URL"

# First free port from $1 up, so several checkouts can run at once. The port is also
# claimed (a folder holding this script's pid) until the script exits: the API opens it only
# after loading its models, and a checkout starting meanwhile would otherwise pick it too.
# A claim whose script is gone is stale and taken over.
DEV_PORTS_DIR="$HOME/.hindsight/dev-ports"
free_port_from() {
  local port=$1
  mkdir -p "$DEV_PORTS_DIR"
  while :; do
    if ! lsof -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      if mkdir "$DEV_PORTS_DIR/$port" 2>/dev/null; then
        echo $$ > "$DEV_PORTS_DIR/$port/pid"
        echo "$port"
        return
      fi
      if ! kill -0 "$(cat "$DEV_PORTS_DIR/$port/pid" 2>/dev/null)" 2>/dev/null; then
        rm -rf "$DEV_PORTS_DIR/$port"
        continue
      fi
    fi
    port=$((port + 1))
  done
}
