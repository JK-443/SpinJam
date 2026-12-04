"""Resolve the upcoming track from source-player attributes or Music Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

_LOGGER = logging.getLogger(__name__)

_MA_DOMAIN = "music_assistant"
_MA_SERVICE = "get_queue"
_PLAYER_DOMAIN = "media_player"
# How long a miss or a failed queue call stays quiet.
_QUEUE_RETRY_SEC = 120.0

# Attribute names seen on Music Assistant / generic media players.
_TITLE_KEYS = (
    "media_next_title",
    "next_media_title",
    "next_track_title",
    "queue_next_title",
    "next_title",
)
_ARTIST_KEYS = (
    "media_next_artist",
    "next_media_artist",
    "next_track_artist",
    "queue_next_artist",
    "next_artist",
)
_ALBUM_KEYS = (
    "media_next_album",
    "next_media_album_name",
    "next_track_album",
    "queue_next_album",
    "next_album",
)
_DURATION_KEYS = (
    "media_next_duration",
    "next_media_duration",
    "next_track_duration",
    "queue_next_duration",
)
_ART_KEYS = (
    "media_next_entity_picture",
    "next_entity_picture",
    "queue_next_entity_picture",
)


@dataclass(frozen=True)
class NextTrackInfo:
    artist: str | None
    title: str | None
    album: str | None = None
    duration: float | None = None
    art_url: str | None = None
    source: str = "attributes"


def _first_str(attrs: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = attrs.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _first_float(attrs: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = attrs.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def next_from_attributes(attrs: dict[str, Any]) -> NextTrackInfo | None:
    """Pick next-item metadata from player state attributes when present."""
    # Nested dict forms used by some queues.
    for nest_key in ("next_track", "queue_next", "media_next", "next_item"):
        nested = attrs.get(nest_key)
        if isinstance(nested, dict):
            title = (
                nested.get("media_title")
                or nested.get("title")
                or nested.get("name")
            )
            artist = (
                nested.get("media_artist")
                or nested.get("artist")
                or nested.get("artists")
            )
            if isinstance(artist, list):
                artist = ", ".join(str(a) for a in artist if a)
            album = nested.get("media_album_name") or nested.get("album")
            if title or artist:
                duration = nested.get("media_duration") or nested.get("duration")
                try:
                    duration_f = float(duration) if duration is not None else None
                except (TypeError, ValueError):
                    duration_f = None
                art = nested.get("entity_picture") or nested.get("image_url")
                return NextTrackInfo(
                    artist=str(artist).strip() if artist else None,
                    title=str(title).strip() if title else None,
                    album=str(album).strip() if album else None,
                    duration=duration_f,
                    art_url=str(art) if art else None,
                    source="attributes",
                )

    title = _first_str(attrs, _TITLE_KEYS)
    artist = _first_str(attrs, _ARTIST_KEYS)
    if not title and not artist:
        return None
    return NextTrackInfo(
        artist=artist,
        title=title,
        album=_first_str(attrs, _ALBUM_KEYS),
        duration=_first_float(attrs, _DURATION_KEYS),
        art_url=_first_str(attrs, _ART_KEYS),
        source="attributes",
    )


def _parse_ma_queue_payload(payload: Any) -> NextTrackInfo | None:
    """Extract the upcoming item from a Music Assistant get_queue result."""
    if payload is None:
        return None
    data = payload
    if isinstance(payload, dict) and "queue" in payload:
        data = payload["queue"]
    items = None
    current_index = None
    if isinstance(data, dict):
        items = (
            data.get("items")
            or data.get("queue_items")
            or data.get("tracks")
            or data.get("media_items")
        )
        current_index = data.get("current_index", data.get("current_item_id"))
        current = data.get("current_item") or data.get("current")
        nxt = data.get("next_item") or data.get("next")
        if isinstance(nxt, dict):
            return _item_dict_to_next(nxt, source="music_assistant")
        if isinstance(current, dict) and isinstance(items, list):
            # Prefer explicit next; else item after current.
            pass
    if isinstance(data, list):
        items = data
    if not isinstance(items, list) or not items:
        return None

    start = 0
    if isinstance(current_index, int) and current_index >= 0:
        start = current_index + 1
    for item in items[start:]:
        if not isinstance(item, dict):
            continue
        info = _item_dict_to_next(item, source="music_assistant")
        if info is not None:
            return info
    return None


def _item_dict_to_next(item: dict[str, Any], *, source: str) -> NextTrackInfo | None:
    media = item.get("media_item") if isinstance(item.get("media_item"), dict) else item
    title = media.get("name") or media.get("title") or media.get("media_title")
    artist = media.get("artist") or media.get("artists") or media.get("media_artist")
    if isinstance(artist, list):
        artist = ", ".join(
            (a.get("name") if isinstance(a, dict) else str(a)) for a in artist if a
        )
    elif isinstance(artist, dict):
        artist = artist.get("name")
    album = media.get("album")
    if isinstance(album, dict):
        album = album.get("name")
    album = album or media.get("media_album_name")
    duration = media.get("duration") or media.get("media_duration")
    try:
        duration_f = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_f = None
    image = media.get("image") or media.get("entity_picture")
    if isinstance(image, dict):
        image = image.get("path") or image.get("url")
    if not title and not artist:
        return None
    return NextTrackInfo(
        artist=str(artist).strip() if artist else None,
        title=str(title).strip() if title else None,
        album=str(album).strip() if album else None,
        duration=duration_f,
        art_url=str(image) if image else None,
        source=source,
    )


@dataclass
class _QueueCacheEntry:
    ma_entity_id: str | None
    expires: float
    retry_at: float = 0.0
    logged: bool = False


_queue_cache: dict[str, _QueueCacheEntry] = {}


def clear_music_assistant_queue_cache() -> None:
    """Drop remembered queue lookups. Tests use this."""
    _queue_cache.clear()


def devices_share_hardware(left: Any, right: Any) -> bool:
    """True when two device-registry entries are one physical player.

    A shared device id, a via-device link, or any overlapping identifier or
    connection counts. Nothing here is specific to one speaker brand.
    """
    if left is None or right is None:
        return False
    if getattr(left, "id", None) and left.id == right.id:
        return True
    left_via = getattr(left, "via_device_id", None)
    right_via = getattr(right, "via_device_id", None)
    if left_via and left_via == getattr(right, "id", None):
        return True
    if right_via and right_via == getattr(left, "id", None):
        return True
    left_ids = set(getattr(left, "identifiers", ()) or ())
    right_ids = set(getattr(right, "identifiers", ()) or ())
    if left_ids and right_ids and (left_ids & right_ids):
        return True
    left_connections = set(getattr(left, "connections", ()) or ())
    right_connections = set(getattr(right, "connections", ()) or ())
    return bool(
        left_connections and right_connections and (left_connections & right_connections)
    )


def _music_assistant_players(ent_reg: er.EntityRegistry) -> list[er.RegistryEntry]:
    found: list[er.RegistryEntry] = []
    for entry in ent_reg.entities.values():
        if entry.disabled_by is not None:
            continue
        if entry.domain != _PLAYER_DOMAIN or entry.platform != _MA_DOMAIN:
            continue
        found.append(entry)
    found.sort(key=lambda entry: entry.entity_id)
    return found


def music_assistant_queue_entity(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the Music Assistant media player to ask for this player's queue.

    The entity itself is used when its registry platform is Music Assistant.
    Otherwise the Music Assistant player that shares a device, identifier, or
    connection is used. ``None`` means the queue must not be queried.
    """
    ent_reg = er.async_get(hass)
    source = ent_reg.async_get(entity_id)
    if source is None or source.disabled_by is not None:
        return None
    if source.domain == _PLAYER_DOMAIN and source.platform == _MA_DOMAIN:
        return source.entity_id

    dev_reg = dr.async_get(hass)
    source_device = (
        dev_reg.async_get(source.device_id) if source.device_id else None
    )
    players = _music_assistant_players(ent_reg)
    if source_device is None:
        return None

    same_device: list[str] = []
    linked: list[str] = []
    for player in players:
        if not player.device_id:
            continue
        if player.device_id == source_device.id:
            same_device.append(player.entity_id)
            continue
        other = dev_reg.async_get(player.device_id)
        if devices_share_hardware(source_device, other):
            linked.append(player.entity_id)
    if same_device:
        return same_device[0]
    if linked:
        return linked[0]
    return None


