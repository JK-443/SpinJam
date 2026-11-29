"""Startup must finish even when a display never answers.

Home Assistant waits for tasks created with ``hass.async_create_task`` before
it leaves the "Wrapping up startup" phase. A Samsung launch or dashboard
write that never returns used to be one of those tasks.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache

from custom_components.spinjam.const import (
    CONF_DASHBOARD_PATH,
    CONF_DISPLAYS,
    CONF_FRAME_ART_MODE,
    CONF_HD_ARTWORK,
    CONF_LYRICS_ENABLED,
    CONF_PREFETCH,
    CONF_RECAST_ON_STARTUP,
    CONF_SOURCE_PLAYERS,
    CONF_TIZEN_APP_ID,
    DOMAIN,
)
from custom_components.spinjam.tizen_display import async_launch_tizen_app

FRAME = "media_player.example_frame"
PLAYER = "media_player.example_player"
APP_ID = "AbCdEfGhIj.Display"


def _entry(**overrides) -> MockConfigEntry:
    data = {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: [PLAYER],
        CONF_DISPLAYS: [FRAME],
        CONF_LYRICS_ENABLED: False,
        CONF_HD_ARTWORK: False,
        CONF_PREFETCH: False,
        CONF_RECAST_ON_STARTUP: True,
        CONF_TIZEN_APP_ID: APP_ID,
        CONF_DASHBOARD_PATH: "spinjam-tv",
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        title="SpinJam",
        unique_id=overrides.get("unique_id", f"{DOMAIN}_startup"),
    )


def _register_frame(hass: HomeAssistant) -> None:
    er.async_get(hass).async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame",
        suggested_object_id="example_frame",
    )


def _pending_spinjam(hass: HomeAssistant) -> list[str]:
    """Tracked tasks whose name belongs to SpinJam. Wrap-up waits on these."""
    pending: list[str] = []
    for task in hass._tasks:  # noqa: SLF001 — startup tracking is the bug
        if task.done():
            continue
        name = task.get_name() if hasattr(task, "get_name") else ""
        if "spinjam" in name.lower():
            pending.append(name)
    return pending


async def _assert_startup_is_idle(hass: HomeAssistant) -> None:
    assert _pending_spinjam(hass) == []
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    assert _pending_spinjam(hass) == []


@pytest.mark.asyncio
async def test_setup_finishes_when_tizen_launch_never_returns(hass: HomeAssistant) -> None:
    """A TV call that never returns must not be a tracked startup task."""
    hass.set_state(CoreState.not_running)
    entry = _entry(unique_id=f"{DOMAIN}_startup_launch")
    entry.add_to_hass(hass)
    _register_frame(hass)
    mock_restore_cache(hass, [State("switch.spinjam_cast", "on")])
    started = asyncio.Event()

    async def _hang(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    with patch(
        "custom_components.spinjam.coordinator.async_launch_tizen_app",
        new=_hang,
    ):
        assert await asyncio.wait_for(
            hass.config_entries.async_setup(entry.entry_id),
            timeout=3,
        )
        await _assert_startup_is_idle(hass)
        assert started.is_set() is False

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(5):
            if started.is_set():
                break
            await asyncio.sleep(0)
        assert started.is_set() is True
        await _assert_startup_is_idle(hass)

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_setup_finishes_when_frame_art_never_returns(hass: HomeAssistant) -> None:
    """Frame Art's TV upload must not be waited on during startup."""
    hass.set_state(CoreState.not_running)
    hass.states.async_set(
        PLAYER,
        "playing",
        {
            "media_title": "Example Track",
            "media_artist": "Example Artist",
            "entity_picture": "https://example.com/cover.jpg",
        },
    )
    entry = _entry(
        unique_id=f"{DOMAIN}_startup_art",
        **{CONF_FRAME_ART_MODE: True},
    )
    entry.add_to_hass(hass)
    _register_frame(hass)
    mock_restore_cache(hass, [State("switch.spinjam_cast", "on")])
    started = asyncio.Event()

    async def _hang(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new=_hang,
        ),
    ):
        assert await asyncio.wait_for(
            hass.config_entries.async_setup(entry.entry_id),
            timeout=3,
        )
        await _assert_startup_is_idle(hass)

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(8):
            if started.is_set():
                break
            await asyncio.sleep(0)
        assert started.is_set() is True
        await _assert_startup_is_idle(hass)

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_setup_finishes_when_dashboard_save_never_returns(
    hass: HomeAssistant,
) -> None:
    """A Lovelace write must not run inside a tracked startup task."""
    hass.set_state(CoreState.not_running)
    entry = _entry(
        unique_id=f"{DOMAIN}_startup_dashboard",
        **{CONF_RECAST_ON_STARTUP: False},
    )
    entry.add_to_hass(hass)
    started = asyncio.Event()

    class _Store:
        def __init__(self) -> None:
            self.config = {
                "views": [
                    {
                        "title": "Controls",
                        "path": "controls",
                        "cards": [
                            {
                                "type": "tile",
                                "entity": "switch.spinjam_cast",
                                "name": "Cast",
                            }
                        ],
                    }
                ]
            }

        async def async_load(self, force: bool = False) -> dict:
            _ = force
            return self.config

        async def async_save(self, config: dict) -> None:
            _ = config
            started.set()
            await asyncio.Event().wait()

    class _Lovelace:
        def __init__(self, dashboards: dict) -> None:
            self.dashboards = dashboards
            self.resources = None

    hass.data["lovelace"] = _Lovelace({"spinjam-tv": _Store()})

    assert await asyncio.wait_for(
        hass.config_entries.async_setup(entry.entry_id),
        timeout=3,
    )
    await _assert_startup_is_idle(hass)
    assert started.is_set() is False

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    for _ in range(5):
        if started.is_set():
            break
        await asyncio.sleep(0)
    assert started.is_set() is True
    await _assert_startup_is_idle(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_play_media_gives_up_when_the_tv_never_answers() -> None:
    hass = MagicMock()
    hass.services.has_service.return_value = True

    async def _hang(*_args, **_kwargs):
        await asyncio.Event().wait()

    hass.services.async_call = _hang
    started = time.monotonic()
    with (
        patch(
            "custom_components.spinjam.tizen_display.TV_SERVICE_TIMEOUT_SEC",
            0.05,
        ),
        patch(
            "custom_components.spinjam.tizen_display.async_wake_display",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        ok = await async_launch_tizen_app(hass, FRAME, APP_ID)
    assert ok is False
    assert time.monotonic() - started < 1
