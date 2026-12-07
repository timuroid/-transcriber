#!/bin/sh
# Use a separate Compose project, config, password and data volume for each profile.
set -eu
cd "$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
case "${1:-}" in
  commission) port=18784 ;;
  production) port=18785 ;;
  *) echo "Usage: deployment/stack.sh {commission|production} {init|COMPOSE_COMMAND}" >&2; exit 2 ;;
esac
mode=$1
shift
config=".env.$mode"
secret="private/$mode.password"

if [ "${1:-}" = init ]; then
  umask 077
  mkdir -p private
  if [ ! -e "$secret" ]; then
    openssl rand -hex 20 > "$secret"
    chmod 444 "$secret"
  fi
  if [ ! -e "$config" ]; then
    cat > "$config" <<CONFIG
MEETING_PROFILE=$mode
HOST_PORT=$port
ADMIN_SECURE_COOKIE=false
PASSWORD_HOST_FILE=./$secret
EXCHANGE_URL=
MODELS_HOST_DIR=../models
ASR_BACKEND=gigaam
MAX_CONCURRENT_MEETINGS=2
MAIL_INITIAL_LOOKBACK_DAYS=14
CONFIG
  fi
  printf 'Config: deployment/%s\nPassword: deployment/%s\nLoopback port: %s\n' "$config" "$secret" "$port"
  exit 0
fi

if [ ! -s "$config" ]; then
  echo "Run deployment/stack.sh $mode init first" >&2
  exit 2
fi
compose() {
  # An env-file may change ports or mounts, but can never change this project's profile.
  MEETING_PROFILE=$mode docker compose --project-name "meeting-$mode" --env-file "$config" \
    -f compose.yaml -f "compose.$mode.yaml" "$@"
}

if [ "$mode" = production ] && [ "${1:-}" = up ]; then
  compose_env=$(compose config --environment)
  models_dir=$(printf '%s\n' "$compose_env" | sed -n 's/^MODELS_HOST_DIR=//p')
  backend=$(printf '%s\n' "$compose_env" | sed -n 's/^ASR_BACKEND=//p')
  case "${backend:-gigaam}" in
    gigaam) ./fetch-model.sh gigaam "${models_dir:-../models}" ;;
    whisper) ./fetch-model.sh whisper "${models_dir:-../models}" ;;
    *) printf '%s\n' 'ASR_BACKEND must be gigaam or whisper.' >&2; exit 2 ;;
  esac
fi
compose "$@"
