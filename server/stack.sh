#!/usr/bin/env bash
# Short commands for the server stack (run from anywhere inside the repository):
#
#   bash server/stack.sh up              build images (first time ~1.5 GB of downloads) and start all three containers
#   bash server/stack.sh ps              container status
#   bash server/stack.sh logs [service]  follow logs (airflow / mlflow / warehouse), Ctrl+C to stop
#   bash server/stack.sh check           test the source and warehouse connections from inside the stack
#   bash server/stack.sh cli ARGS        python -m pipeline.run ARGS     e.g. cli --reset --yes --replay
#   bash server/stack.sh status [ARGS]   python -m pipeline.status ARGS  e.g. status --checksums
#   bash server/stack.sh test            pytest (uses sales_dw_test only)
#   bash server/stack.sh airflow ARGS    the airflow CLI                e.g. airflow dags list
#   bash server/stack.sh psql            SQL shell on sales_dw
#   bash server/stack.sh down            stop (data is kept in Docker volumes; add -v to delete it)
#
# If your user is not in the docker group:  DOCKER="sudo docker" bash server/stack.sh up
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "missing .env in $(pwd): see 'Run on the server' in README.md" >&2
  exit 1
fi

export COMPOSE_BAKE=false   # use the classic builder (buildx is not installed everywhere)
DC=(${DOCKER:-docker} compose --env-file .env -f server/docker-compose.yml)
cmd="${1:-}"
shift || true

case "$cmd" in
  up)      "${DC[@]}" up -d --build "$@" ;;
  down)    "${DC[@]}" down "$@" ;;
  ps)      "${DC[@]}" ps "$@" ;;
  logs)    "${DC[@]}" logs --tail 100 -f "$@" ;;
  check)   "${DC[@]}" exec airflow python -u -m pipeline.check ;;
  cli)     "${DC[@]}" exec airflow python -u -m pipeline.run "$@" ;;
  status)  "${DC[@]}" exec airflow python -u -m pipeline.status "$@" ;;
  test)    "${DC[@]}" exec -w /opt/pipeline airflow python -m pytest -q -p no:cacheprovider "$@" ;;
  airflow) "${DC[@]}" exec airflow airflow "$@" ;;
  psql)    "${DC[@]}" exec warehouse sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' ;;
  *)       sed -n '2,16p' "$0"; exit 1 ;;
esac
