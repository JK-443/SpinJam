"""Display options for ``select.spinjam_display``.

Options come from the entity registry (Cast ``media_player`` entries), from
Tizen app heartbeats, and from displays saved in options. Names are resolved
per entity. Nothing here walks every state in Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .const import DISPLAY_HEARTBEAT_TTL_SEC, DISPLAY_OFFLINE_GRACE_SEC
from .source import _fallback_source_label, build_display_choices

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

TIZEN_TARGET_PREFIX = "tizen:"
OFFLINE_MARK = " (offline)"
MEDIA_PLAYER_DOMAIN = "media_player"
_UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})


def is_native_display_target(target: str | None) -> bool:
    """True for a Tizen app that has no linked media player."""
    return bool(target) and str(target).startswith(TIZEN_TARGET_PREFIX)


def looks_like_entity_id(value: str | None) -> bool:
    """True for ``domain.object_id`` strings, not friendly names."""
    if not value or is_native_display_target(value):
        return False
    text = value.strip()
    if " " in text or "." not in text:
        return False
    domain, _, object_id = text.partition(".")
    return bool(domain) and bool(object_id) and domain.replace("_", "").isalnum()


def heartbeat_target(device_id: str, media_player: str | None) -> str:
    """Entity id when the app linked one, otherwise a stable synthetic target."""
    if media_player and looks_like_entity_id(media_player):
        return media_player
    return f"{TIZEN_TARGET_PREFIX}{device_id}"


def _clean_text(value: object, limit: int = 128) -> str:
    text = str(value or "").replace("\x00", "").strip()
    if any(char in text for char in "\n\r"):
        return ""
    return text[:limit]


def parse_display_announcement(data: Mapping[str, Any] | None) -> tuple[str, str, str | None] | None:
    """Return ``(device_id, name, media_player)`` from a service call or event."""
    if not data:
        return None
    device_id = _clean_text(data.get("device_id") or data.get("id"))
    if not device_id:
        return None
    name = _clean_text(data.get("name") or data.get("friendly_name"))
    raw_media = data.get("media_player")
    if raw_media in (None, ""):
        raw_media = data.get("entity_id") or data.get("display")
    media = _clean_text(raw_media) if raw_media else ""
    media_player = media if looks_like_entity_id(media) else None
    return device_id, name, media_player


@dataclass(frozen=True)
class DisplayHeartbeat:
    """One native-app registration, with the last time it checked in."""

    device_id: str
    name: str
    media_player: str | None
    last_seen: float

    def target(self) -> str:
        return heartbeat_target(self.device_id, self.media_player)

    def fresh(self, now: float, ttl: float = DISPLAY_HEARTBEAT_TTL_SEC) -> bool:
        return (now - self.last_seen) < ttl


class DisplayHeartbeatBook:
    """Last-seen map for Tizen displays. Times are ``time.monotonic`` seconds."""

    def __init__(self) -> None:
        self._items: dict[str, DisplayHeartbeat] = {}

    def note(
        self,
        device_id: str,
        name: str | None,
        media_player: str | None,
        now: float,
    ) -> None:
        device_id = _clean_text(device_id)
        if not device_id:
            return
        media = _clean_text(media_player) if media_player else ""
        linked = media if looks_like_entity_id(media) else None
        self._items[device_id] = DisplayHeartbeat(
            device_id=device_id,
            name=_clean_text(name),
            media_player=linked,
            last_seen=now,
        )

    def items(self) -> list[DisplayHeartbeat]:
        return list(self._items.values())

    def prune(self, now: float, current_target: str | None) -> None:
        """Drop heartbeats that are stale, keeping the current one through grace."""
        stale: list[str] = []
        for device_id, beat in self._items.items():
            age = now - beat.last_seen
            limit = DISPLAY_HEARTBEAT_TTL_SEC
            if beat.target() == current_target:
                limit += DISPLAY_OFFLINE_GRACE_SEC
            if age >= limit:
                stale.append(device_id)
        for device_id in stale:
            del self._items[device_id]

    def next_delay(self, now: float, current_target: str | None) -> float | None:
        """Seconds until the next heartbeat should expire or leave grace."""
        delays: list[float] = []
        horizon = DISPLAY_HEARTBEAT_TTL_SEC + DISPLAY_OFFLINE_GRACE_SEC
        for beat in self._items.values():
            age = now - beat.last_seen
            if age < DISPLAY_HEARTBEAT_TTL_SEC:
                delays.append(DISPLAY_HEARTBEAT_TTL_SEC - age)
            if beat.target() == current_target and age < horizon:
                delays.append(horizon - age)
        remaining = [delay for delay in delays if delay > 0]
        if not remaining:
            return None
        return max(0.05, min(remaining))


@dataclass(frozen=True)
class DisplayCandidate:
    """One display before friendly-name de-duplication."""

    target: str
    name: str | None = None
    area: str | None = None
    # None: no state yet (still listed). False: unavailable / unknown.
    available: bool | None = None
    source: str = "configured"  # cast, tizen, configured
    extra_aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class DisplayOption:
    """One select option. ``target`` is the entity id or ``tizen:`` id."""

    label: str
    target: str
    aliases: tuple[str, ...]
    available: bool | None = None
    source: str = "configured"


def _merge_pair(left: DisplayCandidate, right: DisplayCandidate) -> DisplayCandidate:
    available = left.available
    if right.available is True:
        available = True
    elif available is None:
        available = right.available
    source = "configured" if "configured" in (left.source, right.source) else left.source
    aliases = tuple(dict.fromkeys((*left.extra_aliases, *right.extra_aliases)))
    return DisplayCandidate(
        target=left.target,
        name=left.name or right.name,
        area=left.area or right.area,
        available=available,
        source=source,
        extra_aliases=aliases,
    )


def merge_candidates(candidates: Sequence[DisplayCandidate]) -> list[DisplayCandidate]:
    """De-duplicate by target. Configured entries stay even if Cast is offline."""
    order: list[str] = []
    merged: dict[str, DisplayCandidate] = {}
    for cand in candidates:
        if not cand.target:
            continue
        current = merged.get(cand.target)
        if current is None:
            merged[cand.target] = cand
            order.append(cand.target)
            continue
        merged[cand.target] = _merge_pair(current, cand)
    return [merged[key] for key in order]


def _keep_unavailable(
    cand: DisplayCandidate,
    *,
    current_target: str | None,
    now: float,
    offline_since: Mapping[str, float],
    grace_seconds: float,
) -> bool:
    if cand.available is not False:
        return True
    if cand.source == "configured":
        return True
    since = offline_since.get(cand.target, now)
    return cand.target == current_target and (now - since) < grace_seconds


def _option_aliases(cand: DisplayCandidate, label: str, plain: str) -> tuple[str, ...]:
    values: list[str] = [label, plain, cand.target, *cand.extra_aliases]
    if cand.name:
        values.append(cand.name)
        if cand.area:
            values.append(f"{cand.name} ({cand.area})")
        values.append(f"{cand.name} ({cand.target})")
    if "." in cand.target and not is_native_display_target(cand.target):
        values.append(_fallback_source_label(cand.target))
    unique: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = (value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        unique.append(text)
    return tuple(unique)


def assemble_display_options(
    candidates: Sequence[DisplayCandidate],
    *,
    current_target: str | None,
    now: float,
    offline_since: Mapping[str, float],
    grace_seconds: float = DISPLAY_OFFLINE_GRACE_SEC,
    include_unavailable: bool = False,
) -> tuple[list[DisplayOption], dict[str, float]]:
    """Friendly options, hiding unavailable auto displays outside the grace window.

    The returned clock maps a target to the monotonic time it became unavailable.
    The current selection stays through ``grace_seconds`` so a brief dropout does
    not jump the select to another display.
    """
    merged = merge_candidates(candidates)
    updated = dict(offline_since)
    present = {cand.target for cand in merged}
    for cand in merged:
        if cand.available is False:
            updated.setdefault(cand.target, now)
        else:
            updated.pop(cand.target, None)
    for key in list(updated):
        if key in present:
            continue
        since = updated.get(key, now)
        if key != current_target or (now - since) >= grace_seconds:
            updated.pop(key, None)

    if include_unavailable:
        visible = list(merged)
    else:
        visible = [
            cand
            for cand in merged
            if _keep_unavailable(
                cand,
                current_target=current_target,
                now=now,
                offline_since=updated,
                grace_seconds=grace_seconds,
            )
        ]
    choices = build_display_choices([(cand.target, cand.name, cand.area) for cand in visible])
    options: list[DisplayOption] = []
    for cand, choice in zip(visible, choices, strict=True):
        plain = choice.label
        label = plain
        if cand.available is False and not plain.endswith(OFFLINE_MARK):
            label = f"{plain}{OFFLINE_MARK}"
        options.append(
            DisplayOption(
                label=label,
                target=cand.target,
                aliases=_option_aliases(cand, label, plain),
                available=cand.available,
                source=cand.source,
            )
        )
    return options, updated


def match_option(options: Sequence[DisplayOption], value: str | None) -> str | None:
    """Map a friendly name, old option string, or entity id to a target."""
    text = (value or "").strip()
    if not text:
        return None
    for option in options:
        if text == option.label or text == option.target or text in option.aliases:
            return option.target
    if text.endswith(OFFLINE_MARK):
        return match_option(options, text[: -len(OFFLINE_MARK)])
    return None


def _registry_entries(hass: HomeAssistant) -> list[Any]:
    from homeassistant.helpers import entity_registry as er

    entities = er.async_get(hass).entities
    values = getattr(entities, "values", None)
    if callable(values):
        return list(values())
    return list(entities)


def cast_media_player_entries(hass: HomeAssistant) -> list[Any]:
    """Enabled Cast media players from the entity registry, not from all states."""
    from .cast_entities import PLATFORM_CAST

    found = []
    for entry in _registry_entries(hass):
        if getattr(entry, "disabled_by", None) is not None:
            continue
        domain = getattr(entry, "domain", None) or ""
        if not domain and getattr(entry, "entity_id", "").startswith(f"{MEDIA_PLAYER_DOMAIN}."):
            domain = MEDIA_PLAYER_DOMAIN
        if domain != MEDIA_PLAYER_DOMAIN:
            continue
        if getattr(entry, "platform", None) != PLATFORM_CAST:
            continue
        found.append(entry)
    found.sort(key=lambda entry: entry.entity_id)
    return found


def _area_name(hass: HomeAssistant, area_id: str | None) -> str | None:
    if not area_id:
        return None
    from homeassistant.helpers import area_registry as ar

    area = ar.async_get(hass).async_get_area(area_id)
    if area is None or not area.name:
        return None
    return str(area.name)


def _state_friendly_name(hass: HomeAssistant, entity_id: str) -> str | None:
    state = hass.states.get(entity_id)
    if state is None:
        return None
    name = state.attributes.get("friendly_name") or state.name
    if not name or str(name) == entity_id:
        return None
    return str(name)


def entity_availability(hass: HomeAssistant | None, entity_id: str) -> bool | None:
    """True, False, or None when that one entity has no state yet."""
    if hass is None or is_native_display_target(entity_id):
        return None
    state = hass.states.get(entity_id)
    if state is None:
        return None
    if state.state in _UNAVAILABLE_STATES:
        return False
    return True


def _registry_display_name(entry: Any) -> str | None:
    for value in (getattr(entry, "name", None), getattr(entry, "original_name", None)):
        if value and str(value).strip():
            return str(value).strip()
    return None


def describe_entity(hass: HomeAssistant | None, entity_id: str) -> tuple[str | None, str | None]:
    """Registry name, then original name, then that entity's friendly_name."""
    if hass is None:
        return None, None
    from homeassistant.helpers import entity_registry as er

    entry = er.async_get(hass).async_get(entity_id)
    name = _registry_display_name(entry) if entry is not None else None
    area = _area_name(hass, getattr(entry, "area_id", None)) if entry is not None else None
    if not name:
        name = _state_friendly_name(hass, entity_id)
    return name, area


