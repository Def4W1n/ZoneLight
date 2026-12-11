# ZoneLight — Project Roadmap & TODO

## v0.1 — MVP Core (Completed)
- [x] Codify 4-layer architecture in `ARCHITECTURE.md` and strict guardrails in `AGENT_RULES.md`
- [x] Implement `PhaseRegistry` Single Source of Truth (dynamic N-phase support, modulo wrap-around)
- [x] Implement centralized `ZigbeeCommandQueue` (rate-limiting, per-target coalescing, priority, `dry_run`)
- [x] Implement Layer 1 Time Engine (`AstronomicalTimeProvider`, `FixedScheduleTimeProvider`, `HybridTimeProvider`) + `ZoneLightCoordinator`
- [x] Implement Layer 2 `RoomController` (`AUTO` / `PHASE_OVERRIDE`, Anti-Zombie turn-off lockout & auto-reset, active-only individual light sync)
- [x] Implement Layer 3 `InputAdapterManager` (`event`, MQTT, `sensor` -> `InputIntent`, boot-safe filtering)
- [x] Implement Layer 4 `ParameterDriver` (pluggable `BaseCurveStrategy` + Kelvin clamping + `xy`/`rgb` support), `SceneDriver` (Z2M `scene_recall` + graceful uncalibrated fallback), and `ZoneLightProxyLight` (HomeKit `brightness: 0`, `filter_supported_color_modes`, HA Label)
- [x] Implement modern Config Flow & Options Flow with Interactive Z2M Scene Calibration Wizard and Light Group/Proxy rejection guardrails
- [x] Full `pytest-homeassistant-custom-component` test suite (55 passing tests against HA 2026)
- [x] Official HA `diagnostics.py` (1-click Download Diagnostics) + in-memory `EventTraceBuffer` black-box recorder
- [x] Full RGB support in `ParameterDriver` (Kelvin→HS auto-conversion, optional custom phase RGB, and per-light software calibration wizard)
- [x] Set up Git workflow (`dev`/`main`), GitHub Actions CI/CD (`validate.yml`, `release.yml`), `GEMINI.md`, and isolated Podman + Mosquitto dev stack (`127.0.0.1:8124` / `127.0.0.1:1884`)

## v0.1 — Pre-Release Verification
- [x] Smoke-test ZoneLight live in `ha-zonelight-test` (`http://127.0.0.1:8124`) with `demo:` lights and `mosquitto-zonelight-test` (`1883` internal / `1884` host)
- [ ] Cut first beta tag (`v0.1.0-beta.1`) on `dev` and verify GitHub Actions release pipeline
- [ ] Validate HACS installation flow and cut `v0.1.0` on `main`

## v0.2 — Continuous Circadian & Smooth Dimming (In Progress / Planned)
- [x] Implement `RoomMode.MANUAL_DIM` (lock user-adjusted brightness while color temperature continues adapting)
- [x] Implement 3 Proxy Light roles (`individual`, `fixture_group`, `zone_group`) with recursive nested group coalescing & explicit `member_entity_ids`
- [x] Implement UI editors for Proxy Lights, Phase defaults (brightness/Kelvin), Fixed/Hybrid schedules, preset override timeout, and External Turn-On Sync
- [ ] Implement `InterpolatedCurve(BaseCurveStrategy)` using `LightStateContext.progress` and `next_phase_id` for smooth continuous transitions
- [x] Implement `InputIntent.BRIGHTEN` / `DIM` step dimming and `DIM_UP_START` / `DIM_DOWN_START` / `DIM_STOP` smooth hold/release dimming loops (brightness-only, preserving active warm color)
- [x] Batch room calibration option in the Scene Calibration Wizard
- [ ] Adaptive backoff on Z2M coordinator timeouts
