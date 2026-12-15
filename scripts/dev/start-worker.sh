#!/bin/bash
set -e

cd "$(dirname "$0")/../.."
source scripts/dev/checkout-env.sh

# Same for the worker's health/metrics port (default 8889).
case " $* " in
  *" --http-port "* | *" --http-port="*) ;;
  *)
    PORT=$(free_port_from "${HINDSIGHT_API_WORKER_HTTP_PORT:-8889}")
    trap 'rm -rf "$DEV_PORTS_DIR/$PORT"' EXIT
    set -- --http-port "$PORT" "$@"
    ;;
esac

uv run hindsight-worker "$@"