def cast_candidates(hass: HomeAssistant | None) -> list[DisplayCandidate]:
    if hass is None:
        return []
    rows: list[DisplayCandidate] = []
    for entry in cast_media_player_entries(hass):
        name = _registry_display_name(entry) or _state_friendly_name(hass, entry.entity_id)
        area = _area_name(hass, getattr(entry, "area_id", None))
        aliases: list[str] = []
        original = getattr(entry, "original_name", None)
        custom = getattr(entry, "name", None)
        if original:
            aliases.append(str(original))
        if custom:
            aliases.append(str(custom))
        rows.append(
            DisplayCandidate(
                target=entry.entity_id,
                name=name,
                area=area,
                available=entity_availability(hass, entry.entity_id),
                source="cast",
                extra_aliases=tuple(aliases),
            )
        )
    return rows


def configured_candidates(
    hass: HomeAssistant | None, entity_ids: Sequence[str]
) -> list[DisplayCandidate]:
    rows: list[DisplayCandidate] = []
    seen: set[str] = set()
    for entity_id in entity_ids:
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        name, area = describe_entity(hass, entity_id) if hass is not None else (None, None)
        rows.append(
            DisplayCandidate(
                target=entity_id,
                name=name,
                area=area,
                available=entity_availability(hass, entity_id),
                source="configured",
            )
        )
    return rows


