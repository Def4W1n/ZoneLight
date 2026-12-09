# ZoneLight — System Architecture Blueprint

**Integration Name:** ZoneLight  
**Home Assistant Domain:** `zonelight`  
**Distribution:** HACS-compatible Custom Integration  
**Target Platform:** Home Assistant Core 2025/2026 (Python 3.12+, fully async, strict typing)

---

## 1. Core Philosophy & Problem Solved

Standard Home Assistant adaptive lighting integrations suffer from three fundamental flaws on Zigbee networks and Apple HomeKit setups:

1. **Turn-On Flicker / Flash:** Lights turn on at their previous brightness/color temperature and are adjusted milliseconds later via a second command, causing a jarring visual flash (especially at night).
2. **Zigbee Unicast Storms:** Updating multiple bulbs simultaneously floods the Zigbee coordinator with concurrent unicast frames, causing dropped packets, sluggish switches, and device timeouts.
3. **Zombie Re-Triggers:** Delayed Zigbee state reports arriving right after a room is turned off—coinciding with a circadian phase transition—can falsely treat a light as still `on` and turn it back on.

**ZoneLight** eliminates these issues through four foundational mechanisms:

- **Flicker-Free Proxy Light Entities (`light.*_proxy`):** Virtual light entities exposed to Apple HomeKit and physical switches. On `turn_on`, ZoneLight immediately dispatches the exact target state (via Zigbee2MQTT hardware scenes or direct target parameters) in a single atomic action.
- **Global Zigbee Rate-Limited Queue (`ZigbeeCommandQueue`):** Every background, multi-light, and Zigbee/MQTT command flows through a centralized async queue with configurable inter-command pacing (default `350 ms`, configurable `300–500 ms`) and per-target command coalescing.
- **Anti-Zombie Turn-Off Protection:** An asymmetric debounce/lockout window tracks recent turn-off commands per light and per room so delayed Zigbee state reports cannot re-trigger lights during phase changes or block automatic override reset.
- **Dry-Run Mode (`dry_run`):** A first-class configuration flag that logs all outgoing Zigbee/MQTT and service payloads without dispatching them to hardware, enabling safe development and staging verification.

---

## 2. High-Level 4-Layer Modular Architecture

The codebase under `custom_components/zonelight/` is strictly partitioned into **4 independent layers** plus a thin **Core Infrastructure** package. Layers communicate exclusively through typed internal data contracts.

```mermaid
flowchart TD
    subgraph Core["Shared Core Infrastructure"]
        PR["PhaseRegistry (Single Source of Truth)"]
        ZQ["ZigbeeCommandQueue (Rate-Limited + Coalescing)"]
        RD["ZoneLightRuntimeData (ConfigEntry.runtime_data)"]
    end

    subgraph L1["Layer 1: Time Engine (engine/)"]
        TP["Time Providers\n(Astronomical / Fixed / Hybrid)"]
        CTX["LightStateContext\n(phase_id, next_phase_id, progress, timestamp)"]
        TP --> CTX
    end

    subgraph L3["Layer 3: Input Adapters (inputs/)"]
        SW["Physical Switch Listeners\n(Z2M event / MQTT / HA sensor)"]
        INT["InputIntent\n(TOGGLE / NEXT_PHASE / DIM_*)"]
        SW --> INT
    end

    subgraph L2["Layer 2: Room State Machine (rooms/)"]
        RM["RoomController\n(AUTO / PHASE_OVERRIDE / MANUAL_DIM)\n+ Anti-Zombie Debounce"]
        RE["Room Entities\n(select, switch, button)"]
        RM --- RE
    end

    subgraph L4["Layer 4: Output Drivers & Proxy Lights (lights/ & drivers/)"]
        PL["Proxy Light Entity (light.*_proxy)\n(HomeKit brightness:0, HA Label)"]
        SD["SceneDriver\n(Z2M scene_recall + fallback)"]
        PD["ParameterDriver\n(brightness + color_temp/hs)"]
        PL --> SD
        PL --> PD
    end

    PR -.-> L1
    PR -.-> L2
    PR -.-> L4

    CTX --> RM
    INT --> RM
    INT --> PL
    RM -->|"Active ON lights only"| SD
    RM -->|"Active ON lights only"| PD
    SD --> ZQ
    PD --> ZQ
```

