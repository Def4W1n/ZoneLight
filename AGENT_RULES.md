# ZoneLight — Agent Architectural Rules & Guardrails

> **MANDATORY INSTRUCTION:** Read `ARCHITECTURE.md` and `AGENT_RULES.md` at the beginning of **EVERY** task or session before planning or editing any file. Violations of these guardrails are strictly forbidden.

---

## 1. Strict 4-Layer Separation of Concerns

The integration under `custom_components/zonelight/` MUST maintain strict boundaries between its 4 layers:

1. **Layer 1 (`engine/`) — Time Engine:**
   - Computes and emits `LightStateContext(phase_id, next_phase_id, progress, timestamp)`.
   - **FORBIDDEN:** Importing from `rooms/`, `inputs/`, `lights/`, or `drivers/`.
2. **Layer 2 (`rooms/`) — Room State Machine:**
   - Manages per-room state (`AUTO`, `PHASE_OVERRIDE`, `MANUAL_DIM`), anti-zombie debouncing, and active-light orchestration.
   - **FORBIDDEN:** Importing concrete MQTT/Z2M payload construction or `inputs/`.
3. **Layer 3 (`inputs/`) — Input Adapters:**
   - Translates hardware switch events (`event`, MQTT, `binary_sensor`/`sensor`) into abstract `InputIntent` values (`TOGGLE`, `NEXT_PHASE`, `DIM_START`, `DIM_STOP`).
   - **FORBIDDEN:** Calling `light.turn_on`, `light.turn_off`, or `mqtt.async_publish` directly.
4. **Layer 4 (`lights/` & `drivers/`) — Output Drivers & Proxy Lights:**
   - Implements `light.*_proxy` entities and pluggable output drivers (`SceneDriver`, `ParameterDriver`).
   - **FORBIDDEN:** Embedding time-of-day logic, solar math, or room state-machine transitions.

---

## 2. Hard Guardrails (Never Violate)

### Rule 1: No Hardcoded Phases
- All phases MUST live in `PhaseRegistry` (`phases.py` / defaults in `const.py`).
- **NEVER** hardcode phase names (`"morning"`, `"night"`, etc.), Z2M scene IDs, or phase counts (`range(1, 6)`, `== 5`) in business logic, `if/else` chains, or UI flows.
- All phase cycling (`next_phase`, `prev_phase`) MUST use modulo wrap-around (`% len(phases)`).
- Adding a 6th or 7th phase to `PhaseRegistry` must work automatically across Room `select` entities, cycling services, Calibration Wizard, and `SceneDriver` fallback.

### Rule 2: No Direct Bulb Calls Bypassing `ZigbeeCommandQueue`
- All multi-light updates, background phase syncs, and Zigbee/MQTT dispatches MUST be enqueued through the centralized `ZigbeeCommandQueue`.
- Never scatter raw `hass.services.async_call("light", ...)` or `mqtt.async_publish(...)` loops across rooms or drivers.
- `dry_run` mode MUST be respected universally at the queue/driver boundary so enabling `dry_run` guarantees zero real hardware commands are dispatched.

### Rule 3: No Turning On Off-Bulbs During Phase Sync (3-Pass Smart Group Coalescing)
- `fixture_group` (multi-bulb luminaire/chandelier acting as one light) updates in 1 single group command whenever its own state is `"on"` and outside anti-zombie lockout.
- `zone_group` (composite group with explicit `member_entity_ids`) may be targeted with a single group command **ONLY** when its resolved member list is non-empty AND **100% of its member bulbs** are currently `"on"` and outside anti-zombie lockout (marking covered members in `handled_entity_ids` to avoid duplicates).
- Whenever only a subset of a `zone_group` is `"on"`, the group command MUST be skipped and updates MUST ONLY be dispatched to individual `"on"` lights outside anti-zombie lockout.

### Rule 4: Anti-Zombie Turn-Off Integrity
- Every turn-off action on a light or room MUST register an anti-zombie lockout timestamp.
- Delayed Zigbee `"on"` state reports arriving during the lockout window MUST NOT re-trigger phase sync or prevent the room from auto-resetting to `AUTO` once all physical lights are off.

### Rule 5: HomeKit & Output Driver Safety
- Proxy Light entities MUST translate `brightness == 0` in `async_turn_on` cleanly into `async_turn_off`.
- `SceneDriver` MUST fall back gracefully (nearest calibrated scene or `ParameterDriver`) when a `phase_id` has not been calibrated on a specific bulb—never raise `KeyError` or fail silently without lighting the bulb.
- Use modern Home Assistant `color_temp_kelvin` APIs (never deprecated mired `color_temp`).

### Rule 6: Strict Typing & Modern Home Assistant 2025/2026 Standards
- Every Python file MUST start with `from __future__ import annotations`.
- Full PEP 484 type hints on all functions, methods, attributes, and dataclasses.
- Use typed `ConfigEntry[ZoneLightRuntimeData]` (`entry.runtime_data`); do **NOT** store integration runtime state in `hass.data[DOMAIN]`.
- All I/O and entity operations MUST be fully `async` (`async_setup_entry`, `async_unload_entry`, `CoordinatorEntity` where applicable). Never perform blocking I/O on the event loop.

### Rule 7: MVP Phased Delivery Discipline
- Keep v0.1 clean, cohesive, and production-quality with all 4 layer interfaces intact.
- Preserve v0.2 extension hooks cleanly (`LightStateContext.progress`, `LightStateContext.next_phase_id`, `RoomMode.MANUAL_DIM`, `InputIntent.DIM_START`, `InputIntent.DIM_STOP`) without introducing speculative or half-implemented v0.2 features.

### Rule 8: No Hardware Assumptions & Mandatory Tests
- Never assume physical Zigbee hardware is available during development or CI.
- All core behaviors (Time Engine, `PhaseRegistry` extensibility, `ZigbeeCommandQueue` rate limiting & coalescing, Anti-Zombie debounce, Proxy Light HomeKit `brightness: 0`, `SceneDriver` fallback, Calibration Wizard MQTT `scene_store`) MUST have automated unit/integration tests in `tests/` using `pytest-homeassistant-custom-component`.
