"""Display options for ``select.spinjam_display``.

Options come from three places:

* ``media_player`` entities on the ``cast`` platform (entity registry only)
* Tizen apps that register with ``spinjam/register_display``
* media players saved in the integration options (extras)

Discovery never walks ``hass.states``. Availability of a known entity uses
``states.get`` for that entity id. Registry listeners ignore every domain
other than ``media_player`` and every platform that cannot be a display.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import time

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, callback, valid_entity_id
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .cast_entities import PLATFORM_CAST, PLATFORM_SAMSUNG_TV
from .const import (
    DISPLAY_HEARTBEAT_STALE_SEC,
    DISPLAY_OFFLINE_GRACE_SEC,
    DISPLAY_REGISTRATION_TTL_SEC,
    DOMAIN,
    EVENT_SPINJAM_DISPLAY_REGISTERED,
    NATIVE_DISPLAY_PREFIX,
)

_LOGGER = logging.getLogger(__name__)

try:
    from homeassistant.helpers.entity_registry import EVENT_ENTITY_REGISTRY_UPDATED
except ImportError:  # pragma: no cover - HA has shipped this name for years
    EVENT_ENTITY_REGISTRY_UPDATED = "entity_registry_updated"

_MEDIA_PLAYER = "media_player"
_PLATFORM_TIZEN = "tizen"
# Name matching prefers a television integration, then Cast.
_MATCH_RANK = {
    PLATFORM_SAMSUNG_TV: 0,
    _PLATFORM_TIZEN: 1,
    PLATFORM_CAST: 2,
}
_WATCH_PLATFORMS = frozenset(_MATCH_RANK)


def native_display_id(device_id: str) -> str:
    """Stable select value for a TV that has no media_player yet."""
    return f"{NATIVE_DISPLAY_PREFIX}{device_id}"


def sanitize_device_id(raw: str) -> str:
    """Keep a registration id stable and free of whitespace."""
    cleaned = "".join(ch for ch in str(raw or "").strip() if ch.isalnum() or ch in "_-")
    return cleaned[:80]


def clean_display_name(raw: str) -> str:
    text = " ".join(str(raw or "").split())
    return text[:80]


def clean_media_player(raw: str | None) -> str | None:
    """Accept only a media_player entity id. Anything else is ignored."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if not valid_entity_id(text):
        return None
    if not text.startswith(f"{_MEDIA_PLAYER}."):
        return None
    return text


@dataclass
class _Registration:
    device_id: str
    name: str
    media_player: str | None
    last_seen: float


@dataclass(frozen=True)
class _Candidate:
    display_id: str
    name: str | None
    area: str | None
    available: bool


