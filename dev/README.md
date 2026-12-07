# ZoneLight — Isolated Podman Test Environment

This dev stack runs Home Assistant and Eclipse Mosquitto completely isolated from other projects on this host (such as `ha-smart-zone-test` on port `8123`).

| Service | Container Name | Network | Host Binding | Internal Address |
| :--- | :--- | :--- | :--- | :--- |
| Home Assistant | `ha-zonelight-test` | `zonelight-test-net` | `http://127.0.0.1:8124` | `ha-zonelight-test:8123` |
| Mosquitto MQTT | `mosquitto-zonelight-test` | `zonelight-test-net` | `127.0.0.1:1884` | `mosquitto-zonelight-test:1883` |

---

## 1. Start / Stop the Isolated Stack

```bash
# Start Home Assistant + Mosquitto (auto-seeds test_config/configuration.yaml)
./dev/start_test_env.sh up

# Tail Home Assistant logs (custom_components.zonelight is at DEBUG level)
./dev/start_test_env.sh logs

# Restart Home Assistant after editing custom_components/zonelight/
./dev/start_test_env.sh restart

# Stop and remove only the ZoneLight test containers
./dev/start_test_env.sh down
```

---

## 2. Connect Home Assistant to the Test MQTT Broker

1. Open **http://127.0.0.1:8124** and complete onboarding.
2. Go to **Settings → Devices & Services → Add Integration → MQTT**.
3. Enter the broker details:
   - **Broker:** `mosquitto-zonelight-test`
   - **Port:** `1883`
   - **Username / Password:** leave empty (anonymous access is enabled for local dev).
4. Add **ZoneLight** via **Settings → Devices & Services → Add Integration → ZoneLight**.
   - Use the `demo:` virtual lights (`light.bed_light`, `light.ceiling_lights`, `light.kitchen_lights`) to test Rooms, Proxy Lights, `ParameterDriver`, `SceneDriver`, and the Scene Calibration Wizard.

---

## 3. Inspect `scene_store` & `scene_recall` MQTT Payloads Live

Watch all outgoing Zigbee2MQTT scene commands published by ZoneLight's `SceneDriver` and Scene Calibration Wizard:

```bash
# Subscribe inside the isolated Mosquitto container
podman exec -it mosquitto-zonelight-test mosquitto_sub -h 127.0.0.1 -p 1883 -t 'zigbee2mqtt/#' -v
```

Or from the host (if `mosquitto-clients` is installed locally):

```bash
mosquitto_sub -h 127.0.0.1 -p 1884 -t 'zigbee2mqtt/#' -v
```

When running the **Scene Calibration Wizard**, you will see payloads like:
```text
zigbee2mqtt/living_room_bulb/set {"scene_store": {"ID": 1, "name": "morning"}}
```
And when recalling calibrated phases via `SceneDriver`:
```text
zigbee2mqtt/living_room_bulb/set {"scene_recall": 1}
```