### Strict Dependency Direction

| Layer | Package | Allowed Internal Imports | Forbidden Imports |
| :--- | :--- | :--- | :--- |
| **Core** | `const.py`, `models.py`, `phases.py`, `queue.py` | Standard library, HA core | `engine/`, `rooms/`, `inputs/`, `lights/`, `drivers/` |
| **Layer 1: Time Engine** | `engine/` | Core (`phases.py`, `models.py`) | `rooms/`, `inputs/`, `lights/`, `drivers/` |
| **Layer 2: Room State Machine** | `rooms/` | Core, Layer 1 (`LightStateContext`), Driver interface (`drivers/base.py`) | `inputs/`, concrete MQTT/Z2M payloads in `drivers/scene.py` |
| **Layer 3: Input Adapters** | `inputs/` | Core (`InputIntent`), Layer 2/4 command callbacks | Direct `light.turn_on`, MQTT publish, `drivers/` |
| **Layer 4: Output Drivers & Proxy Lights** | `lights/`, `drivers/` | Core (`PhaseRegistry`, `ZigbeeCommandQueue`), Layer 2 read interface | `engine/` internals, `inputs/` |

---

## 3. Single Source of Truth: `PhaseRegistry`

All circadian phases are defined in **one central registry** (`phases.py`, backed by defaults in `const.py`). No other module may hardcode phase names, Z2M scene IDs, or phase counts.

### Data Model

```python
@dataclass(frozen=True, slots=True)
class PhaseDefinition:
    phase_id: str                        # e.g. "morning"
    z2m_scene_id: int                    # e.g. 1 (hardware Z2M scene slot)
    name: str                            # Human-readable label, e.g. "Morning"
    default_brightness_pct: int          # 1..100
    default_color_temp_kelvin: int       # e.g. 2700..6500
    default_hs_color: tuple[float, float] | None = None
```

### Default Phase Table (v0.1)

| Order | `phase_id` | `z2m_scene_id` | Default Brightness | Default Color Temp |
| :---: | :--- | :---: | :---: | :---: |
| 0 | `morning` | `1` | 75% | 4000 K |
| 1 | `day` | `2` | 100% | 5000 K |
| 2 | `dusk` | `3` | 70% | 3200 K |
| 3 | `evening` | `4` | 45% | 2700 K |
| 4 | `night` | `5` | 15% | 2200 K |

### Dynamic Extensibility Contract

Adding a new phase (e.g., `deep_night`, `z2m_scene_id=6`) to `PhaseRegistry` MUST automatically propagate without code changes elsewhere:

1. **Room `select` Entity:** Options list is derived dynamically from `registry.phase_ids`.
2. **Phase Cycling Math:** `next_phase` and `prev_phase` compute `(current_idx ± 1) % len(registry)`.
3. **Scene Calibration Wizard:** Iterates over `registry.ordered_phases()`.
4. **Uncalibrated Bulb Fallback:** If a light in `SceneDriver` mode has not yet been calibrated for a newly added `phase_id`, `SceneDriver` gracefully falls back to the nearest calibrated phase (by registry order) or delegates to `ParameterDriver`—never raising an unhandled exception.

---

## 4. Detailed Layer Specifications

### Layer 1: Time Engine (`engine/`)

Responsible for computing the global circadian state from time and solar data.

- **Unified Output Contract (`LightStateContext`):**
  ```python
  @dataclass(frozen=True, slots=True)
  class LightStateContext:
      phase_id: str
      next_phase_id: str
      progress: float        # 0.0 <= progress <= 1.0 within current phase
      timestamp: datetime    # UTC-aware timestamp
  ```
