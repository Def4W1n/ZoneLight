#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_FILE="${SCRIPT_DIR}/podman-compose.yml"
TEST_CONFIG_DIR="${REPO_ROOT}/test_config"

NETWORK_NAME="zonelight-test-net"
MQTT_CONTAINER="mosquitto-zonelight-test"
HA_CONTAINER="ha-zonelight-test"

# Ensure isolated persistent directories exist
mkdir -p "${TEST_CONFIG_DIR}/mosquitto/data" "${TEST_CONFIG_DIR}/mosquitto/log"

# Seed test_config/configuration.yaml from template on first run
if [[ ! -f "${TEST_CONFIG_DIR}/configuration.yaml" ]]; then
  cp "${SCRIPT_DIR}/configuration.yaml.template" "${TEST_CONFIG_DIR}/configuration.yaml"
  echo "Seeded ${TEST_CONFIG_DIR}/configuration.yaml from template."
fi

ACTION="${1:-up}"

has_compose() {
  command -v podman-compose >/dev/null 2>&1 || podman compose version >/dev/null 2>&1
}

run_compose() {
  if command -v podman-compose >/dev/null 2>&1; then
    podman-compose -f "${COMPOSE_FILE}" "$@"
  else
    podman compose -f "${COMPOSE_FILE}" "$@"
  fi
}

native_up() {
  podman network exists "${NETWORK_NAME}" || podman network create "${NETWORK_NAME}" >/dev/null

  if podman container exists "${MQTT_CONTAINER}"; then
    podman start "${MQTT_CONTAINER}" >/dev/null
  else
    podman run -d \
      --name "${MQTT_CONTAINER}" \
      --network "${NETWORK_NAME}" \
      --restart unless-stopped \
      -p 127.0.0.1:1884:1883 \
      -v "${SCRIPT_DIR}/mosquitto/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro,z" \
      -v "${TEST_CONFIG_DIR}/mosquitto/data:/mosquitto/data:z" \
      -v "${TEST_CONFIG_DIR}/mosquitto/log:/mosquitto/log:z" \
      docker.io/library/eclipse-mosquitto:2 >/dev/null
  fi

  if podman container exists "${HA_CONTAINER}"; then
    podman start "${HA_CONTAINER}" >/dev/null
  else
    podman run -d \
      --name "${HA_CONTAINER}" \
      --network "${NETWORK_NAME}" \
      --restart unless-stopped \
      -p 127.0.0.1:8124:8123 \
      -e TZ=Europe/Prague \
      -v "${TEST_CONFIG_DIR}:/config:z" \
      -v "${REPO_ROOT}/custom_components:/config/custom_components:ro,z" \
      ghcr.io/home-assistant/home-assistant:stable >/dev/null
  fi
}

native_down() {
  podman rm -f "${HA_CONTAINER}" "${MQTT_CONTAINER}" >/dev/null 2>&1 || true
}

case "${ACTION}" in
  up)
    if has_compose; then
      run_compose up -d
    else
      native_up
    fi
    echo ""
    echo "ZoneLight isolated test stack is running:"
    echo "  Home Assistant UI : http://127.0.0.1:8124"
    echo "  Mosquitto MQTT    : 127.0.0.1:1884 (internal: ${MQTT_CONTAINER}:1883)"
    ;;
  down)
    if has_compose; then
      run_compose down
    else
      native_down
    fi
    ;;
  logs)
    podman logs -f "${HA_CONTAINER}"
    ;;
  restart)
    podman restart "${HA_CONTAINER}"
    ;;
  *)
    echo "Usage: $0 [up|down|logs|restart]" >&2
    exit 1
    ;;
esac
