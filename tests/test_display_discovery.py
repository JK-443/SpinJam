"""Automatic display options: Cast discovery, native registration, grace."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.spinjam.const import (
    CONF_BUILTIN_CASTING,
    CONF_DISPLAYS,
    CONF_HD_ARTWORK,
    CONF_LYRICS_ENABLED,
    CONF_PREFETCH,
    CONF_RECAST_WHILE_PLAYING,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    DISPLAY_HEARTBEAT_STALE_SEC,
    DISPLAY_OFFLINE_GRACE_SEC,
    DOMAIN,
    NATIVE_DISPLAY_PREFIX,
)
from custom_components.spinjam.displays import DisplayCatalog

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache


def _entry(**overrides) -> MockConfigEntry:
    data = {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: ["media_player.example_source"],
        CONF_DISPLAYS: [],
        CONF_LYRICS_ENABLED: False,
        CONF_HD_ARTWORK: False,
        CONF_PREFETCH: False,
        CONF_SYNC_OFFSET_MS: 0,
        CONF_RECAST_WHILE_PLAYING: False,
        CONF_BUILTIN_CASTING: False,
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        title=data[CONF_NAME],
        unique_id=overrides.get("unique_id", f"{DOMAIN}_discovery"),
    )


def _add_player(
    hass: HomeAssistant,
    *,
    platform: str,
    unique_id: str,
    object_id: str,
    name: str | None = None,
    original_name: str | None = None,
    state: str = "off",
    area_id: str | None = None,
    disabled: bool = False,
) -> str:
    registry = er.async_get(hass)
    kwargs = {}
    if original_name is not None:
        kwargs["original_name"] = original_name
    if disabled:
        kwargs["disabled_by"] = er.RegistryEntryDisabler.USER
    entry = registry.async_get_or_create(
        "media_player",
        platform,
        unique_id,
        suggested_object_id=object_id,
        **kwargs,
    )
    if name is not None:
        registry.async_update_entity(entry.entity_id, name=name)
    if area_id is not None:
        registry.async_update_entity(entry.entity_id, area_id=area_id)
    if name or original_name:
        friendly = name or original_name
        hass.states.async_set(entry.entity_id, state, {"friendly_name": friendly})
    else:
        hass.states.async_set(entry.entity_id, state)
    return entry.entity_id


async def _setup(hass: HomeAssistant, entry: MockConfigEntry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


def _options(hass: HomeAssistant) -> set[str]:
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    return set(state.attributes.get("options") or [])


@pytest.mark.asyncio
async def test_cast_discovery_friendly_names_and_manual_extras(
    hass: HomeAssistant,
) -> None:
    areas = ar.async_get(hass)
    zone_a = areas.async_create("Zone A")
    zone_b = areas.async_create("Zone B")
    first = _add_player(
        hass,
        platform="cast",
        unique_id="cast_a",
        object_id="example_tv",
        original_name="Example Display",
        area_id=zone_a.id,
    )
    second = _add_player(
        hass,
        platform="cast",
        unique_id="cast_b",
        object_id="example_tv_2",
        original_name="Example Display",
        area_id=zone_b.id,
    )
    disabled = _add_player(
        hass,
        platform="cast",
        unique_id="cast_off",
        object_id="example_tv_3",
        original_name="Hidden Display",
        disabled=True,
    )
    speaker = _add_player(
        hass,
        platform="sonos",
        unique_id="speaker_a",
        object_id="example_speaker",
        original_name="Example Speaker",
    )
    entry = _entry(
        unique_id=f"{DOMAIN}_discover",
        **{CONF_DISPLAYS: ["media_player.example_extra"]},
    )
    coordinator = await _setup(hass, entry)

    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert _options(hass) == {
        "Example Extra",
        "Example Display (Zone A)",
        "Example Display (Zone B)",
    }
    assert "Hidden Display" not in _options(hass)
    assert "Example Speaker" not in _options(hass)
    assert disabled not in (state.attributes.get("options") or [])
    assert speaker not in (state.attributes.get("options") or [])
    assert state.state == "Example Extra"
    assert state.attributes.get("display_entity_id") == "media_player.example_extra"
    assert first in coordinator.display_catalog.known_ids()
    assert second in coordinator.display_catalog.known_ids()

    def _boom(*_args, **_kwargs):
        raise AssertionError("states.async_all must not be used")

    with patch.object(hass.states.__class__, "async_all", _boom):
        coordinator.display_catalog.choice_rows()
        coordinator.display_catalog.known_ids()

    added = _add_player(
        hass,
        platform="cast",
        unique_id="cast_c",
        object_id="example_tv_4",
        original_name="Example Four",
    )
    await hass.async_block_till_done()
    assert "Example Four" in _options(hass)

    er.async_get(hass).async_remove(added)
    await hass.async_block_till_done()
    assert "Example Four" not in _options(hass)

    light = er.async_get(hass).async_get_or_create(
        "light", "example", "lamp", suggested_object_id="example_lamp"
    )
    await hass.async_block_till_done()
    assert light.entity_id not in _options(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_friendly_name_prefers_registry_name(
    hass: HomeAssistant,
) -> None:
    entity_id = _add_player(
        hass,
        platform="cast",
        unique_id="named",
        object_id="example_tv",
        name="Registry Name",
        original_name="Original Name",
    )
    hass.states.async_set(entity_id, "on", {"friendly_name": "State Name"})
    entry = _entry(unique_id=f"{DOMAIN}_names")
    coordinator = await _setup(hass, entry)
    assert hass.states.get("select.spinjam_display").state == "Registry Name"  # type: ignore[union-attr]

    er.async_get(hass).async_update_entity(entity_id, name=None)
    coordinator.display_catalog.refresh()
    await hass.async_block_till_done()
    assert hass.states.get("select.spinjam_display").state == "Original Name"  # type: ignore[union-attr]

    er.async_get(hass).async_update_entity(
        entity_id, name=None, original_name=None
    )
    hass.states.async_set(entity_id, "on", {"friendly_name": "State Name"})
    await hass.async_block_till_done()
    assert hass.states.get("select.spinjam_display").state == "State Name"  # type: ignore[union-attr]

    await coordinator.display_select.async_select_option(entity_id)
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "State Name"
    assert state.attributes.get("display_entity_id") == entity_id
    assert entity_id not in set(state.attributes.get("options") or [])

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_unavailable_grace_keeps_then_drops_selection(
    hass: HomeAssistant,
) -> None:
    first = _add_player(
        hass,
        platform="cast",
        unique_id="cast_a",
        object_id="example_tv",
        original_name="Example One",
    )
    second = _add_player(
        hass,
        platform="cast",
        unique_id="cast_b",
        object_id="example_tv_2",
        original_name="Example Two",
    )
    entry = _entry(unique_id=f"{DOMAIN}_grace")
    coordinator = await _setup(hass, entry)
    await coordinator.display_select.async_select_option(first)
    await hass.async_block_till_done()

    hass.states.async_set(second, STATE_UNAVAILABLE, {"friendly_name": "Example Two"})
    await hass.async_block_till_done()
    assert "Example Two" not in _options(hass)
    assert hass.states.get("select.spinjam_display").state == "Example One"  # type: ignore[union-attr]

    hass.states.async_set(first, STATE_UNAVAILABLE, {"friendly_name": "Example One"})
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example One"
    assert state.attributes.get("display_entity_id") == first
    assert state.attributes.get("display_available") is False
    assert "Example One" in _options(hass)

    hass.states.async_set(second, "off", {"friendly_name": "Example Two"})
    await hass.async_block_till_done()
    catalog: DisplayCatalog = coordinator.display_catalog
    catalog._offline_since[first] = time.monotonic() - DISPLAY_OFFLINE_GRACE_SEC - 1
    catalog.refresh()
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert "Example One" not in _options(hass)
    assert state.state == "Example Two"
    assert state.attributes.get("display_entity_id") == second

    hass.states.async_set(first, "off", {"friendly_name": "Example One"})
    await hass.async_block_till_done()
    assert "Example One" in _options(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_native_registration_heartbeat_and_association(
    hass: HomeAssistant,
) -> None:
    panel = _add_player(
        hass,
        platform="samsungtv",
        unique_id="panel_a",
        object_id="example_panel",
        original_name="Example Panel",
    )
    cast = _add_player(
        hass,
        platform="cast",
        unique_id="cast_a",
        object_id="example_tv",
        original_name="Example Cast",
    )
    entry = _entry(unique_id=f"{DOMAIN}_native")
    coordinator = await _setup(hass, entry)

    await hass.services.async_call(
        DOMAIN,
        "register_display",
        {"device_id": "example.tv/1", "name": "Example Panel"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "register_display")
    # Name matches the Samsung entity, so the app does not add a second option.
    assert _options(hass) == {"Example Panel", "Example Cast"}
    await coordinator.display_select.async_select_option("Example Panel")
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.attributes.get("display_entity_id") == panel

    hass.states.async_set(cast, STATE_UNAVAILABLE, {"friendly_name": "Example Cast"})
    await hass.async_block_till_done()
    assert "Example Cast" not in _options(hass)
    await hass.services.async_call(
        DOMAIN,
        "register_display",
        {
            "device_id": "example-tv-2",
            "name": "Heartbeat",
            "media_player": cast,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "Example Cast" in _options(hass)

    reg = coordinator.display_catalog._registrations["example-tv-2"]
    reg.last_seen = time.monotonic() - DISPLAY_HEARTBEAT_STALE_SEC - 1
    coordinator.display_catalog.refresh()
    await hass.async_block_till_done()
    # Not the current selection, so a stale heartbeat hides it at once.
    assert "Example Cast" not in _options(hass)

    await hass.services.async_call(
        DOMAIN,
        "register_display",
        {"device_id": "example-app", "name": "Example App"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "Example App" in _options(hass)
    await coordinator.display_select.async_select_option("Example App")
    await hass.async_block_till_done()
    selected = coordinator.selected_display
    assert selected is not None
    assert selected.startswith(NATIVE_DISPLAY_PREFIX)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "register_display",
            {"device_id": "///", "name": "Nope"},
            blocking=True,
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_back_compat_entity_id_and_legacy_option(
    hass: HomeAssistant,
) -> None:
    mock_restore_cache(
        hass,
        [
            State(
                "select.spinjam_display",
                "media_player.example_tv_2",
                {"display_entity_id": "media_player.example_tv_2"},
            )
        ],
    )
    entry = _entry(
        unique_id=f"{DOMAIN}_compat",
        **{
            CONF_DISPLAYS: [
                "media_player.example_tv",
                "media_player.example_tv_2",
            ]
        },
    )
    coordinator = await _setup(hass, entry)
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Tv 2"
    assert state.attributes.get("display_entity_id") == "media_player.example_tv_2"
    assert "media_player.example_tv" not in _options(hass)
    assert _options(hass) == {"Example Tv", "Example Tv 2"}

    await coordinator.display_select.async_select_option("media_player.example_tv")
    await hass.async_block_till_done()
    state = hass.states.get("select.spinjam_display")
    assert state is not None
    assert state.state == "Example Tv"
    assert state.attributes.get("display_entity_id") == "media_player.example_tv"

    await coordinator.display_select.async_select_option("Example Tv 2")
    await hass.async_block_till_done()
    assert coordinator.selected_display == "media_player.example_tv_2"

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
    ):
        with pytest.raises(ServiceValidationError):
            await coordinator.async_start("media_player.not_a_display")
        discovered = _add_player(
            hass,
            platform="cast",
            unique_id="cast_extra",
            object_id="example_tv_4",
            original_name="Example Four",
        )
        await hass.async_block_till_done()
        target = await coordinator.async_start(discovered)
    assert target == discovered
    assert coordinator.selected_display == discovered

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_websocket_register_display(hass: HomeAssistant) -> None:
    from homeassistant.components import websocket_api

    entry = _entry(unique_id=f"{DOMAIN}_ws")
    await _setup(hass, entry)
    handler, _schema = hass.data[websocket_api.DOMAIN]["spinjam/register_display"]

    class _Connection:
        def __init__(self) -> None:
            self.result: dict | None = None
            self.error: tuple | None = None

        def send_result(self, _msg_id: int, result: dict) -> None:
            self.result = result

        def send_error(self, _msg_id: int, code: str, message: str) -> None:
            self.error = (code, message)

    connection = _Connection()
    handler(
        hass,
        connection,
        {
            "id": 7,
            "type": "spinjam/register_display",
            "device_id": "example-tv-1",
            "name": "Example Panel",
        },
    )
    await hass.async_block_till_done()
    assert connection.error is None
    assert connection.result is not None
    assert connection.result["display_id"] == f"{NATIVE_DISPLAY_PREFIX}example-tv-1"
    assert "Example Panel" in _options(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
