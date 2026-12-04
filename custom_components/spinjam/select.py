"""SpinJam display and audio-source select entities."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .cast_entities import PLATFORM_CAST
from .const import (
    DISPLAY_OFFLINE_GRACE_SEC,
    DOMAIN,
    SELECT_DISPLAY_ENTITY_ID,
    SELECT_SOURCE_ENTITY_ID,
)
from .coordinator import SpinJamCoordinator
from .display_catalog import (
    DisplayCandidate,
    DisplayOption,
    assemble_display_options,
    collect_candidates,
    is_native_display_target,
    known_target_ids,
    looks_like_entity_id,
    match_option,
    retain_current_candidate,
)
from .source import (
    SOURCE_AUTOMATIC,
    SourceChoice,
    build_source_choices,
    configured_source_entity_ids,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SpinJamCoordinator = hass.data[DOMAIN][entry.entry_id]
    display = SpinJamDisplaySelect(coordinator, entry)
    source = SpinJamSourceSelect(coordinator, entry)
    async_add_entities([display, source])
    coordinator.display_select = display
    coordinator.source_select = source


def _friendly_name(hass: HomeAssistant | None, entity_id: str) -> str | None:
    if hass is None:
        return None
    state = hass.states.get(entity_id)
    if state is None:
        return None
    name = state.attributes.get("friendly_name") or state.name
    if not name or name == entity_id:
        return None
    return str(name)


def _availability_flag(state: object) -> bool | None:
    if state is None:
        return None
    value = getattr(state, "state", None)
    if value in ("unavailable", "unknown"):
        return False
    if value is None:
        return None
    return True


class SpinJamDisplaySelect(CoordinatorEntity[SpinJamCoordinator], RestoreEntity, SelectEntity):
    """Choose a Cast display, a SpinJam Tizen screen, or a configured extra."""

    _attr_has_entity_name = True
    _attr_translation_key = "display"
    _attr_name = "Display"
    _attr_icon = "mdi:television"

    def __init__(self, coordinator: SpinJamCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = "spinjam_display"
        self.entity_id = SELECT_DISPLAY_ENTITY_ID
        self._by_label: dict[str, str] = {}
        self._label_by_entity: dict[str, str] = {}
        self._option_rows: list[DisplayOption] = []
        self._offline_since: dict[str, float] = {}
        self._remembered: dict[str, DisplayCandidate] = {}
        self._watched_ids: tuple[str, ...] = ()
        self._unsub_states: Any = None
        self._unsub_registry: Any = None
        self._unsub_grace: Any = None
        self._rebuild_maps()
        self._attr_current_option = self._attr_options[0] if self._attr_options else None
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": entry.title or "SpinJam",
            "manufacturer": "SpinJam",
            "model": "now-playing",
        }

    def _now(self) -> float:
        return time.monotonic()

    def _candidates(self, now: float) -> list[DisplayCandidate]:
        current = self.coordinator.selected_display
        rows = collect_candidates(
            self.hass,
            self.coordinator.displays,
            self.coordinator.display_heartbeats(),
            now=now,
            current_target=current,
        )
        rows = retain_current_candidate(
            rows,
            self._remembered,
            current_target=current,
            now=now,
            offline_since=self._offline_since,
        )
        for cand in rows:
            self._remembered[cand.target] = cand
        return rows

    def _assemble(self, rows: list[DisplayCandidate], **kwargs: Any) -> tuple[list[DisplayOption], dict[str, float]]:
        """Build options, applying a stored name without changing the target id."""
        return assemble_display_options(
            rows,
            name_overrides=self.coordinator.display_name_overrides(),
            **kwargs,
        )

    def _rebuild_maps(self) -> None:
        now = self._now()
        options, self._offline_since = self._assemble(
            self._candidates(now),
            current_target=self.coordinator.selected_display,
            now=now,
            offline_since=self._offline_since,
        )
        self._option_rows = options
        self._by_label = {option.label: option.target for option in options}
        self._label_by_entity = {option.target: option.label for option in options}
        self._attr_options = [option.label for option in options]

    def resolve_target(self, option: str | None) -> str | None:
        """Friendly name, previous option text, or entity id.

        A device that is hidden because it is offline still matches, so an
        automation can pass the name or the entity id it already had.
        """
        found = match_option(self._option_rows, option)
        if found:
            return found
        text = (option or "").strip()
        if not text:
            return None
        if text in self.known_targets():
            return text
        now = self._now()
        full, _clock = self._assemble(
            collect_candidates(
                self.hass,
                self.coordinator.displays,
                self.coordinator.display_heartbeats(),
                now=now,
                current_target=self.coordinator.selected_display,
            ),
            current_target=self.coordinator.selected_display,
            now=now,
            offline_since={},
            include_unavailable=True,
        )
        return match_option(full, text)

    def known_targets(self) -> list[str]:
        """Cast entities, app heartbeats, and configured extras."""
        return known_target_ids(
            self.hass,
            self.coordinator.displays,
            self.coordinator.display_heartbeats(),
            now=self._now(),
            current_target=self.coordinator.selected_display,
            extra=list(self._label_by_entity),
        )

    def _entity_for(self, option: str) -> str | None:
        """Map a friendly name or a stored entity id back to the target."""
        return self.resolve_target(option)

    def _apply_current(
        self, preferred_entity: str | None, preferred_label: str | None
    ) -> None:
        mapped = preferred_entity
        if not mapped and preferred_label:
            mapped = match_option(self._option_rows, preferred_label)
        if mapped and mapped in self._label_by_entity:
            self._attr_current_option = self._label_by_entity[mapped]
        elif preferred_label in self._attr_options:
            self._attr_current_option = preferred_label
        elif self._attr_options:
            self._attr_current_option = self._attr_options[0]
        else:
            self._attr_current_option = None
        option = self._attr_current_option
        self.coordinator.selected_display = self._by_label.get(option) if option else None

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"display_entity_id": self.coordinator.selected_display}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._unsub_registry = self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            self._on_entity_registry,
        )
        last = await self.async_get_last_state()
        preferred_label = None
        if last is not None:
            preferred_label = last.state
            stored = None
            if last.attributes:
                stored = last.attributes.get("display_entity_id") or None
            # Older installs stored the entity id as the select state.
            if stored:
                self.coordinator.selected_display = stored
            elif looks_like_entity_id(last.state) or is_native_display_target(last.state):
                self.coordinator.selected_display = last.state
        self._rebuild_maps()
        preferred_entity = self.coordinator.selected_display
        if preferred_label:
            preferred_entity = (
                self.resolve_target(preferred_label) or preferred_entity
            )
        # Rebuild once more so a restored offline display stays inside grace.
        if preferred_entity and preferred_entity != self.coordinator.selected_display:
            self.coordinator.selected_display = preferred_entity
        self._rebuild_maps()
        self._apply_current(preferred_entity, preferred_label)
        self._watch_display_states()
        self._schedule_grace_timer()
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._unlisten()
        await super().async_will_remove_from_hass()

    def _unlisten(self) -> None:
        if self._unsub_registry is not None:
            self._unsub_registry()
            self._unsub_registry = None
        if self._unsub_states is not None:
            self._unsub_states()
            self._unsub_states = None
        if self._unsub_grace is not None:
            self._unsub_grace()
            self._unsub_grace = None

    @callback
    def _on_entity_registry(self, event: Any) -> None:
        """Refresh when a Cast media player is added, removed, or renamed."""
        entity_id = str(event.data.get("entity_id") or "")
        old_entity_id = str(event.data.get("old_entity_id") or "")
        if not entity_id.startswith("media_player.") and not old_entity_id.startswith(
            "media_player."
        ):
            return
        action = event.data.get("action")
        watched = entity_id in self._watched_ids or old_entity_id in self._watched_ids
        if action == "remove":
            if not watched:
                return
        else:
            entry = er.async_get(self.hass).async_get(entity_id) if entity_id else None
            is_cast = (
                entry is not None
                and entry.domain == "media_player"
                and entry.platform == PLATFORM_CAST
            )
            if not is_cast and not watched:
                return
        self.refresh_options()

    @callback
    def _on_display_state(self, event: Any) -> None:
        old = _availability_flag(event.data.get("old_state"))
        new = _availability_flag(event.data.get("new_state"))
        if old == new:
            return
        self.refresh_options()

    def _watch_ids(self) -> tuple[str, ...]:
        ids: list[str] = []
        seen: set[str] = set()

        def add(entity_id: str | None) -> None:
            if (
                entity_id
                and looks_like_entity_id(entity_id)
                and entity_id not in seen
            ):
                seen.add(entity_id)
                ids.append(entity_id)

        if self.hass is not None:
            from .display_catalog import cast_media_player_entries

            for entry in cast_media_player_entries(self.hass):
                add(entry.entity_id)
        for entity_id in self.coordinator.displays:
            add(entity_id)
        for beat in self.coordinator.display_heartbeats():
            add(beat.media_player)
        return tuple(sorted(ids))

    def _watch_display_states(self) -> None:
        """Listen to the known display entities only, never every state."""
        ids = self._watch_ids()
        if ids == self._watched_ids and self._unsub_states is not None:
            return
        if self._unsub_states is not None:
            self._unsub_states()
            self._unsub_states = None
        self._watched_ids = ids
        if not ids or self.hass is None:
            return
        self._unsub_states = async_track_state_change_event(
            self.hass, list(ids), self._on_display_state
        )

    def _schedule_grace_timer(self) -> None:
        if self._unsub_grace is not None:
            self._unsub_grace()
            self._unsub_grace = None
        current = self.coordinator.selected_display
        if not current or self.hass is None or current not in self._offline_since:
            return
        remaining = DISPLAY_OFFLINE_GRACE_SEC - (self._now() - self._offline_since[current])
        if remaining <= 0:
            return
        self._unsub_grace = async_call_later(self.hass, remaining, self._on_grace_elapsed)

    @callback
    def _on_grace_elapsed(self, _now: Any) -> None:
        self._unsub_grace = None
        self.refresh_options()

    @callback
    def refresh_options(self, *, write: bool = True) -> None:
        """Rebuild labels and keep the current display by id.

        A rename changes the option text. The stored target (entity id or
        ``tizen:`` id) is what stays selected. The previous label is used only
        when that id is no longer in the list.
        """
        previous_entity = self.coordinator.selected_display
        previous_label = self._attr_current_option
        self._rebuild_maps()
        if previous_entity and previous_entity in self._label_by_entity:
            self._apply_current(previous_entity, None)
        else:
            self._apply_current(None, previous_label)
        self._watch_display_states()
        self._schedule_grace_timer()
        if write and self.hass is not None:
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync_options_from_coordinator()
        super()._handle_coordinator_update()

    def _sync_options_from_coordinator(self) -> None:
        self.refresh_options(write=False)

    async def async_select_option(self, option: str, *, refresh: bool = True) -> None:
        """Select by friendly name, an older option string, or an entity id.

        ``refresh`` is False when Cast start will refresh in its own task.
        """
        self._rebuild_maps()
        entity_id = self.resolve_target(option)
        if entity_id is None:
            return
        # Selecting an offline device makes it current, so grace keeps it listed.
        self.coordinator.selected_display = entity_id
        self._rebuild_maps()
        self._apply_current(entity_id, option)
        self._watch_display_states()
        self._schedule_grace_timer()
        self.async_write_ha_state()
        if refresh:
            await self.coordinator.async_request_refresh()


class SpinJamSourceSelect(CoordinatorEntity[SpinJamCoordinator], RestoreEntity, SelectEntity):
    """Choose which audio player SpinJam monitors.

    ``Automatic`` keeps the configured ranking (playing over paused, sticky
    within a track). Any other option follows only that player.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "source"
    _attr_name = "Source"
    _attr_icon = "mdi:speaker-multiple"

    def __init__(self, coordinator: SpinJamCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = "spinjam_source"
        self.entity_id = SELECT_SOURCE_ENTITY_ID
        self._by_label: dict[str, str | None] = {SOURCE_AUTOMATIC: None}
        self._label_by_entity: dict[str, str] = {}
        self._attr_options = [SOURCE_AUTOMATIC]
        self._attr_current_option = SOURCE_AUTOMATIC
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": entry.title or "SpinJam",
            "manufacturer": "SpinJam",
            "model": "now-playing",
        }

    def _choices(self) -> list[SourceChoice]:
        entity_ids = configured_source_entity_ids(
            self.coordinator.source_players,
            self.coordinator.vinyl_player,
        )
        players = [(entity_id, _friendly_name(self.hass, entity_id)) for entity_id in entity_ids]
        return build_source_choices(players)

    def _rebuild_maps(self) -> None:
        choices = self._choices()
        self._by_label = {choice.label: choice.entity_id for choice in choices}
        self._label_by_entity = {
            choice.entity_id: choice.label
            for choice in choices
            if choice.entity_id
        }
        self._attr_options = [choice.label for choice in choices]

    def _apply_current(self, preferred_entity: str | None, preferred_label: str | None) -> None:
        if preferred_entity and preferred_entity in self._label_by_entity:
            self._attr_current_option = self._label_by_entity[preferred_entity]
        elif preferred_label in self._attr_options:
            self._attr_current_option = preferred_label
        else:
            self._attr_current_option = SOURCE_AUTOMATIC
        entity_id = self._by_label.get(self._attr_current_option)
        self.coordinator.selected_source_entity_id = entity_id

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"source_entity_id": self.coordinator.selected_source_entity_id}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._rebuild_maps()
        last = await self.async_get_last_state()
        preferred_entity = None
        preferred_label = None
        if last is not None:
            preferred_label = last.state
            if last.attributes:
                preferred_entity = last.attributes.get("source_entity_id") or None
        self._apply_current(preferred_entity, preferred_label)
        self.async_write_ha_state()
        if self.coordinator.selected_source_entity_id:
            await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.sync_options(from_coordinator=True)
        super()._handle_coordinator_update()

    def sync_options(self, *, from_coordinator: bool = False) -> None:
        """Rebuild options from the current source / vinyl configuration."""
        previous = self._attr_current_option
        previous_entity = self.coordinator.selected_source_entity_id
        self._rebuild_maps()
        self._apply_current(previous_entity, previous)
        changed = (
            self._attr_current_option != previous
            or self.coordinator.selected_source_entity_id != previous_entity
        )
        if self.hass is not None and changed:
            self.async_write_ha_state()
            if not from_coordinator:
                self.coordinator._async_spawn(  # noqa: SLF001
                    self.coordinator.async_request_refresh(),
                    f"{DOMAIN}_source_refresh",
                )

    async def async_select_option(self, option: str) -> None:
        self._rebuild_maps()
        if option not in self._attr_options:
            return
        self._attr_current_option = option
        self.coordinator.selected_source_entity_id = self._by_label.get(option)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
