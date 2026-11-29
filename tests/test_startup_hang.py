"""Startup must not cast, restore the Cast switch, or write Lovelace.

Home Assistant waits for tasks created with ``hass.async_create_task`` before
it leaves the "Wrapping up startup" phase. These tests keep a television
call and a dashboard save that never return, and still expect setup to finish
with the Cast switch off and nothing written.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME, EVENT_HOMEASSISTANT_STARTED, STATE_ON
from homeassistant.core import CoreState, HomeAssistant, State
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache

from custom_components.spinjam.const import (
    CONF_DASHBOARD_PATH,
    CONF_DISPLAYS,
    CONF_FRAME_ART_MODE,
    CONF_LYRICS_ENABLED,
    CONF_PREFETCH,
    CONF_SOURCE_PLAYERS,
    CONF_TIZEN_APP_ID,
    DOMAIN,
    SERVICE_CREATE_DASHBOARD,
)
from custom_components.spinjam.tizen_display import async_launch_tizen_app

FRAME = "media_player.example_frame"
APP_ID = "AbCdEfGhIj.Display"


def _entry(**overrides) -> MockConfigEntry:
    version = overrides.pop("version", 3)
    unique_id = overrides.pop("unique_id", f"{DOMAIN}_startup")
    data = {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: ["media_player.example_player"],
        CONF_DISPLAYS: [FRAME],
        CONF_LYRICS_ENABLED: False,
        CONF_PREFETCH: False,
        CONF_TIZEN_APP_ID: APP_ID,
        CONF_DASHBOARD_PATH: "spinjam-tv",
        "recast_on_startup": True,
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        title="SpinJam",
        version=version,
        unique_id=unique_id,
    )


def _pending_spinjam(hass: HomeAssistant) -> list[str]:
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


class _Store:
    def __init__(self) -> None:
        self.saves = 0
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
        self.saves += 1
        self.config = config
        await asyncio.Event().wait()


class _Lovelace:
    def __init__(self, dashboards: dict) -> None:
        self.dashboards = dashboards
        self.dashboards_collection = object()
        self.resources = None


@pytest.mark.asyncio
async def test_setup_does_not_cast_or_write_lovelace(hass: HomeAssistant) -> None:
    """A previous Cast-on state and a hung TV must not stall startup."""
    hass.set_state(CoreState.not_running)
    entry = _entry(unique_id=f"{DOMAIN}_startup_quiet")
    entry.add_to_hass(hass)
    mock_restore_cache(hass, [State("switch.spinjam_cast", STATE_ON)])
    store = _Store()
    hass.data["lovelace"] = _Lovelace({"spinjam-tv": store})
    launched = asyncio.Event()

    async def _hang(*_args, **_kwargs):
        launched.set()
        await asyncio.Event().wait()

    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new=_hang,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_show_now_playing",
            new=_hang,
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
        cast_state = hass.states.get("switch.spinjam_cast")
        assert cast_state is not None
        assert cast_state.state == "off"
        assert launched.is_set() is False
        assert store.saves == 0

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(5):
            await asyncio.sleep(0)
        assert launched.is_set() is False
        assert store.saves == 0
        await _assert_startup_is_idle(hass)
        assert entry.version == 4
        assert "recast_on_startup" not in entry.data

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_frame_art_option_does_not_run_during_startup(hass: HomeAssistant) -> None:
    hass.set_state(CoreState.not_running)
    hass.states.async_set(
        "media_player.example_player",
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
    mock_restore_cache(hass, [State("switch.spinjam_cast", STATE_ON)])
    pushed = asyncio.Event()

    async def _hang(*_args, **_kwargs):
        pushed.set()
        await asyncio.Event().wait()

    with patch(
        "custom_components.spinjam.coordinator.async_push_cover",
        new=_hang,
    ):
        assert await asyncio.wait_for(
            hass.config_entries.async_setup(entry.entry_id),
            timeout=3,
        )
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(5):
            await asyncio.sleep(0)
        assert pushed.is_set() is False
        await _assert_startup_is_idle(hass)
        assert hass.states.get("switch.spinjam_cast").state == "off"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    await hass.async_stop()


@pytest.mark.asyncio
async def test_create_dashboard_service_refreshes_on_demand(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_dashboard_manual", version=4)
    entry.add_to_hass(hass)
    saved: list[dict] = []

    class _SavingStore(_Store):
        async def async_save(self, config: dict) -> None:
            self.saves += 1
            self.config = config
            saved.append(config)

    store = _SavingStore()
    hass.data["lovelace"] = _Lovelace({"spinjam-tv": store})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert store.saves == 0

    await hass.services.async_call(
        DOMAIN,
        SERVICE_CREATE_DASHBOARD,
        {},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert store.saves == 1
    entities = []
    for view in saved[0]["views"]:
        for card in view.get("cards") or []:
            entity = card.get("entity")
            if entity:
                entities.append(entity)
    assert "select.spinjam_display" in entities
    assert await hass.config_entries.async_unload(entry.entry_id)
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
