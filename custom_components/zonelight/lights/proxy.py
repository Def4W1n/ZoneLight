"""Proxy Light capability resolution and HomeKit Label Registry helper."""

from __future__ import annotations

import logging

from homeassistant.components.light import (
    ATTR_SUPPORTED_COLOR_MODES,
    ColorMode,
    filter_supported_color_modes,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, label_registry as lr

from ..const import (
    CAPABILITY_BRIGHTNESS,
    CAPABILITY_COLOR,
    CAPABILITY_COLOR_TEMP,
    CAPABILITY_ONOFF,
)

_LOGGER = logging.getLogger(__name__)


def resolve_proxy_color_modes(
    hass: HomeAssistant,
    physical_entity_id: str,
    capability_override: str | None = None,
) -> set[ColorMode]:
    """Determine a HA-validated ColorMode set to expose on a Proxy Light entity."""
    if capability_override == CAPABILITY_ONOFF:
        return {ColorMode.ONOFF}
    if capability_override == CAPABILITY_BRIGHTNESS:
        return {ColorMode.BRIGHTNESS}
    if capability_override == CAPABILITY_COLOR_TEMP:
        return {ColorMode.COLOR_TEMP}
    if capability_override == CAPABILITY_COLOR:
        return {ColorMode.COLOR_TEMP, ColorMode.HS}

    state = hass.states.get(physical_entity_id)
    if state is None:
        return {ColorMode.COLOR_TEMP}

    raw_modes = state.attributes.get(ATTR_SUPPORTED_COLOR_MODES)
    if not raw_modes:
        return {ColorMode.ONOFF}

    parsed: set[ColorMode] = set()
    for m in raw_modes:
        try:
            mode = ColorMode(str(m))
            if mode != ColorMode.UNKNOWN:
                parsed.add(mode)
        except ValueError:
            continue

    if not parsed:
        return {ColorMode.ONOFF}

    try:
        return filter_supported_color_modes(parsed)
    except ValueError:
        return {ColorMode.ONOFF}


async def async_ensure_homekit_label(
    hass: HomeAssistant,
    proxy_entity_id: str,
    label_name: str,
) -> None:
    """Ensure the configured HA Label exists and is attached to `proxy_entity_id`."""
    clean_name = label_name.strip()
    if not clean_name:
        return

    label_reg = lr.async_get(hass)
    existing_label = label_reg.async_get_label_by_name(clean_name)
    if existing_label is None:
        existing_label = label_reg.async_create(name=clean_name)

    ent_reg = er.async_get(hass)
    ent_entry = ent_reg.async_get(proxy_entity_id)
    if ent_entry is None:
        return

    if existing_label.label_id not in ent_entry.labels:
        new_labels = set(ent_entry.labels) | {existing_label.label_id}
        ent_reg.async_update_entity(proxy_entity_id, labels=new_labels)
        _LOGGER.debug(
            "Applied HomeKit label '%s' (%s) to %s",
            clean_name,
            existing_label.label_id,
            proxy_entity_id,
        )
