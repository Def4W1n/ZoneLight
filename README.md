<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="custom_components/zonelight/brand/dark_logo@2x.png">
    <source media="(prefers-color-scheme: light)" srcset="custom_components/zonelight/brand/logo@2x.png">
    <img alt="ZoneLight — Smart Lighting" src="custom_components/zonelight/brand/logo@2x.png" width="420">
  </picture>
</p>

# ZoneLight

Intelligent, flicker-free circadian lighting control for Home Assistant with native Apple HomeKit compatibility and Zigbee2MQTT (Z2M) hardware scene support.

## Key Features

- **Flicker-Free Proxy Lights (`light.*_proxy`):** Applies target circadian brightness and color temperature immediately on turn-on (no flash), translates Apple HomeKit `brightness: 0` cleanly into `turn_off`, auto-detects color modes, and attaches a configurable HA Label (`homekit_proxy`).
- **4-Layer Modular Architecture:** Strictly decoupled Time Engine (`Astronomical`, `Fixed`, `Hybrid`), Room State Machine (`AUTO` / `PHASE_OVERRIDE`), Input Adapters (`event`, MQTT, `sensor`), and Output Drivers (`SceneDriver` / `ParameterDriver`).
- **Global Zigbee Rate-Limited Queue:** Paces and coalesces outgoing Zigbee/MQTT commands (default `350 ms`) to prevent coordinator unicast storms, with a universal `dry_run` mode.
- **Anti-Zombie Turn-Off Protection:** Asymmetric debounce lockout prevents delayed Zigbee state reports from re-triggering lights during phase changes and automatically resets manual overrides to `AUTO` once all room lights remain off.
- **Interactive Z2M Scene Calibration Wizard:** Built-in Options Flow wizard that previews each registered phase live and stores hardware scenes directly via `zigbee2mqtt/<friendly_name>/set` (`scene_store`).
- **Single Source of Truth (`PhaseRegistry`):** Adding custom phases dynamically propagates across Room selectors, wrap-around cycling, calibration, and safe fallback.

## Installation (HACS)

1. Open **HACS → Integrations → Custom repositories**.
2. Add this repository URL with category **Integration**.
3. Install **ZoneLight** and restart Home Assistant.
4. Go to **Settings → Devices & Services → Add Integration → ZoneLight**.

## Development & Testing

```bash
# Run unit & integration tests
.venv/bin/pytest -v

# Start isolated Podman + Mosquitto test stack (http://127.0.0.1:8124)
./dev/start_test_env.sh up
```