- **Pluggable Providers (`BaseTimeProvider` ABC):**
  1. **`AstronomicalTimeProvider`:** Reads `sun.sun` attributes (`elevation`, `rising`) and maps solar elevation thresholds to phases in `PhaseRegistry`, computing normalized `progress` toward the next elevation boundary.
  2. **`FixedScheduleTimeProvider`:** Evaluates ordered time-of-day windows with independent weekday (`mon–fri`) and weekend (`sat–sun`) schedules.
  3. **`HybridTimeProvider`:** Uses solar events (`sunrise`, `sunset`, elevation crossings) clamped by configurable earliest/latest wall-clock boundaries.
- **v0.2 Interpolation Hook:** In v0.1, Rooms and Drivers act on discrete `phase_id` changes. Because `progress` and `next_phase_id` are already populated on every tick, a v0.2 `InterpolatedCurve` module can compute smooth continuous transitions between `phase_id` and `next_phase_id` without altering Rooms, Proxy Lights, or Switches.

### Layer 2: Room State Machine (`rooms/`)

Each Room is modeled as an independent controller and Home Assistant Device (`DeviceInfo`).

- **Room States (`RoomMode`):**
  - `AUTO`: Active phase tracks the global Time Engine `LightStateContext.phase_id`.
  - `PHASE_OVERRIDE`: User explicitly selected or cycled a phase for this room; global phase ticks do not overwrite the room's phase until reset.
  - `MANUAL_DIM`: User explicitly adjusted brightness on a Proxy Light; subsequent circadian phase transitions continue adapting color temperature while preserving the user's locked brightness (skipping group multicast for dimmed members) until the light turns off or override is reset.
- **External Turn-On Sync (`sync_on_external_turn_on`, default `False`):**
  - Optional setting that automatically applies the room's active circadian phase whenever a physical bulb transitions to `on` externally (e.g., power restoration `unavailable → on`), guarded by a 3s internal turn-on grace window so Proxy turn-on commands never double-fire.
- **Exposed Home Assistant Entities per Room:**
  - `select.zonelight_<room>_phase`: Current effective phase (options from `PhaseRegistry`). Selecting an option transitions the room to `PHASE_OVERRIDE` and syncs currently ON lights.
  - `switch.zonelight_<room>_override`: Reflects whether the room is in `PHASE_OVERRIDE`. Turning OFF returns the room to `AUTO` and syncs active lights to the Time Engine's current phase.
  - `button.zonelight_<room>_next_phase` & `button.zonelight_<room>_prev_phase` (plus integration services `zonelight.next_phase` / `zonelight.prev_phase`): Cycles phase with wrap-around `% len(phases)`.
  - `button.zonelight_<room>_force_day_phase` (`ZoneLightForceDayButton`): Emergency / nursery override that forces the room into `"day"` phase (`PHASE_OVERRIDE`), clears Anti-Zombie turn-off lockouts & manual dim locks, and immediately ignites all room lights at full daytime brightness (preferring largest-first `zone_group` / `fixture_group` multicast).
- **Anti-Zombie Turn-Off & Auto-Reset:**
  - When a light or room receives a turn-off command, a per-light lockout deadline (`now + anti_zombie_window_s`, default `4.0s`) is recorded.
  - While a light is within its anti-zombie lockout window, delayed `on` state reports from Zigbee are ignored for phase-sync eligibility.
  - When **all** physical lights in a room report `off` and remain `off` past the anti-zombie debounce window, the room automatically clears `PHASE_OVERRIDE` and returns to `AUTO`.
  - **Preset Override Timeout (`preset_override_timeout_s`, default `300 s` / 5 min):** If a user changes a room's phase while all lights are `off` and does not turn any light `on` within this timeout, the room automatically resets `PHASE_OVERRIDE` → `AUTO`. Turning any light `on` before the timeout cancels it.