class DisplayCatalog:
    """Cast entities, native-app registrations, and configured extras."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        configured: Callable[[], list[str]],
        selected: Callable[[], str | None],
        move_selection: Callable[[str], None] | None = None,
    ) -> None:
        self.hass = hass
        self._configured = configured
        self._selected = selected
        self._move_selection = move_selection
        self._registrations: dict[str, _Registration] = {}
        self._held: dict[str, tuple[str | None, float]] = {}
        self._offline_since: dict[str, float] = {}
        self._listeners: list[Callable[[], None]] = []
        self._started = False
        self._unsub_registry: Callable[[], None] | None = None
        self._unsub_states: Callable[[], None] | None = None
        self._watched: set[str] = set()
        self._watched_key: tuple[str, ...] = ()
        self._timers: dict[str, Callable[[], None]] = {}
        self._timer_deadlines: dict[str, float] = {}

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        self._unsub_registry = self.hass.bus.async_listen(
            EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry
        )
        self._resubscribe_states()
        self.choice_rows()

    def async_stop(self) -> None:
        self._started = False
        if self._unsub_registry is not None:
            self._unsub_registry()
            self._unsub_registry = None
        if self._unsub_states is not None:
            self._unsub_states()
            self._unsub_states = None
        for key in list(self._timers):
            self._cancel_timer(key)
        self._watched = set()
        self._watched_key = ()

    def register(
        self,
        device_id: str,
        name: str,
        media_player: str | None = None,
    ) -> dict[str, str | None]:
        """Record a native-app heartbeat. Called on connect and on a timer."""
        cleaned = sanitize_device_id(device_id)
        if not cleaned:
            raise ServiceValidationError(
                "device_id must contain letters, digits, hyphens, or underscores"
            )
        label = clean_display_name(name) or "SpinJam"
        picked = clean_media_player(media_player)
        if media_player and str(media_player).strip() and picked is None:
            _LOGGER.debug(
                "SpinJam ignored a display registration media player that is not a media_player entity id"
            )
        now = time.monotonic()
        current = self._registrations.get(cleaned)
        if current is None:
            current = _Registration(cleaned, label, picked, now)
            self._registrations[cleaned] = current
        else:
            current.name = label
            current.media_player = picked
            current.last_seen = now
        associated = self._association(current)
        native_id = native_display_id(cleaned)
        display_id = associated or native_id
        self._offline_since.pop(display_id, None)
        self._offline_since.pop(native_id, None)
        self._held.pop(display_id, None)
        self._held.pop(native_id, None)
        if (
            associated
            and self._selected() == native_id
            and self._move_selection is not None
        ):
            self._move_selection(associated)
        self.hass.bus.async_fire(
            EVENT_SPINJAM_DISPLAY_REGISTERED,
            {"device_id": cleaned, "display_id": display_id, "name": label},
        )
        self._resubscribe_states()
        self.refresh()
        return {
            "device_id": cleaned,
            "display_id": display_id,
            "name": label,
            "media_player": associated,
        }

    def hold(self, display_id: str, label: str | None) -> None:
        """Keep a restored selection visible until the grace window ends.

        Used when Home Assistant restarts before the TV heartbeat returns,
        and when a stored entity id is briefly missing.
        """
        if not display_id:
            return
        shown = (label or "").strip() or None
        if shown == display_id or (shown and shown.startswith(f"{_MEDIA_PLAYER}.")):
            shown = None
        now = time.monotonic()
        self._held[display_id] = (shown, now)
        self._offline_since.setdefault(display_id, now)

    def acknowledge(self, display_id: str) -> None:
        """Start a fresh grace window the next time this display is offline."""
        if display_id:
            self._offline_since.pop(display_id, None)

    def refresh(self) -> None:
        if self._started:
            self.choice_rows()
        self._notify()

    def choice_rows(self) -> list[tuple[str, str | None, str | None]]:
        """Rows for ``build_display_choices``: id, friendly name, area."""
        now = time.monotonic()
        selected = self._selected()
        rows: list[tuple[str, str | None, str | None]] = []
        for candidate in self._candidates(now):
            if self._include(candidate, selected, now):
                rows.append((candidate.display_id, candidate.name, candidate.area))
        self._sync_timers(now)
        return rows

    def known_ids(self) -> list[str]:
        """Every display start/select may target, including ones hidden as offline."""
        return [candidate.display_id for candidate in self._candidates(time.monotonic())]

    def is_known(self, display_id: str | None) -> bool:
        if not display_id:
            return False
        return display_id in self.known_ids() or self.resolve(display_id) is not None

    def resolve(self, value: str | None) -> str | None:
        """Map an entity id, native id, or device id to the canonical display id."""
        text = str(value or "").strip()
        if not text:
            return None
        known = {candidate.display_id for candidate in self._candidates(time.monotonic())}
        if text in known:
            return text
        device_id = None
        if text.startswith(NATIVE_DISPLAY_PREFIX):
            device_id = text[len(NATIVE_DISPLAY_PREFIX) :]
        elif text in self._registrations:
            device_id = text
        if not device_id or device_id not in self._registrations:
            return None
        reg = self._registrations[device_id]
        if time.monotonic() - reg.last_seen >= DISPLAY_REGISTRATION_TTL_SEC:
            return None
        associated = self._association(reg)
        if associated:
            return associated
        return native_display_id(device_id)

    def is_app_only(self, display_id: str | None) -> bool:
        """True when the selection is a native app with no media_player to launch."""
        return str(display_id or "").startswith(NATIVE_DISPLAY_PREFIX)

    def is_available(self, display_id: str | None) -> bool:
        if not display_id:
            return False
        now = time.monotonic()
        for candidate in self._candidates(now):
            if candidate.display_id == display_id:
                return candidate.available
        return False

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    def _configured_ids(self) -> list[str]:
        raw = self._configured() or []
        ordered: list[str] = []
        for item in raw:
            text = str(item or "").strip()
            if text and text not in ordered:
                ordered.append(text)
        return ordered

    def _domain_entries(self) -> list[er.RegistryEntry]:
        registry = er.async_get(self.hass)
        items = registry.entities
        getter = getattr(items, "get_entries_for_domain", None)
        if callable(getter):
            return list(getter(_MEDIA_PLAYER))
        return [
            entry
            for entry in items.values()
            if getattr(entry, "domain", None) == _MEDIA_PLAYER
        ]

    def _cast_entries(self) -> list[er.RegistryEntry]:
        entries = [
            entry
            for entry in self._domain_entries()
            if entry.platform == PLATFORM_CAST and entry.disabled_by is None
        ]
        entries.sort(key=lambda entry: entry.entity_id)
        return entries

    def _candidates(self, now: float) -> list[_Candidate]:
        fresh_by_entity: dict[str, bool] = {}
        names_by_entity: dict[str, str] = {}
        native_only: list[tuple[_Registration, bool]] = []
        for reg in self._registrations.values():
            age = now - reg.last_seen
            if age >= DISPLAY_REGISTRATION_TTL_SEC:
                continue
            fresh = age < DISPLAY_HEARTBEAT_STALE_SEC
            associated = self._association(reg)
            if associated:
                fresh_by_entity[associated] = fresh_by_entity.get(associated, False) or fresh
                names_by_entity.setdefault(associated, reg.name)
            else:
                native_only.append((reg, fresh))

        seen: set[str] = set()
        rows: list[_Candidate] = []

        def add(
            display_id: str,
            name: str | None,
            area: str | None,
            available: bool,
        ) -> None:
            if not display_id or display_id in seen:
                return
            seen.add(display_id)
            rows.append(_Candidate(display_id, name, area, available))

        for entity_id in self._configured_ids():
            fresh = fresh_by_entity.pop(entity_id, False)
            add(
                entity_id,
                self._friendly(entity_id, names_by_entity.get(entity_id)),
                self._area(entity_id),
                self._entity_available(entity_id, fresh),
            )
        for entry in self._cast_entries():
            fresh = fresh_by_entity.pop(entry.entity_id, False)
            add(
                entry.entity_id,
                self._friendly(entry.entity_id, names_by_entity.get(entry.entity_id)),
                self._area(entry.entity_id),
                self._entity_available(entry.entity_id, fresh),
            )
        for entity_id, fresh in fresh_by_entity.items():
            add(
                entity_id,
                self._friendly(entity_id, names_by_entity.get(entity_id)),
                self._area(entity_id),
                self._entity_available(entity_id, fresh),
            )
        native_only.sort(key=lambda item: (item[0].name.casefold(), item[0].device_id))
        for reg, fresh in native_only:
            add(native_display_id(reg.device_id), reg.name, None, fresh)

        for display_id, (label, since) in list(self._held.items()):
            if display_id in seen or now - since >= DISPLAY_OFFLINE_GRACE_SEC:
                if display_id in seen:
                    self._held.pop(display_id, None)
                continue
            add(display_id, label, None, False)
        return rows

    def _include(self, candidate: _Candidate, selected: str | None, now: float) -> bool:
        if candidate.available:
            self._offline_since.pop(candidate.display_id, None)
            return True
        since = self._offline_since.get(candidate.display_id)
        if since is None:
            since = now
            self._offline_since[candidate.display_id] = since
        if candidate.display_id == selected and now - since < DISPLAY_OFFLINE_GRACE_SEC:
            return True
        return False

    def _entity_available(self, entity_id: str, heartbeat_fresh: bool) -> bool:
        if heartbeat_fresh:
            return True
        state = self.hass.states.get(entity_id)
        if state is None:
            return True
        return state.state != STATE_UNAVAILABLE

    def _friendly(self, entity_id: str, registered_name: str | None) -> str | None:
        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if entry is not None:
            custom = getattr(entry, "name", None)
            if custom:
                return str(custom)
            original = getattr(entry, "original_name", None)
            if original:
                return str(original)
        state = self.hass.states.get(entity_id)
        if state is not None:
            raw = state.attributes.get("friendly_name") or state.name
            if raw and raw != entity_id:
                return str(raw)
        if registered_name:
            return registered_name
        return None

    def _area(self, entity_id: str) -> str | None:
        if not valid_entity_id(entity_id):
            return None
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or not entry.area_id:
            return None
        area = ar.async_get(self.hass).async_get_area(entry.area_id)
        if area is None or not area.name:
            return None
        return str(area.name)

    def _association(self, reg: _Registration) -> str | None:
        if reg.media_player:
            return reg.media_player
        return self._match_name(reg.name)

    def _match_name(self, name: str) -> str | None:
        target = name.casefold()
        if not target:
            return None
        found: list[tuple[int, str]] = []
        for entry in self._domain_entries():
            if entry.disabled_by is not None:
                continue
            rank = _MATCH_RANK.get(entry.platform)
            if rank is None:
                continue
            label = self._friendly(entry.entity_id, None)
            if label and label.casefold() == target:
                found.append((rank, entry.entity_id))
        if not found:
            return None
        found.sort()
        best = found[0][0]
        top = [entity_id for rank, entity_id in found if rank == best]
        if len(top) == 1:
            return top[0]
        return None

    def _candidate_entity_ids(self) -> list[str]:
        ids: list[str] = []
        for candidate in self._candidates(time.monotonic()):
            if valid_entity_id(candidate.display_id) and candidate.display_id.startswith(
                f"{_MEDIA_PLAYER}."
            ):
                ids.append(candidate.display_id)
        return ids

    def _resubscribe_states(self) -> None:
        if not self._started:
            return
        ids = tuple(sorted(set(self._candidate_entity_ids())))
        if ids == self._watched_key:
            return
        if self._unsub_states is not None:
            self._unsub_states()
            self._unsub_states = None
        self._watched_key = ids
        self._watched = set(ids)
        if not ids:
            return
        self._unsub_states = async_track_state_change_event(
            self.hass, list(ids), self._on_state
        )

    def _sync_timers(self, now: float) -> None:
        if not self._started:
            return
        active: set[str] = set()
        for device_id, reg in self._registrations.items():
            key = f"stale:{device_id}"
            remaining = DISPLAY_HEARTBEAT_STALE_SEC - (now - reg.last_seen)
            if remaining <= 0:
                continue
            active.add(key)
            self._arm(key, remaining)
        selected = self._selected()
        if selected and selected in self._offline_since:
            remaining = DISPLAY_OFFLINE_GRACE_SEC - (now - self._offline_since[selected])
            if remaining > 0:
                active.add("grace")
                self._arm("grace", remaining)
        for key in list(self._timers):
            if key not in active:
                self._cancel_timer(key)

    def _arm(self, key: str, delay: float) -> None:
        deadline = time.monotonic() + max(0.0, delay)
        existing = self._timer_deadlines.get(key)
        if existing is not None and abs(existing - deadline) < 1.0:
            return
        self._cancel_timer(key)
        self._timer_deadlines[key] = deadline

        @callback
        def _fired(_now: object) -> None:
            self._timers.pop(key, None)
            self._timer_deadlines.pop(key, None)
            self.refresh()

        self._timers[key] = async_call_later(self.hass, max(0.0, delay), _fired)

    def _cancel_timer(self, key: str) -> None:
        cancel = self._timers.pop(key, None)
        self._timer_deadlines.pop(key, None)
        if cancel is not None:
            cancel()

    @callback
    def _on_state(self, event: Event) -> None:
        entity_id = event.data.get("entity_id")
        if entity_id not in self._watched:
            return
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if _reported_available(old) == _reported_available(new) and _friendly_attr(
            old
        ) == _friendly_attr(new):
            return
        self.refresh()

    @callback
    def _on_registry(self, event: Event) -> None:
        data = event.data
        entity_id = str(data.get("entity_id") or "")
        old_entity_id = str(data.get("old_entity_id") or "")
        if not _is_media_player(entity_id) and not _is_media_player(old_entity_id):
            return
        if data.get("action") == "remove":
            if entity_id not in self._watched and old_entity_id not in self._watched:
                return
            self._resubscribe_states()
            self.refresh()
            return
        entry = er.async_get(self.hass).async_get(entity_id) if entity_id else None
        if entry is None or getattr(entry, "domain", None) != _MEDIA_PLAYER:
            return
        configured = set(self._configured_ids())
        if entry.platform not in _WATCH_PLATFORMS and entity_id not in configured:
            return
        self._resubscribe_states()
        self.refresh()


def _is_media_player(entity_id: str) -> bool:
    return entity_id.startswith(f"{_MEDIA_PLAYER}.")


def _reported_available(state: object) -> bool:
    if state is None:
        return True
    value = getattr(state, "state", None)
    return value != STATE_UNAVAILABLE


def _friendly_attr(state: object) -> str | None:
    if state is None:
        return None
    attributes = getattr(state, "attributes", None) or {}
    raw = attributes.get("friendly_name")
    if not raw:
        return None
    return str(raw)


def register_display(
    hass: HomeAssistant,
    device_id: str,
    name: str,
    media_player: str | None = None,
) -> dict[str, str | None]:
    """Heartbeat entry point shared by the websocket command and the service."""
    from .coordinator import SpinJamCoordinator

    data = hass.data.get(DOMAIN) or {}
    coordinator = next(
        (value for value in data.values() if isinstance(value, SpinJamCoordinator)),
        None,
    )
    if coordinator is None:
        raise ServiceValidationError("SpinJam is not set up")
    return coordinator.display_catalog.register(device_id, name, media_player)