def heartbeat_candidates(
    heartbeats: Sequence[DisplayHeartbeat],
    *,
    now: float,
    current_target: str | None,
) -> list[DisplayCandidate]:
    """Fresh app heartbeats, plus the current one while it is inside grace."""
    rows: list[DisplayCandidate] = []
    horizon = DISPLAY_HEARTBEAT_TTL_SEC + DISPLAY_OFFLINE_GRACE_SEC
    for beat in heartbeats:
        age = now - beat.last_seen
        fresh = age < DISPLAY_HEARTBEAT_TTL_SEC
        target = beat.target()
        if not fresh and not (target == current_target and age < horizon):
            continue
        name = beat.name.strip() or "SpinJam TV"
        rows.append(
            DisplayCandidate(
                target=target,
                name=name,
                area=None,
                available=True if fresh else False,
                source="tizen",
                extra_aliases=(beat.device_id, beat.name) if beat.name else (beat.device_id,),
            )
        )
    return rows


def collect_candidates(
    hass: HomeAssistant | None,
    configured: Sequence[str],
    heartbeats: Sequence[DisplayHeartbeat],
    *,
    now: float,
    current_target: str | None,
) -> list[DisplayCandidate]:
    """Cast registry rows, then app heartbeats, then configured extras."""
    return [
        *cast_candidates(hass),
        *heartbeat_candidates(heartbeats, now=now, current_target=current_target),
        *configured_candidates(hass, configured),
    ]


