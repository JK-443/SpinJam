"""Now-playing lyric attributes stay within the recorder limit."""

from __future__ import annotations

import pytest

from custom_components.spinjam.const import (
    ATTR_LYRIC_LINES,
    CONF_DISPLAYS,
    CONF_HD_ARTWORK,
    CONF_LYRICS_ENABLED,
    CONF_PREFETCH,
    CONF_RECAST_WHILE_PLAYING,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    DOMAIN,
    LYRIC_LINES_MAX_BYTES,
)
from custom_components.spinjam.lyrics import lyric_lines_byte_size
from custom_components.spinjam.media_player import SpinJamMediaPlayer

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.recorder.db_schema import (
    MAX_STATE_ATTRS_BYTES,
    StateAttributes,
)
from homeassistant.const import CONF_NAME, EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, State
from pytest_homeassistant_custom_component.common import MockConfigEntry


def test_lyric_lines_are_excluded_from_the_recorder() -> None:
    assert ATTR_LYRIC_LINES in SpinJamMediaPlayer._unrecorded_attributes
    huge = [
        {
            "t": index,
            "text": "line " * 40,
            "words": [{"t": index, "text": "word "}],
        }
        for index in range(400)
    ]
    assert lyric_lines_byte_size(huge) > MAX_STATE_ATTRS_BYTES

    state = State(
        "media_player.spinjam_now_playing",
        "playing",
        {
            ATTR_LYRIC_LINES: huge,
            "media_title": "Example Song",
            "media_artist": "Example Artist",
            "friendly_name": "SpinJam Now Playing",
        },
        state_info={
            "unrecorded_attributes": SpinJamMediaPlayer._unrecorded_attributes,
        },
    )
    event = Event(
        EVENT_STATE_CHANGED,
        {"entity_id": state.entity_id, "old_state": None, "new_state": state},
    )
    stored = StateAttributes.shared_attrs_bytes_from_event(event, None)
    assert len(stored) <= MAX_STATE_ATTRS_BYTES
    assert b"lyric_lines" not in stored
    assert b"Example Song" in stored


@pytest.mark.asyncio
async def test_now_playing_state_marks_lyric_lines_unrecorded(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="SpinJam",
        data={
            CONF_NAME: "SpinJam",
            CONF_SOURCE_PLAYERS: ["media_player.example_speaker"],
            CONF_DISPLAYS: ["media_player.example_display"],
            CONF_LYRICS_ENABLED: True,
            CONF_SYNC_OFFSET_MS: 0,
            CONF_RECAST_WHILE_PLAYING: False,
            CONF_HD_ARTWORK: False,
            CONF_PREFETCH: False,
        },
        unique_id=f"{DOMAIN}_lyric_attrs",
        version=4,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.spinjam_now_playing")
    assert state is not None
    assert state.state_info is not None
    assert ATTR_LYRIC_LINES in state.state_info["unrecorded_attributes"]
    assert lyric_lines_byte_size([]) == 2
    assert LYRIC_LINES_MAX_BYTES < MAX_STATE_ATTRS_BYTES

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
