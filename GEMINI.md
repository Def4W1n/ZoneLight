# GEMINI.md — ZoneLight Agent Entry-Point Instructions

This file is the primary entry-point for AI coding agents working on **ZoneLight** (`custom_components/zonelight`).

---

## 1. Mandatory Startup Read
At the start of **every** chat or session, silently read these files before planning or editing any code:
1. `GEMINI.md` (this file)
2. `ARCHITECTURE.md` — 4-layer blueprint, data contracts, Zigbee anti-congestion, and extensibility rules
3. `AGENT_RULES.md` — Strict architectural guardrails and HA 2025/2026 coding standards
4. `RECENT_COMMITS.md` (if present — local auto-generated history of the last 20 commits)
5. `TODO.md` — Active milestones and v0.2 roadmap

---

## 2. Branching & Versioning Workflow (`AwesomeVersion` / HACS)
- **`dev` branch:** Active development and beta prereleases tagged `vX.Y.Z-beta.N` (marked as `--prerelease` automatically by `.github/workflows/release.yml`).
- **`main` branch:** Production releases tagged `vX.Y.Z` (or hotfixes `vX.Y.Z.1`).
- **Version Sync Rule:** `custom_components/zonelight/manifest.json` (`"version"`) and `pyproject.toml` (`version`) MUST always share the exact same version string (enforced in CI).

---

## 3. Testing & Verification Discipline
- During active coding, run targeted tests quickly with `.venv/bin/pytest -k "<pattern>"`.
- Before **every commit**, run the full test suite (`.venv/bin/pytest -v`) and ensure 100% pass with zero regressions.
- Never assume physical Zigbee hardware is connected; use `pytest-homeassistant-custom-component`, `dry_run`, and the isolated Podman dev stack.

---

## 4. Documentation Sync
- Update `ARCHITECTURE.md` whenever internal interfaces, layer contracts, or configuration schemas change.
- Update `TODO.md` when milestones are completed or new roadmap items are added.

---

## 5. Strict Environment Isolation Guardrail (CRITICAL)
This host runs another Home Assistant integration project (`ha-smart-zone-heating`) on port `8123` with container `ha-smart-zone-test`.

- **ZoneLight Containers:** `ha-zonelight-test` and `mosquitto-zonelight-test` on isolated Podman bridge network `zonelight-test-net` (never `--network=host`).
- **ZoneLight Ports:**
  - Home Assistant UI: `http://127.0.0.1:8124` (`127.0.0.1:8124:8123`)
  - Mosquitto MQTT broker: `127.0.0.1:1884` (`127.0.0.1:1884:1883`)
- **FORBIDDEN:** **NEVER** touch, stop, restart, inspect, exec into, or modify container `ha-smart-zone-test` or anything bound to port `8123`.
