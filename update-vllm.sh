#!/bin/sh
# Run only in the fixed-action Docker CLI helper created by gpu-control.
set -eu
cd /stack
action=${1:-}
variant=${2:-}
case "$variant" in
  cuda)
    source='vllm/vllm-openai:latest'
    compose_image='vllm/vllm-openai:v0.32.0-ubuntu2404'
    ;;
  cpu-x86_64|cpu-arm64)
    source="vllm/vllm-openai-cpu:latest-${variant#cpu-}"
    compose_image=''
    ;;
  *) echo 'Unsupported vLLM platform' >&2; exit 2 ;;
esac
old=${OLD_IMAGE_ID:-none}
if [ "$old" != none ]; then
  printf '%s\n' "$old" | grep -Eq '^sha256:[a-f0-9]{64}$' || { echo 'Invalid rollback image ID' >&2; exit 2; }
fi

compose() {
  docker compose --env-file .env --profile coder --profile qwen4b --profile vision "$@"
}

services=''
active=''
if [ "$variant" = cuda ]; then
  existing=$(compose ps --all --services)
  running=$(compose ps --status running --services)
  for service in llm qwen4b vision; do
    if printf '%s\n' "$existing" | grep -qx "$service"; then
      services="$services $service"
      if printf '%s\n' "$running" | grep -qx "$service"; then
        active=$service
      fi
    fi
  done
fi

restore() {
  if [ "$old" = none ]; then
    echo 'No previous vLLM image was installed' >&2
    return 1
  fi
  echo 'Restoring previous vLLM image'
  docker tag "$old" "$source"
  if [ -n "$compose_image" ]; then docker tag "$old" "$compose_image"; fi
  failed=0
  for service in $services; do
    if [ "$service" != "$active" ]; then
      compose up --no-start --no-deps --force-recreate --pull never "$service" || failed=1
    fi
  done
  if [ -n "$active" ]; then
    compose up -d --no-deps --force-recreate --pull never "$active" || failed=1
  fi
  return "$failed"
}

if [ "$action" = rollback ]; then
  restore
  exit 0
fi
[ "$action" = apply ] || { echo 'Invalid update action' >&2; exit 2; }
if [ "$old" = none ] && [ -n "$active" ]; then
  echo 'Cannot update an active vLLM service without a rollback image' >&2
  exit 2
fi
if [ "$old" != none ]; then trap 'restore' EXIT; fi
echo "Pulling current $source"
docker pull "$source"
if [ -n "$compose_image" ]; then docker tag "$source" "$compose_image"; fi
for service in $services; do
  if [ "$service" != "$active" ]; then
    echo "Recreating stopped vLLM service $service"
    compose up --no-start --no-deps --force-recreate --pull never "$service"
  fi
done
if [ -n "$active" ]; then
  echo "Recreating active vLLM service $active"
  compose up -d --no-deps --force-recreate --pull never "$active"
fi
trap - EXIT
echo 'vLLM image applied; controller will check model readiness'
