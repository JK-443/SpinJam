"""Custom display names: options, the service, and a stable selection."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.spinjam.config_flow import SpinJamOptionsFlow
from custom_components.spinjam.const import (
    CONF_BUILTIN_CASTING,
    CONF_DASHBOARD_PATH,
    CONF_DISPLAY_NAMES,
    CONF_DISPLAYS,
    CONF_FALLBACK_PROVIDERS,
    CONF_FRAME_ART_MODE,
    CONF_HD_ARTWORK,
    CONF_LYRIC_NUDGE_MS,
    CONF_LYRIC_OFFSET_MS,
    CONF_LYRICS_ENABLED,
    CONF_POWER_OFF_DISPLAY_ON_STOP,
    CONF_PREFETCH,
    CONF_RECAST_INTERVAL,
    CONF_RECAST_WHILE_PLAYING,
    CONF_SCALE_LYRICS,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    CONF_TIZEN_APP_ID,
    CONF_VIEW_PATH,
    DOMAIN,
)

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry


def _entry(**overrides):
    data = {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: ["media_player.example_speaker"],
        CONF_DISPLAYS: [],
        CONF_LYRICS_ENABLED: False,
        CONF_HD_ARTWORK: False,
        CONF_PREFETCH: False,
        CONF_SYNC_OFFSET_MS: 0,
        CONF_RECAST_WHILE_PLAYING: False,
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        title="SpinJam",
        unique_id=overrides.get("unique_id", f"{DOMAIN}_display_names"),
    )


def _cast(hass: HomeAssistant, unique_id: str, *, name: str, object_id: str):
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "media_player",
        "cast",
        unique_id,
        suggested_object_id=object_id,
        original_name=name,
    )
    hass.states.async_set(entry.entity_id, "off", {"friendly_name": name})
    return entry


def _frame(hass: HomeAssistant):
    """Samsung player whose registry name should beat the app model string."""
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame",
        suggested_object_id="example_frame",
        original_name="Kitchen TV",
    )
    hass.states.async_set(
        entry.entity_id,
        "on",
        {"friendly_name": "Model Label"},
    )
    return entry


def _settings_input() -> dict:
    return {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: ["media_player.example_speaker"],
        CONF_DISPLAYS: [],
        CONF_LYRICS_ENABLED: False,
        CONF_SYNC_OFFSET_MS: 0,
        CONF_LYRIC_OFFSET_MS: 0,
        CONF_FALLBACK_PROVIDERS: ["lyricsovh"],
        CONF_BUILTIN_CASTING: True,
        CONF_DASHBOARD_PATH: "spinjam-tv",
        CONF_VIEW_PATH: "now",
        CONF_RECAST_WHILE_PLAYING: False,
        CONF_RECAST_INTERVAL: 45,
        CONF_POWER_OFF_DISPLAY_ON_STOP: False,
        CONF_HD_ARTWORK: False,
        CONF_PREFETCH: False,
        CONF_LYRIC_NUDGE_MS: 250,
        CONF_SCALE_LYRICS: False,
        CONF_TIZEN_APP_ID: "",
        CONF_FRAME_ART_MODE: False,
    }


def _schema_keys(schema) -> set[str]:
    keys: set[str] = set()
    for key in schema.schema:
        name = getattr(key, "schema", key)
        keys.add(str(name))
    return keys


@pytest.mark.asyncio
async def test_registry_name_override_and_selection_by_id(hass: HomeAssistant) -> None:
    screen = _cast(hass, "example_screen", name="Example Screen", object_id="example_screen")
    frame = _frame(hass)
    entry = _entry(unique_id=f"{DOMAIN}_rename_display")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]

    await hass.services.async_call(
        DOMAIN,
        "register_display",
        {
            "device_id": "example-duid",
            "name": "MODEL-X",
            "media_player": frame.entity_id,
        },
        blocking=True,
    )
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert "Kitchen TV" in state.attributes.get("options", [])
    assert "MODEL-X" not in state.attributes.get("options", [])
    assert "Model Label" not in state.attributes.get("options", [])

    await coordinator.display_select.async_select_option(frame.entity_id)
    await hass.async_block_till_done()
    assert coordinator.selected_display == frame.entity_id

    await hass.services.async_call(
        DOMAIN,
        "set_display_name",
        {"display": "example-duid", "name": "Den Screen"},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Den Screen"
    assert state.attributes.get("display_entity_id") == frame.entity_id
    assert screen.entity_id != frame.entity_id
    assert hass.data[DOMAIN][entry.entry_id] is coordinator
    assert entry.options[CONF_DISPLAY_NAMES]["example-duid"] == "Den Screen"

    await coordinator.display_select.async_select_option(frame.entity_id)
    await hass.async_block_till_done()
    assert coordinator.selected_display == frame.entity_id

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_display_name",
            {"name": "Kitchen TV"},
            blocking=True,
        )

    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] == FlowResultType.MENU
    assert "rename_displays" in menu["menu_options"]
    form = await hass.config_entries.options.async_configure(
        menu["flow_id"],
        {"next_step_id": "rename_displays"},
    )
    assert form["type"] == FlowResultType.FORM
    assert form["step_id"] == "rename_displays"
    assert "example-duid" in form["description_placeholders"]["displays"]
    assert "Den Screen" in form["description_placeholders"]["displays"]
    keys = _schema_keys(form["data_schema"])
    assert "example-duid" in keys
    assert screen.entity_id in keys

    import voluptuous_serialize
    from homeassistant.helpers import config_validation as cv

    converted = voluptuous_serialize.convert(
        form["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert isinstance(converted, list)
    assert converted

    saved = await hass.config_entries.options.async_configure(
        form["flow_id"],
        {"example-duid": "Kitchen TV", screen.entity_id: "Booth Screen"},
    )
    assert saved["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_DISPLAY_NAMES]["example-duid"] == "Kitchen TV"
    assert entry.options[CONF_DISPLAY_NAMES][screen.entity_id] == "Booth Screen"
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Kitchen TV"
    assert state.attributes.get("display_entity_id") == frame.entity_id
    assert "Booth Screen" in state.attributes.get("options", [])
    assert hass.data[DOMAIN][entry.entry_id] is coordinator

    flow = SpinJamOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id
    flow._config_entry = entry  # noqa: SLF001
    preserved = await flow.async_step_settings(_settings_input())
    assert preserved["type"] == FlowResultType.CREATE_ENTRY
    assert preserved["data"][CONF_DISPLAY_NAMES]["example-duid"] == "Kitchen TV"
    assert preserved["data"][CONF_SOURCE_PLAYERS] == ["media_player.example_speaker"]

    await hass.services.async_call(
        DOMAIN,
        "set_display_name",
        {"entity_id": frame.entity_id, "name": ""},
        blocking=True,
    )
    await hass.async_block_till_done()
    names = entry.options.get(CONF_DISPLAY_NAMES) or {}
    assert "example-duid" not in names
    assert frame.entity_id not in names
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Kitchen TV"
    assert state.attributes.get("display_entity_id") == frame.entity_id

    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_wake_display",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            "start",
            {"display": frame.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert coordinator.selected_display == frame.entity_id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