def _remember_queue(
    entity_id: str,
    ma_entity_id: str | None,
    *,
    failed: bool,
    log: str | None = None,
) -> None:
    now = time.monotonic()
    entry = _queue_cache.get(entity_id)
    if entry is None or entry.ma_entity_id != ma_entity_id:
        entry = _QueueCacheEntry(
            ma_entity_id=ma_entity_id,
            expires=now + _QUEUE_RETRY_SEC,
        )
        _queue_cache[entity_id] = entry
    entry.ma_entity_id = ma_entity_id
    entry.expires = now + _QUEUE_RETRY_SEC
    if failed:
        if not entry.logged and log:
            _LOGGER.debug(log)
            entry.logged = True
        entry.retry_at = now + _QUEUE_RETRY_SEC
    else:
        entry.retry_at = 0.0
        entry.logged = False


async def async_resolve_next_track(
    hass: HomeAssistant, entity_id: str
) -> NextTrackInfo | None:
    """Resolve next track from attributes, then Music Assistant get_queue if present."""
    state = hass.states.get(entity_id)
    if state is not None:
        from_attrs = next_from_attributes(dict(state.attributes))
        if from_attrs is not None:
            return from_attrs

    if not hass.services.has_service(_MA_DOMAIN, _MA_SERVICE):
        return None

    now = time.monotonic()
    cached = _queue_cache.get(entity_id)
    if cached is not None and now < cached.expires:
        queue_entity = cached.ma_entity_id
        if queue_entity is None or now < cached.retry_at:
            return None
    else:
        queue_entity = music_assistant_queue_entity(hass, entity_id)
        if queue_entity is None:
            _remember_queue(
                entity_id,
                None,
                failed=True,
                log=(
                    "Skipping music_assistant.get_queue for %s; no Music Assistant"
                    " player is registered for that device" % entity_id
                ),
            )
            return None
        _remember_queue(entity_id, queue_entity, failed=False)

    try:
        result = await hass.services.async_call(
            _MA_DOMAIN,
            _MA_SERVICE,
            {"entity_id": queue_entity},
            blocking=True,
            return_response=True,
        )
    except (HomeAssistantError, TypeError, ValueError) as err:
        _remember_queue(
            entity_id,
            queue_entity,
            failed=True,
            log=f"music_assistant.get_queue unavailable for {queue_entity}: {err}",
        )
        return None
    except Exception as err:  # noqa: BLE001
        _remember_queue(
            entity_id,
            queue_entity,
            failed=True,
            log=f"music_assistant.get_queue failed for {queue_entity}: {err}",
        )
        return None

    _remember_queue(entity_id, queue_entity, failed=False)
    # HA return_response may nest under entity_id.
    if isinstance(result, dict) and queue_entity in result:
        return _parse_ma_queue_payload(result[queue_entity])
    return _parse_ma_queue_payload(result)
