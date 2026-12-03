"""Home Assistant tests for automatic display options."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.spinjam.const import (
    CONF_DISPLAYS,
    CONF_HD_ARTWORK,
    CONF_LYRICS_ENABLED,
    CONF_PREFETCH,
    CONF_RECAST_WHILE_PLAYING,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    DISPLAY_OFFLINE_GRACE_SEC,
    DOMAIN,
    EVENT_SPINJAM_DISPLAY_HEARTBEAT,
)
from custom_components.spinjam.display_catalog import DisplayHeartbeat

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache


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
        unique_id=overrides.get("unique_id", f"{DOMAIN}_auto_display"),
    )


def _cast(
    hass: HomeAssistant,
    unique_id: str,
    *,
    name: str,
    object_id: str | None = None,
    area_id: str | None = None,
    state: str = "off",
):
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "media_player",
        "cast",
        unique_id,
        suggested_object_id=object_id or unique_id,
        original_name=name,
    )
    if area_id:
        registry.async_update_entity(entry.entity_id, area_id=area_id)
        entry = registry.async_get(entry.entity_id)
    hass.states.async_set(entry.entity_id, state, {"friendly_name": "State Name"})
    return entry


@pytest.mark.asyncio
async def test_cast_registry_entries_become_options(hass: HomeAssistant) -> None:
    screen = _cast(hass, "example_screen", name="Example Screen", object_id="example_screen")
    speaker = er.async_get(hass).async_get_or_create(
        "media_player",
        "demo",
        "example_speaker",
        suggested_object_id="example_speaker",
        original_name="Example Speaker",
    )
    hass.states.async_set(speaker.entity_id, "playing", {"friendly_name": "Example Speaker"})
    entry = _entry(unique_id=f"{DOMAIN}_cast_auto")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Screen"
    assert state.attributes.get("display_entity_id") == screen.entity_id
    assert state.attributes.get("options") == ["Example Screen"]
    assert screen.entity_id not in state.attributes.get("options", [])

    coordinator = hass.data[DOMAIN][entry.entry_id]
    with patch.object(
        hass.states.__class__,
        "async_all",
        side_effect=AssertionError("display options must not scan every state"),
    ):
        coordinator.display_select.refresh_options()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Screen"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_duplicate_names_and_configured_extra(hass: HomeAssistant) -> None:
    areas = ar.async_get(hass)
    lounge = areas.async_create("Example Lounge")
    den = areas.async_create("Example Den")
    first = _cast(
        hass,
        "example_screen_a",
        name="Example Screen",
        object_id="example_screen_a",
        area_id=lounge.id,
    )
    second = _cast(
        hass,
        "example_screen_b",
        name="Example Screen",
        object_id="example_screen_b",
        area_id=den.id,
    )
    entry = _entry(
        unique_id=f"{DOMAIN}_cast_extra",
        **{CONF_DISPLAYS: ["media_player.example_panel", first.entity_id]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("select.spinjam_display")
    assert state is not None
    options = set(state.attributes.get("options", []))
    assert options == {
        "Example Screen (Example Lounge)",
        "Example Screen (Example Den)",
        "Example Panel",
    }
    assert first.entity_id not in options
    assert second.entity_id not in options

    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.display_select.async_select_option("Example Panel")
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Panel"
    assert state.attributes.get("display_entity_id") == "media_player.example_panel"

    await coordinator.display_select.async_select_option(second.entity_id)
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.attributes.get("display_entity_id") == second.entity_id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_unavailable_cast_hides_and_grace_keeps_the_current_choice(
    hass: HomeAssistant,
) -> None:
    keep = _cast(hass, "example_keep", name="Example Keep", object_id="example_keep")
    other = _cast(hass, "example_other", name="Example Other", object_id="example_other")
    mock_restore_cache(
        hass,
        [
            State(
                "select.spinjam_display",
                keep.entity_id,
                {"display_entity_id": keep.entity_id},
            )
        ],
    )
    entry = _entry(unique_id=f"{DOMAIN}_cast_grace")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(other.entity_id, "unavailable", {"friendly_name": "Example Other"})
    await hass.async_block_till_done()
    hidden = hass.states.get("select.spinjam_display")
    assert hidden is not None
    assert "Example Other" not in hidden.attributes.get("options", [])
    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.display_select.async_select_option("Example Other")
    await hass.async_block_till_done()
    chosen = hass.states.get("select.spinjam_display")
    assert chosen is not None
    assert chosen.attributes.get("display_entity_id") == other.entity_id
    await coordinator.display_select.async_select_option(keep.entity_id)
    await hass.async_block_till_done()
    hass.states.async_set(other.entity_id, "off", {"friendly_name": "Example Other"})
    await hass.async_block_till_done()

    hass.states.async_set(keep.entity_id, "unavailable", {"friendly_name": "Example Keep"})
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Keep (offline)"
    assert state.attributes.get("display_entity_id") == keep.entity_id
    assert "Example Other" in state.attributes.get("options", [])

    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.display_select._offline_since[keep.entity_id] = (  # noqa: SLF001
        time.monotonic() - DISPLAY_OFFLINE_GRACE_SEC - 1
    )
    coordinator.display_select.refresh_options()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert "Example Keep (offline)" not in (state.attributes.get("options") or [])
    assert "Example Keep" not in (state.attributes.get("options") or [])
    assert state.attributes.get("display_entity_id") == other.entity_id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_registry_add_and_remove_refresh_cast_options(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_cast_registry")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("select.spinjam_display").attributes.get("options") == []

    added = _cast(hass, "example_added", name="Example Added", object_id="example_added")
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.attributes.get("options") == ["Example Added"]
    assert state.state == "Example Added"

    removed = _cast(hass, "example_removed", name="Example Removed", object_id="example_removed")
    await hass.async_block_till_done()
    er.async_get(hass).async_remove(removed.entity_id)
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.attributes.get("options") == ["Example Added"]
    assert state.attributes.get("display_entity_id") == added.entity_id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_register_display_service_event_and_start_names(hass: HomeAssistant) -> None:
    screen = _cast(hass, "example_tv", name="Wall Screen", object_id="example_tv")
    entry = _entry(unique_id=f"{DOMAIN}_heartbeat")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN,
        "register_display",
        {"device_id": "example-display-1", "name": "Example Panel"},
        blocking=True,
    )
    hass.bus.async_fire(
        EVENT_SPINJAM_DISPLAY_HEARTBEAT,
        {
            "device_id": "example-display-2",
            "friendly_name": "Example Booth",
            "media_player": "media_player.example_linked",
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert set(state.attributes.get("options", [])) == {
        "Wall Screen",
        "Example Panel",
        "Example Booth",
    }
    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.display_select.async_select_option("Example Panel")
    await hass.async_block_till_done()
    assert coordinator.selected_display == "tizen:example-display-1"

    beat = coordinator._display_heartbeats._items["example-display-2"]  # noqa: SLF001
    coordinator._display_heartbeats._items["example-display-2"] = DisplayHeartbeat(  # noqa: SLF001
        beat.device_id,
        beat.name,
        beat.media_player,
        time.monotonic() - 1000,
    )
    coordinator.display_select.refresh_options()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert "Example Booth" not in state.attributes.get("options", [])
    assert state.state == "Example Panel"

    await coordinator.display_select.async_select_option("Example Tv")
    await hass.async_block_till_done()
    assert coordinator.selected_display == screen.entity_id

    with (
        patch(
            "custom_components.spinjam.coordinator.async_wake_display",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_show_now_playing",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_wait_for_lovelace_app",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            "start",
            {"display": "Wall Screen"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert coordinator.selected_display == screen.entity_id
        await hass.services.async_call(
            DOMAIN,
            "start",
            {"display": screen.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert coordinator.selected_display == screen.entity_id
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "start",
                {"display": "media_player.not_a_display"},
                blocking=True,
            )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
