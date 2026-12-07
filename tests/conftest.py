"""Shared pytest fixtures for ZoneLight tests."""

from __future__ import annotations

from typing import Any

import pytest

from homeassistant.core import HomeAssistant, ServiceCall


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Enable custom integrations in Home Assistant for every test."""
    del enable_custom_integrations


@pytest.fixture
def capture_service_calls(hass: HomeAssistant) -> dict[str, list[dict[str, Any]]]:
    """Register mock light & mqtt services and capture all outgoing calls."""
    captured: dict[str, list[dict[str, Any]]] = {
        "light.turn_on": [],
        "light.turn_off": [],
        "mqtt.publish": [],
        "scene.turn_on": [],
    }

    async def _record(key: str, call: ServiceCall) -> None:
        captured[key].append(dict(call.data))

    for domain, service in (
        ("light", "turn_on"),
        ("light", "turn_off"),
        ("mqtt", "publish"),
        ("scene", "turn_on"),
    ):
        key = f"{domain}.{service}"

        async def _handler(call: ServiceCall, _k: str = key) -> None:
            await _record(_k, call)

        hass.services.async_register(domain, service, _handler)

    return captured