- **3-Pass Smart Group & Active-Only Phase-Sync Execution Rule (Rule #3 Safe):**
  - Each Proxy Light has one of 3 explicit roles (`light_role`):
    - `individual`: standalone bulb in the room.
    - `fixture_group`: multi-bulb Z2M luminaire/chandelier whose individual bulbs are NOT managed separately.
    - `zone_group`: composite room/zone group with explicit `member_entity_ids` (legacy `"group"` normalizes to `"zone_group"`).
  - When a room's effective phase changes, `RoomController` executes 3 passes while tracking `handled_entity_ids`:
    1. **Pass 1 (`fixture_group`):** Whenever state is `on` and outside anti-zombie lockout, always dispatches **1 single group command**.
    2. **Pass 2 (`zone_group`):** Resolves explicit `member_entity_ids` (falling back to HA `entity_id` attribute if present). ONLY if non-empty AND **100% of member bulbs** are currently `on` (and outside lockout), dispatches **1 single group command** and adds all members to `handled_entity_ids`. Otherwise skips the group command completely so off-bulbs are **never** turned on.
    3. **Pass 3 (`individual`):** Skips `handled_entity_ids` and dispatches updates **ONLY** to remaining `on` individual lights outside anti-zombie lockout.

### Layer 3: Input Adapters (`inputs/`)

Decouples physical wall switches and remotes from lighting logic with zero user YAML required.

- **Supported Binding Sources (configured via Config/Options Flow):**
  - Zigbee2MQTT `event` entities (`event.*`)
  - Raw MQTT action topics (`zigbee2mqtt/<switch_friendly_name>/action`)
  - Home Assistant `binary_sensor` / `sensor` action entities
- **Abstract Intents (`InputIntent`):**
  - `single` → `InputIntent.TOGGLE` (toggles target Proxy Light or Room)
  - `double` → `InputIntent.NEXT_PHASE` (cycles Room to next phase)
  - `triple` / `force_day` (or custom-mapped `hold`) → `InputIntent.FORCE_DAY` (triggers `RoomController.async_force_day_phase(turn_on_lights=True)`)
  - `hold` → `InputIntent.DIM_START` *(configurable per switch in Options Flow; dimming stubbed for v0.2)*
  - `release` → `InputIntent.DIM_STOP` *(cleanly stubbed for v0.2)*
- Event-to-intent mappings are configurable per switch adapter so different hardware vendors (Aqara, Hue Dimmer, IKEA, Sonoff) normalize cleanly into the same 4 intents.

### Layer 4: Output Drivers & Proxy Lights (`lights/` & `drivers/`)

#### Proxy Light Entity (`light.*_proxy`)

- Wraps an `individual` bulb, a multi-bulb `fixture_group` luminaire, or a composite `zone_group` (`light_role: individual | fixture_group | zone_group`) and exposes a native HA `LightEntity` optimized for Apple HomeKit.
- Manual `async_turn_on` / `async_turn_off` on a `fixture_group` or `zone_group` Proxy Light dispatches a single group command (simultaneous ignition/shutdown) and clears/records Anti-Zombie lockouts (including `member_entity_ids` for `zone_group`).
- **Capability Auto-Detection:** Inspects the target physical light's `supported_color_modes` (`onoff`, `brightness`, `color_temp`, `hs`, `xy`, `rgb`) at setup, with a manual override option in Config Flow for quirky bulbs.
- **Apple HomeKit Quirk Handling:** HomeKit frequently sends `light.turn_on` with `brightness: 0` to turn off a light. The Proxy Light intercepts `brightness == 0` and translates it cleanly into `async_turn_off()`.
- **Automatic HA Labeling:** Applies a configurable Home Assistant Label (default: `homekit_proxy`) to the Proxy Light entity in the Entity Registry so users can expose all ZoneLight proxies to HomeKit Bridge via a single label filter.
- **Flicker-Free Turn-On:** When `async_turn_on` is called without explicit user color/brightness overrides, the Proxy Light fetches the Room's active `LightStateContext` and invokes the configured Output Driver immediately so the bulb illuminates directly into the target circadian state.

#### Pluggable Output Drivers (`BaseOutputDriver` ABC)

1. **`SceneDriver` (Pro Zigbee Mode):**
   - Maps `phase_id` → calibrated Z2M scene ID (`int`) stored in the light's configuration.
   - Dispatches `{"scene_recall": <z2m_scene_id>}` to `zigbee2mqtt/<friendly_name>/set` via `ZigbeeCommandQueue` (or calls `scene.turn_on` if configured for HA scenes).
   - **Graceful Fallback:** If `phase_id` is not present in the light's calibrated scene map:
     1. Attempts to fall back to the nearest calibrated phase in `PhaseRegistry` order (if configured for scene-fallback), OR
     2. Delegates directly to `ParameterDriver` using the phase's defaults from `PhaseRegistry`.
     Never raises a `KeyError` or leaves the bulb unresponsive.
2. **`ParameterDriver` (Universal Mode):**
   - Resolves a `ColorTarget(brightness_255, color_temp_kelvin, hs_color)` via a pluggable `BaseCurveStrategy` (v0.1: `DiscretePhaseCurve`; v0.2 drop-in: `InterpolatedCurve` using `LightStateContext.progress` and `next_phase_id`).
   - Clamps `color_temp_kelvin` to the physical bulb's `min_color_temp_kelvin` / `max_color_temp_kelvin` range, filters parameters strictly against the bulb's supported color modes (`onoff`, `brightness`, `color_temp`, `hs`, `xy`, `rgb`), and dispatches `light.turn_on` via `ZigbeeCommandQueue`.
   - For pure RGB bulbs without `color_temp` (or lights with `capability_override="color"`), uses the phase's optional custom `default_hs_color` (configurable via RGB color picker in the Phase Editor) or automatically converts `color_temp_kelvin` to `hs_color` via `homeassistant.util.color.color_temperature_to_rgb` + `color_RGB_to_hs`.
   - **Per-Light Software Calibration (`custom_phase_params`):** Supports calibrating individual `ParameterDriver` lights through the Interactive Calibration Wizard — capturing each bulb's live `brightness` + `color_temp_kelvin`/`hs_color`/`xy_color`/`rgb_color` per phase to compensate for differences across bulb brands (IKEA, Hue, Tuya, Wi-Fi strips) without needing Z2M scenes.

---

## 5. Zigbee Anti-Congestion & `ZigbeeCommandQueue`

All Zigbee/MQTT and multi-light commands pass through a single integration-wide `ZigbeeCommandQueue` owned by `ZoneLightRuntimeData`.

- **Rate Limiting:** Enforces a configurable minimum spacing between consecutive dispatches (default `350 ms`, configurable `300–500 ms`).
- **Per-Target Coalescing:** Each queued command carries a `coalesce_key` (e.g., `entity_id` or MQTT topic). If a newer command arrives for the same key before the older one is dispatched, the stale command is superseded in place—preventing queue buildup during rapid phase cycling.
- **Priority Support:** Interactive user actions (`INTENT_TOGGLE`, direct Proxy Light turn-on/off) can be enqueued ahead of background circadian phase-sync updates.
- **Dry-Run Enforcement:** When `dry_run=True`, the queue still exercises rate limiting and coalescing logic (preserving timing semantics for testing) but logs the payload at `INFO` level instead of executing `mqtt.async_publish` or `hass.services.async_call`.
- **Clean Shutdown:** Cancels the background worker task cleanly in `async_unload_entry`.

---

## 6. Interactive Scene Calibration Wizard (Options Flow)

When configuring a light in `SceneDriver` mode, ZoneLight provides a guided step-by-step Options Flow wizard:

1. **Dynamic Phase Iteration:** Fetches all phases from `PhaseRegistry.ordered_phases()`.
2. **Live Preview:** For each phase, dispatches the phase's `default_brightness_pct` and `default_color_temp_kelvin` to the physical bulb so the user sees the lighting live in the room.
3. **Interactive Adjustment:** The user either clicks **Confirm & Save** immediately or fine-tunes the bulb manually in HA / HomeKit and then clicks **Confirm & Save** (or **Skip**).
4. **Z2M Hardware Storage:**
   - Reads the physical bulb's live state.
   - Resolves the bulb's Zigbee2MQTT `friendly_name` via the Home Assistant Device Registry (matching MQTT/Z2M device identifiers or explicit override).
   - Publishes `{"scene_store": {"ID": <phase.z2m_scene_id>, "name": "<phase.phase_id>"}}` to `zigbee2mqtt/<friendly_name>/set` via `ZigbeeCommandQueue` (respecting `dry_run`).
   - Persists `{phase_id: z2m_scene_id}` in the light's configuration entry data.

---

## 7. Home Assistant Integration Structure & Runtime Data

ZoneLight follows modern Home Assistant 2025/2026 conventions:

- **`ConfigEntry.runtime_data`:** Stores a strongly typed `ZoneLightRuntimeData` dataclass holding:
  - `phase_registry: PhaseRegistry`
  - `command_queue: ZigbeeCommandQueue`
  - `coordinator: ZoneLightCoordinator` (wrapping the active `BaseTimeProvider`)
  - `rooms: dict[str, RoomController]`
  - `input_manager: InputAdapterManager`
  - `dry_run: bool`
- **No `hass.data[DOMAIN]` sprawl:** Entry-scoped state lives exclusively in `entry.runtime_data`.
- **Platforms:** `light`, `select`, `switch`, `button`.

---

## 8. Isolated Development & Testing Strategy

Development and verification require **zero physical Zigbee hardware**:

1. **Local Docker Dev Environment (`dev/`):**
   - `dev/docker-compose.yml`: Runs Home Assistant + Eclipse Mosquitto MQTT broker.
   - `dev/config/configuration.yaml`: Enables `demo:` virtual lights, MQTT integration, and `custom_components.zonelight: debug` logging.
2. **Automated Test Suite (`tests/`):**
   - Powered by `pytest` + `pytest-homeassistant-custom-component`.
   - Deterministic tests covering:
     - `PhaseRegistry` dynamic extension (adding a 6th phase and verifying wrap-around + option updates).
     - Time Engine transitions (Astronomical, Fixed weekday/weekend, Hybrid clamping, `progress` bounds).
     - `ZigbeeCommandQueue` rate-limiting spacing, per-target coalescing, priority ordering, and `dry_run`.
     - Anti-Zombie turn-off debounce lockout and Room auto-reset to `AUTO`.
     - Phase sync updating ONLY `on` individual lights (never `off` lights or groups).
     - Proxy Light `brightness: 0` → `turn_off`, capability auto-detection, and HA label assignment.
     - `SceneDriver` MQTT `scene_recall`, graceful uncalibrated fallback, and Calibration Wizard `scene_store` payload generation.
     - Input Adapter event-to-intent translation (`single`, `double`, `hold`/`release` stubs).

---

## 9. Phased Delivery Roadmap

| Capability | MVP v0.1 | Future v0.2+ |
| :--- | :--- | :--- |
| 4-Layer Architecture & Data Contracts | Full implementation | Stable |
| `PhaseRegistry` (5 defaults, dynamic N phases) | Full implementation | Custom user-defined phases in UI |
| Time Engine (`Astronomical`, `Fixed`, `Hybrid`) | Discrete `phase_id` + `progress` populated | `InterpolatedCurve` continuous transitions |
| Room State Machine (`AUTO`, `PHASE_OVERRIDE`, Anti-Zombie) | Full implementation | `MANUAL_DIM` brightness-lock mode |
| Input Adapters (`single` / `double`) | Full implementation | `hold` / `release` smooth dimming loops |
| Proxy Lights (HomeKit `brightness: 0`, auto-detect, Label) | Full implementation | Multi-bulb virtual group proxy |
| `SceneDriver` + `ParameterDriver` + Calibration Wizard | Full implementation | Batch room calibration |
| `ZigbeeCommandQueue` + `dry_run` + `dev/` + `pytest` | Full implementation | Adaptive backoff on Z2M timeouts |
