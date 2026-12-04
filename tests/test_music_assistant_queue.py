"""Music Assistant queue lookup is limited to Music Assistant players."""

from __future__ import annotations

from collections.abc import Iterator
import logging

import pytest

from custom_components.spinjam.next_track import (
    async_resolve_next_track,
    clear_music_assistant_queue_cache,
    devices_share_hardware,
)

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry
from pytest_homeassistant_custom_component.common import MockConfigEntry


def _entry(hass: HomeAssistant, domain: str, unique_id: str) -> MockConfigEntry:
    entry = MockConfigEntry(domain=domain, unique_id=unique_id, title="Example")
    entry.add_to_hass(hass)
    return entry


def _player(
    hass: HomeAssistant,
    *,
    platform: str,
    unique_id: str,
    object_id: str,
    device_id: str | None = None,
) -> str:
    entry = er.async_get(hass).async_get_or_create(
        "media_player",
        platform,
        unique_id,
        suggested_object_id=object_id,
        device_id=device_id,
        original_name="Example Player",
    )
    hass.states.async_set(
        entry.entity_id,
        "playing",
        {
            "media_title": "Example Song",
            "media_artist": "Example Artist",
            "friendly_name": "Example Player",
        },
    )
    return entry.entity_id


def _register_queue(hass: HomeAssistant, calls: list[str], *, fail: bool = False) -> None:
    async def _handler(call):  # noqa: ANN001
        calls.append(call.data["entity_id"])
        if fail:
            raise HomeAssistantError("missing or not currently available")
        return {
            "current_index": 0,
            "items": [
                {"name": "Example Song", "artist": "Example Artist"},
                {
                    "name": "Example Next",
                    "artist": "Example Artist",
                    "album": {"name": "Example Album"},
                },
            ]
        }

    hass.services.async_register(
        "music_assistant",
        "get_queue",
        _handler,
        supports_response=SupportsResponse.ONLY,
    )


@pytest.fixture(autouse=True)
def _clear_queue_cache() -> Iterator[None]:
    clear_music_assistant_queue_cache()
    yield
    clear_music_assistant_queue_cache()


def test_devices_share_hardware_by_identifier_or_connection() -> None:
    speaker = DeviceEntry(
        identifiers={("demo", "example-speaker")},
        connections={("mac", "aa:bb:cc:dd:ee:10")},
    )
    by_connection = DeviceEntry(
        identifiers={("music_assistant", "example-queue")},
        connections={("mac", "aa:bb:cc:dd:ee:10")},
    )
    by_identifier = DeviceEntry(
        identifiers={("demo", "example-speaker"), ("music_assistant", "other")},
    )
    unrelated = DeviceEntry(identifiers={("demo", "example-other")})
    child = DeviceEntry(
        identifiers={("music_assistant", "example-child")},
        via_device_id=speaker.id,
    )
    assert devices_share_hardware(speaker, by_connection)
    assert devices_share_hardware(speaker, by_identifier)
    assert devices_share_hardware(speaker, child)
    assert not devices_share_hardware(speaker, unrelated)


@pytest.mark.asyncio
async def test_native_player_without_music_assistant_skips_get_queue(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    speaker_entry = _entry(hass, "demo", "example-speaker")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=speaker_entry.entry_id,
        identifiers={("demo", "example-speaker")},
        name="Example Speaker",
    )
    entity_id = _player(
        hass,
        platform="demo",
        unique_id="example_speaker",
        object_id="example_speaker",
        device_id=device.id,
    )

    with caplog.at_level(logging.DEBUG):
        assert await async_resolve_next_track(hass, entity_id) is None
        assert await async_resolve_next_track(hass, entity_id) is None

    assert calls == []
    warnings = [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name.startswith("custom_components.spinjam")
    ]
    assert warnings == []
    debug = [record for record in caplog.records if "get_queue" in record.getMessage()]
    assert len(debug) == 1


@pytest.mark.asyncio
async def test_shared_device_uses_the_music_assistant_player(hass: HomeAssistant) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    speaker_entry = _entry(hass, "demo", "example-speaker")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=speaker_entry.entry_id,
        identifiers={("demo", "example-speaker")},
        name="Example Speaker",
    )
    source = _player(
        hass,
        platform="demo",
        unique_id="example_speaker",
        object_id="example_speaker",
        device_id=device.id,
    )
    queue = _player(
        hass,
        platform="music_assistant",
        unique_id="example_speaker_queue",
        object_id="example_speaker_queue",
        device_id=device.id,
    )

    nxt = await async_resolve_next_track(hass, source)
    assert nxt is not None
    assert nxt.title == "Example Next"
    assert nxt.source == "music_assistant"
    assert calls == [queue]