def known_target_ids(
    hass: HomeAssistant | None,
    configured: Sequence[str],
    heartbeats: Sequence[DisplayHeartbeat],
    *,
    now: float,
    current_target: str | None,
    extra: Sequence[str] = (),
) -> list[str]:
    """Every target a service may address, including a Cast device that is offline."""
    ordered: list[str] = []
    seen: set[str] = set()

    def add(target: str | None) -> None:
        if target and target not in seen:
            seen.add(target)
            ordered.append(target)

    if hass is not None:
        for entry in cast_media_player_entries(hass):
            add(entry.entity_id)
    for beat in heartbeats:
        age = now - beat.last_seen
        if beat.fresh(now) or beat.target() == current_target:
            add(beat.target())
        elif age < DISPLAY_HEARTBEAT_TTL_SEC + DISPLAY_OFFLINE_GRACE_SEC:
            add(beat.target())
    for entity_id in configured:
        add(entity_id)
    for target in extra:
        add(target)
    return ordered


def retain_current_candidate(
    candidates: list[DisplayCandidate],
    remembered: Mapping[str, DisplayCandidate],
    *,
    current_target: str | None,
    now: float,
    offline_since: Mapping[str, float],
    grace_seconds: float = DISPLAY_OFFLINE_GRACE_SEC,
) -> list[DisplayCandidate]:
    """Keep a just-removed current display in the list until grace expires."""
    if not current_target or any(cand.target == current_target for cand in candidates):
        return candidates
    previous = remembered.get(current_target)
    if previous is None:
        return candidates
    since = offline_since.get(current_target)
    if since is not None and (now - since) >= grace_seconds:
        return candidates
    return [*candidates, replace(previous, available=False)]
