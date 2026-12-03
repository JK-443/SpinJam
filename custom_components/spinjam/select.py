"""SpinJam display and audio-source select entities."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, SELECT_DISPLAY_ENTITY_ID, SELECT_SOURCE_ENTITY_ID
from .coordinator import SpinJamCoordinator
from .source import (
    SOURCE_AUTOMATIC,
    SourceChoice,
    build_display_choices,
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


class SpinJamDisplaySelect(CoordinatorEntity[SpinJamCoordinator], RestoreEntity, SelectEntity):
    """Choose which configured display SpinJam should cast to."""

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
        self._rebuild_maps()
        self._attr_current_option = self._attr_options[0] if self._attr_options else None
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": entry.title or "SpinJam",
            "manufacturer": "SpinJam",
            "model": "now-playing",
        }

    def _choices(self) -> list[SourceChoice]:
        return build_display_choices(self.coordinator.display_catalog.choice_rows())

    def _rebuild_maps(self) -> None:
        choices = self._choices()
        self._by_label = {
            choice.label: choice.entity_id
            for choice in choices
            if choice.entity_id
        }
        self._label_by_entity = {
            choice.entity_id: choice.label
            for choice in choices
            if choice.entity_id
        }
        self._attr_options = [choice.label for choice in choices]

    def _entity_for(self, option: str) -> str | None:
        """Map a friendly name, entity id, or native display id to the canonical id."""
        if option in self._by_label:
            return self._by_label[option]
        if option in self._label_by_entity:
            return option
        catalog = self.coordinator.display_catalog
        resolved = catalog.resolve(option)
        if resolved is not None:
            return resolved
        if catalog.is_known(option):
            return option
        return None

    def _apply_current(
        self, preferred_entity: str | None, preferred_label: str | None
    ) -> None:
        if preferred_entity and preferred_entity in self._label_by_entity:
            self._attr_current_option = self._label_by_entity[preferred_entity]
        elif preferred_label in self._attr_options:
            self._attr_current_option = preferred_label
        elif self._attr_options:
            self._attr_current_option = self._attr_options[0]
        else:
            self._attr_current_option = None
        option = self._attr_current_option
        self.coordinator.selected_display = self._by_label.get(option) if option else None

    @property
    def extra_state_attributes(self) -> dict[str, str | bool | None]:
        selected = self.coordinator.selected_display
        entity_id = selected if selected and valid_entity_id(selected) else None
        return {
            "display_entity_id": entity_id,
            "display_id": selected,
            "display_available": self.coordinator.display_catalog.is_available(selected),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        remove = self.coordinator.display_catalog.add_listener(self._on_catalog_update)
        self.async_on_remove(remove)
        last = await self.async_get_last_state()
        preferred_entity = self.coordinator.selected_display
        preferred_label = None
        catalog = self.coordinator.display_catalog
        if last is not None and last.state not in ("unknown", "unavailable"):
            preferred_label = last.state
            stored = None
            if last.attributes:
                stored = (
                    last.attributes.get("display_entity_id")
                    or last.attributes.get("display_id")
                    or None
                )
            # Older installs stored the entity id as the select state.
            preferred_entity = (
                stored or catalog.resolve(last.state) or preferred_entity
            )
        self._prefer(preferred_entity, preferred_label)
        self._rebuild_maps()
        if preferred_label:
            mapped = self._entity_for(preferred_label)
            if mapped and mapped != preferred_entity:
                preferred_entity = mapped
                self._prefer(mapped, preferred_label)
                self._rebuild_maps()
        self._apply_current(preferred_entity, preferred_label)
        self.async_write_ha_state()

    def _prefer(self, display_id: str | None, label: str | None) -> None:
        if not display_id:
            return
        catalog = self.coordinator.display_catalog
        self.coordinator.selected_display = display_id
        if catalog.is_known(display_id):
            catalog.acknowledge(display_id)
        else:
            catalog.hold(display_id, label)

    @callback
    def _on_catalog_update(self) -> None:
        if self.hass is None:
            return
        self._sync_options_from_coordinator()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync_options_from_coordinator()
        super()._handle_coordinator_update()

    def _sync_options_from_coordinator(self) -> None:
        previous_entity = self.coordinator.selected_display
        if self._attr_current_option:
            previous_entity = self._entity_for(self._attr_current_option) or previous_entity
        if previous_entity:
            resolved = self.coordinator.display_catalog.resolve(previous_entity)
            if resolved is not None:
                previous_entity = resolved
            self.coordinator.selected_display = previous_entity
        self._rebuild_maps()
        self._apply_current(previous_entity, self._attr_current_option)

    async def async_select_option(self, option: str, *, refresh: bool = True) -> None:
        """Select by friendly name, entity id, or native display id.

        ``refresh`` is False when Cast start will refresh in its own task.
        Entity ids stay accepted so existing automations keep working.
        """
        self._rebuild_maps()
        entity_id = self._entity_for(option)
        if entity_id is None:
            return
        self.coordinator.selected_display = entity_id
        self.coordinator.display_catalog.acknowledge(entity_id)
        self._rebuild_maps()
        label = self._label_by_entity.get(entity_id)
        if label is None:
            return
        self._attr_current_option = label
        self.coordinator.selected_display = entity_id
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