@pytest.mark.asyncio
async def test_linked_device_uses_the_music_assistant_player(hass: HomeAssistant) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    speaker_entry = _entry(hass, "demo", "example-speaker")
    ma_entry = _entry(hass, "music_assistant", "example-queue")
    registry = dr.async_get(hass)
    speaker = registry.async_get_or_create(
        config_entry_id=speaker_entry.entry_id,
        identifiers={("demo", "example-speaker")},
        name="Example Speaker",
    )
    queue_device = registry.async_get_or_create(
        config_entry_id=ma_entry.entry_id,
        identifiers={("music_assistant", "example-queue")},
        via_device=("demo", "example-speaker"),
        name="Example Queue",
    )
    assert queue_device.via_device_id == speaker.id
    source = _player(
        hass,
        platform="demo",
        unique_id="example_speaker",
        object_id="example_speaker",
        device_id=speaker.id,
    )
    queue = _player(
        hass,
        platform="music_assistant",
        unique_id="example_queue",
        object_id="example_queue",
        device_id=queue_device.id,
    )

    nxt = await async_resolve_next_track(hass, source)
    assert nxt is not None and nxt.title == "Example Next"
    assert calls == [queue]


@pytest.mark.asyncio
async def test_matching_connection_finds_the_music_assistant_player(
    hass: HomeAssistant,
) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    registry = dr.async_get(hass)
    speaker = DeviceEntry(
        identifiers={("demo", "example-speaker")},
        connections={("mac", "aa:bb:cc:dd:ee:10")},
        name="Example Speaker",
    )
    queue_device = DeviceEntry(
        identifiers={("music_assistant", "example-queue")},
        connections={("mac", "aa:bb:cc:dd:ee:10")},
        name="Example Queue",
    )
    registry.devices[speaker.id] = speaker
    registry.devices[queue_device.id] = queue_device
    source = _player(
        hass,
        platform="demo",
        unique_id="example_speaker",
        object_id="example_speaker",
        device_id=speaker.id,
    )
    queue = _player(
        hass,
        platform="music_assistant",
        unique_id="example_queue",
        object_id="example_queue",
        device_id=queue_device.id,
    )

    nxt = await async_resolve_next_track(hass, source)
    assert nxt is not None and nxt.title == "Example Next"
    assert calls == [queue]


@pytest.mark.asyncio
async def test_music_assistant_player_is_queried_directly(hass: HomeAssistant) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    entity_id = _player(
        hass,
        platform="music_assistant",
        unique_id="example_player",
        object_id="example_player",
    )

    nxt = await async_resolve_next_track(hass, entity_id)
    assert nxt is not None and nxt.title == "Example Next"
    assert calls == [entity_id]


@pytest.mark.asyncio
async def test_queue_failure_is_not_repeated(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    calls: list[str] = []
    _register_queue(hass, calls, fail=True)
    entity_id = _player(
        hass,
        platform="music_assistant",
        unique_id="example_player",
        object_id="example_player",
    )

    with caplog.at_level(logging.DEBUG):
        assert await async_resolve_next_track(hass, entity_id) is None
        assert await async_resolve_next_track(hass, entity_id) is None

    assert calls == [entity_id]
    logged = [record for record in caplog.records if "get_queue" in record.getMessage()]
    assert len(logged) == 1
    assert all(record.levelno < logging.WARNING for record in logged)


@pytest.mark.asyncio
async def test_next_track_attributes_skip_the_queue(hass: HomeAssistant) -> None:
    calls: list[str] = []
    _register_queue(hass, calls)
    entity_id = _player(
        hass,
        platform="demo",
        unique_id="example_speaker",
        object_id="example_speaker",
    )
    hass.states.async_set(
        entity_id,
        "playing",
        {
            "media_title": "Example Song",
            "media_artist": "Example Artist",
            "media_next_title": "Example Next",
            "media_next_artist": "Example Artist",
        },
    )

    nxt = await async_resolve_next_track(hass, entity_id)
    assert nxt is not None and nxt.title == "Example Next"
    assert nxt.source == "attributes"
    assert calls == []
