"""Unified SpinJam now-playing media player."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_ACTIVE_SOURCE,
    ATTR_SELECTED_SOURCE,
    ATTR_ALBUM_LOCK,
    ATTR_ARTWORK_HD,
    ATTR_ARTWORK_NEXT,
    ATTR_ARTWORK_SOURCE,
    ATTR_DISPLAYS,
    ATTR_LYRIC_CURRENT,
    ATTR_LYRIC_LINES,
    ATTR_LYRIC_NEXT,
    ATTR_LYRIC_OFFSET_MS,
    ATTR_LYRICS_DURATION,
    ATTR_LYRICS_DURATION_DELTA,
    ATTR_LYRICS_ENABLED,
    ATTR_LYRICS_SOURCE,
    ATTR_LYRICS_STATUS,
    ATTR_SELECTED_DISPLAY,
    ATTR_SOURCE_KIND,
    ATTR_SYNC_OFFSET_MS,
    DOMAIN,
)
from .coordinator import SpinJamCoordinator
from .source import SOURCE_AUTOMATIC


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SpinJamCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SpinJamMediaPlayer(coordinator, entry)])


class SpinJamMediaPlayer(CoordinatorEntity[SpinJamCoordinator], MediaPlayerEntity):
    """Expose aggregated now-playing as a single media_player."""

    # Full lyric payloads are for the TV and the card. The recorder stores the
    # rest of the now-playing attributes.
    _unrecorded_attributes = frozenset({ATTR_LYRIC_LINES})

    _attr_has_entity_name = True
    _attr_translation_key = "now_playing"
    _attr_name = "Now Playing"
    _attr_icon = "mdi:album"
    _attr_supported_features = MediaPlayerEntityFeature(0)
    _attr_media_content_type = MediaType.MUSIC

    def __init__(self, coordinator: SpinJamCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = "spinjam_now_playing"
        self.entity_id = "media_player.spinjam_now_playing"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": entry.title or "SpinJam",
            "manufacturer": "SpinJam",
            "model": "now-playing",
        }
        self._last_write_fingerprint: tuple[Any, ...] | None = None

    def _write_fingerprint(self) -> tuple[Any, ...]:
        data = self.coordinator.data
        active = data.active
        return (
            self.state,
            None
            if active is None
            else (
                active.entity_id,
                active.title,
                active.artist,
                active.album,
                active.art_url,
                active.duration,
                active.position,
                active.playing,
            ),
            data.lyric_current,
            data.lyric_next,
            None if data.lyric_lines is None else len(data.lyric_lines),
            data.lyrics_status,
            data.lyrics_source,
            data.lyrics_duration,
            data.lyrics_duration_delta,
            data.sync_offset_ms,
            data.lyric_offset_ms,
            data.album_lock,
            data.artwork_hd,
            data.artwork_source,
            data.artwork_next,
            data.lyrics_enabled,
            self.coordinator.tracking_enabled,
            self.coordinator.cast_active,
            self.coordinator.selected_display,
            self.coordinator.selected_source_entity_id,
            # Include position clock only when media_position is present.
            data.position_updated_at if active and active.position is not None else None,
        )

    def _handle_coordinator_update(self) -> None:
        fingerprint = self._write_fingerprint()
        if fingerprint == self._last_write_fingerprint:
            return
        self._last_write_fingerprint = fingerprint
        super()._handle_coordinator_update()

    @property
    def state(self) -> MediaPlayerState:
        active = self.coordinator.data.active
        if active is None:
            return MediaPlayerState.IDLE
        return MediaPlayerState.PLAYING if active.playing else MediaPlayerState.PAUSED

    @property
    def media_title(self) -> str | None:
        active = self.coordinator.data.active
        return active.title if active else None

    @property
    def media_artist(self) -> str | None:
        active = self.coordinator.data.active
        return active.artist if active else None

    @property
    def media_album_name(self) -> str | None:
        active = self.coordinator.data.active
        return active.album if active else None

    @property
    def media_image_url(self) -> str | None:
        active = self.coordinator.data.active
        return active.art_url if active else None

    @property
    def media_duration(self) -> int | None:
        active = self.coordinator.data.active
        if not active or active.duration is None:
            return None
        return int(active.duration)

    @property
    def media_position(self) -> float | None:
        active = self.coordinator.data.active
        if not active or active.position is None:
            return None
        return float(active.position)

    @property
    def media_position_updated_at(self) -> datetime | None:
        return self.coordinator.data.position_updated_at

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        active = data.active
        attrs: dict[str, Any] = {
            ATTR_LYRIC_CURRENT: data.lyric_current,
            ATTR_LYRIC_NEXT: data.lyric_next,
            ATTR_LYRIC_LINES: data.lyric_lines,
            ATTR_LYRICS_STATUS: data.lyrics_status,
            ATTR_LYRICS_SOURCE: data.lyrics_source,
            ATTR_LYRICS_DURATION: data.lyrics_duration,
            ATTR_LYRICS_DURATION_DELTA: data.lyrics_duration_delta,
            ATTR_SYNC_OFFSET_MS: data.sync_offset_ms,
            ATTR_LYRIC_OFFSET_MS: data.lyric_offset_ms,
            ATTR_ALBUM_LOCK: data.album_lock,
            ATTR_DISPLAYS: list(self.coordinator.displays),
            ATTR_SELECTED_DISPLAY: self.coordinator.selected_display,
            ATTR_ARTWORK_HD: data.artwork_hd,
            ATTR_ARTWORK_SOURCE: data.artwork_source,
            ATTR_ARTWORK_NEXT: data.artwork_next,
            ATTR_LYRICS_ENABLED: data.lyrics_enabled,
            ATTR_SELECTED_SOURCE: (
                self.coordinator.selected_source_entity_id or SOURCE_AUTOMATIC
            ),
            ATTR_ACTIVE_SOURCE: active.entity_id if active else None,
            "tracking_enabled": self.coordinator.tracking_enabled,
            "cast_active": self.coordinator.cast_active,
        }
        if active:
            attrs[ATTR_SOURCE_KIND] = active.kind
        return attrs
