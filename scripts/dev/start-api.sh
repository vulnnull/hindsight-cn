#!/bin/bash
set -e

cd "$(dirname "$0")/../.."
source scripts/dev/checkout-env.sh

# Without --port, the first free port from HINDSIGHT_API_PORT (default 8888) up.
# Passed as --port because the API re-reads .env, which would put the taken port back.
case " $* " in
  *" --port "* | *" --port="*) ;;
  *)
    PORT=$(free_port_from "${HINDSIGHT_API_PORT:-8888}")
    trap 'rm -rf "$DEV_PORTS_DIR/$PORT"' EXIT
    echo "API: http://localhost:$PORT"
    set -- --port "$PORT" "$@"
    ;;
esac

uv run hindsight-api "$@"
