"""Config flow for SpinJam."""

from __future__ import annotations

import re
import time
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .cast_entities import unsupported_displays
from .const import (
    CONF_BUILTIN_CASTING,
    CONF_DASHBOARD_PATH,
    CONF_DISPLAY_NAMES,
    CONF_DISPLAYS,
    CONF_FALLBACK_PROVIDERS,
    CONF_FRAME_ART_MODE,
    CONF_HD_ARTWORK,
    CONF_LYRIC_NUDGE_MS,
    CONF_LYRIC_OFFSET_MS,
    CONF_LYRICS_ENABLED,
    CONF_SCALE_LYRICS,
    CONF_POWER_OFF_DISPLAY_ON_STOP,
    CONF_PREFETCH,
    CONF_RECAST_INTERVAL,
    CONF_RECAST_WHILE_PLAYING,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    CONF_TIZEN_APP_ID,
    CONF_VIEW_PATH,
    CONF_VINYL_PLAYER,
    DEFAULT_BUILTIN_CASTING,
    DEFAULT_DASHBOARD_PATH,
    DEFAULT_FALLBACK_PROVIDERS,
    DEFAULT_HD_ARTWORK,
    DEFAULT_LYRIC_NUDGE_MS,
    DEFAULT_LYRIC_OFFSET_MS,
    DEFAULT_LYRICS_ENABLED,
    DEFAULT_SCALE_LYRICS,
    DEFAULT_NAME,
    DEFAULT_FRAME_ART_MODE,
    DEFAULT_POWER_OFF_DISPLAY_ON_STOP,
    DEFAULT_PREFETCH,
    DEFAULT_RECAST_INTERVAL,
    DEFAULT_RECAST_WHILE_PLAYING,
    DEFAULT_SYNC_OFFSET_MS,
    DEFAULT_VIEW_PATH,
    DOMAIN,
)
from .dashboard import validate_dashboard_url_path
from .lyrics import normalize_fallback_providers

# Certificate prefix, a dot, then the app name. Empty is allowed.
_TIZEN_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def entity_selector_supports_reorder() -> bool:
    """Return True when this HA build's EntitySelector schema accepts reorder."""
    try:
        selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="media_player", multiple=True, reorder=True
            )
        )
    except vol.Invalid:
        return False
    return True


def entity_selector_supports_integration_filter() -> bool:
    """Return True when EntitySelector accepts integration=cast."""
    try:
        selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="media_player", integration="cast", multiple=True
            )
        )
    except vol.Invalid:
        return False
    return True


def source_players_selector() -> selector.EntitySelector:
    """Multi media_player picker; enable drag-reorder when HA supports it."""
    if entity_selector_supports_reorder():
        return selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="media_player", multiple=True, reorder=True
            )
        )
    return selector.EntitySelector(
        selector.EntitySelectorConfig(domain="media_player", multiple=True)
    )


def displays_selector() -> selector.EntitySelector:
    """Media-player picker for Cast and Samsung TV displays.

    ``EntitySelector``'s integration filter accepts one platform. Filtering to
    ``cast`` would hide Samsung TVs, so the picker lists media players and the
    flow rejects anything that is not Cast or Samsung TV.
    """
    kwargs: dict[str, Any] = {"domain": "media_player", "multiple": True}
    if entity_selector_supports_reorder():
        kwargs["reorder"] = True
        try:
            return selector.EntitySelector(selector.EntitySelectorConfig(**kwargs))
        except vol.Invalid:
            kwargs.pop("reorder", None)
    return selector.EntitySelector(selector.EntitySelectorConfig(**kwargs))


def _text_selector() -> selector.TextSelector:
    return selector.TextSelector(selector.TextSelectorConfig())


def _boolean_selector() -> selector.BooleanSelector:
    return selector.BooleanSelector(selector.BooleanSelectorConfig())


def _ms_offset_selector(minimum: int, maximum: int) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
            unit_of_measurement="ms",
        )
    )


def _seconds_selector(minimum: float, maximum: float) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
            unit_of_measurement="s",
        )
    )


def _add_optional_single_media_player(
    fields: dict[Any, Any], key: str, default: str | None
) -> None:
    entity_selector = selector.EntitySelector(
        selector.EntitySelectorConfig(domain="media_player", multiple=False)
    )
    if default:
        fields[vol.Optional(key, default=default)] = entity_selector
    else:
        fields[vol.Optional(key)] = entity_selector


def _fallback_default(defaults: dict[str, Any]) -> list[str]:
    if CONF_FALLBACK_PROVIDERS in defaults:
        return normalize_fallback_providers(defaults.get(CONF_FALLBACK_PROVIDERS))
    return list(DEFAULT_FALLBACK_PROVIDERS)


def _fallback_providers_selector() -> selector.SelectSelector:
    """Ordered multi-select. QQ Music stays off unless the user adds it."""
    options = [
        {"value": "qqmusic", "label": "QQ Music"},
        {"value": "lyricsovh", "label": "lyrics.ovh"},
    ]
    config: dict[str, Any] = {
        "options": options,
        "multiple": True,
        "custom_value": False,
    }
    mode = getattr(selector, "SelectSelectorMode", None)
    if mode is not None and hasattr(mode, "LIST"):
        try:
            return selector.SelectSelector(
                selector.SelectSelectorConfig(mode=mode.LIST, **config)
            )
        except vol.Invalid:
            pass
    return selector.SelectSelector(selector.SelectSelectorConfig(**config))


def _schema(defaults: dict[str, Any] | None = None, *, options: bool = False) -> vol.Schema:
    """Build a config/options schema using only HA-serializable selectors / types.

    Custom validators (dashboard path, cast displays, offset bounds) run in the
    step handlers — never as schema callables — so ``data_entry_flow`` can
    serialize the form.
    """
    defaults = defaults or {}
    fields: dict[Any, Any] = {
        vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME)): str,
        vol.Required(
            CONF_SOURCE_PLAYERS,
            default=defaults.get(CONF_SOURCE_PLAYERS, []),
        ): source_players_selector(),
        vol.Optional(
            CONF_DISPLAYS,
            default=defaults.get(CONF_DISPLAYS, []),
        ): displays_selector(),
        vol.Required(
            CONF_LYRICS_ENABLED,
            default=defaults.get(CONF_LYRICS_ENABLED, DEFAULT_LYRICS_ENABLED),
        ): _boolean_selector(),
        vol.Required(
            CONF_SYNC_OFFSET_MS,
            default=defaults.get(CONF_SYNC_OFFSET_MS, DEFAULT_SYNC_OFFSET_MS),
        ): _ms_offset_selector(-2000, 2000),
        vol.Required(
            CONF_LYRIC_OFFSET_MS,
            default=defaults.get(CONF_LYRIC_OFFSET_MS, DEFAULT_LYRIC_OFFSET_MS),
        ): _ms_offset_selector(-5000, 5000),
    }
    _add_optional_single_media_player(
        fields, CONF_VINYL_PLAYER, defaults.get(CONF_VINYL_PLAYER)
    )
    if options:
        fields[vol.Required(
            CONF_FALLBACK_PROVIDERS,
            default=_fallback_default(defaults),
        )] = _fallback_providers_selector()
        fields[vol.Required(
            CONF_BUILTIN_CASTING,
            default=defaults.get(CONF_BUILTIN_CASTING, DEFAULT_BUILTIN_CASTING),
        )] = _boolean_selector()
        fields[vol.Required(
            CONF_DASHBOARD_PATH,
            default=defaults.get(CONF_DASHBOARD_PATH, DEFAULT_DASHBOARD_PATH),
        )] = _text_selector()
        fields[vol.Required(
            CONF_VIEW_PATH,
            default=defaults.get(CONF_VIEW_PATH, DEFAULT_VIEW_PATH),
        )] = _text_selector()
        fields[vol.Required(
            CONF_RECAST_WHILE_PLAYING,
            default=defaults.get(
                CONF_RECAST_WHILE_PLAYING, DEFAULT_RECAST_WHILE_PLAYING
            ),
        )] = _boolean_selector()
        fields[vol.Required(
            CONF_RECAST_INTERVAL,
            default=defaults.get(CONF_RECAST_INTERVAL, DEFAULT_RECAST_INTERVAL),
        )] = _seconds_selector(15, 300)
        fields[vol.Required(
            CONF_POWER_OFF_DISPLAY_ON_STOP,
            default=defaults.get(
                CONF_POWER_OFF_DISPLAY_ON_STOP, DEFAULT_POWER_OFF_DISPLAY_ON_STOP
            ),
        )] = _boolean_selector()
        fields[vol.Required(
            CONF_HD_ARTWORK,
            default=defaults.get(CONF_HD_ARTWORK, DEFAULT_HD_ARTWORK),
        )] = _boolean_selector()
        fields[vol.Required(
            CONF_PREFETCH,
            default=defaults.get(CONF_PREFETCH, DEFAULT_PREFETCH),
        )] = _boolean_selector()
        fields[vol.Required(
            CONF_LYRIC_NUDGE_MS,
            default=defaults.get(CONF_LYRIC_NUDGE_MS, DEFAULT_LYRIC_NUDGE_MS),
        )] = _ms_offset_selector(50, 2000)
        fields[vol.Required(
            CONF_SCALE_LYRICS,
            default=defaults.get(CONF_SCALE_LYRICS, DEFAULT_SCALE_LYRICS),
        )] = _boolean_selector()
        fields[vol.Optional(
            CONF_TIZEN_APP_ID,
            default=str(defaults.get(CONF_TIZEN_APP_ID) or ""),
        )] = _text_selector()
        fields[vol.Required(
            CONF_FRAME_ART_MODE,
            default=bool(defaults.get(CONF_FRAME_ART_MODE, DEFAULT_FRAME_ART_MODE)),
        )] = _boolean_selector()
    return vol.Schema(fields)


def _normalize_displays(user_input: dict[str, Any]) -> list[str]:
    displays = user_input.get(CONF_DISPLAYS) or []
    if isinstance(displays, str):
        displays = [displays]
    return list(displays)


def _coerce_int(value: Any) -> int | None:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _coerce_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _validate_flow_input(
    user_input: dict[str, Any], *, options: bool
) -> dict[str, str]:
    """Validate offsets / dashboard path in the handler; return field→error keys."""
    errors: dict[str, str] = {}

    sync = _coerce_int(user_input.get(CONF_SYNC_OFFSET_MS))
    if sync is None or not -2000 <= sync <= 2000:
        errors[CONF_SYNC_OFFSET_MS] = "invalid_sync_offset"
    else:
        user_input[CONF_SYNC_OFFSET_MS] = sync

    lyric = _coerce_int(user_input.get(CONF_LYRIC_OFFSET_MS))
    if lyric is None or not -5000 <= lyric <= 5000:
        errors[CONF_LYRIC_OFFSET_MS] = "invalid_lyric_offset"
    else:
        user_input[CONF_LYRIC_OFFSET_MS] = lyric

    if options:
        if CONF_FALLBACK_PROVIDERS in user_input:
            user_input[CONF_FALLBACK_PROVIDERS] = normalize_fallback_providers(
                user_input.get(CONF_FALLBACK_PROVIDERS)
            )
        try:
            user_input[CONF_DASHBOARD_PATH] = validate_dashboard_url_path(
                user_input.get(CONF_DASHBOARD_PATH)
            )
        except vol.Invalid:
            errors[CONF_DASHBOARD_PATH] = "invalid_path"

        view = user_input.get(CONF_VIEW_PATH)
        if view is None or not str(view).strip():
            errors[CONF_VIEW_PATH] = "invalid_view_path"
        else:
            user_input[CONF_VIEW_PATH] = str(view).strip()

        interval = _coerce_float(user_input.get(CONF_RECAST_INTERVAL))
        if interval is None or not 15 <= interval <= 300:
            errors[CONF_RECAST_INTERVAL] = "invalid_recast_interval"
        else:
            user_input[CONF_RECAST_INTERVAL] = interval

        if CONF_LYRIC_NUDGE_MS in user_input:
            nudge = _coerce_int(user_input.get(CONF_LYRIC_NUDGE_MS))
            if nudge is None or not 50 <= nudge <= 2000:
                errors[CONF_LYRIC_NUDGE_MS] = "invalid_lyric_nudge"
            else:
                user_input[CONF_LYRIC_NUDGE_MS] = nudge

        if CONF_TIZEN_APP_ID in user_input:
            app_id = str(user_input.get(CONF_TIZEN_APP_ID) or "").strip()
            if app_id and not _TIZEN_APP_ID_RE.fullmatch(app_id):
                errors[CONF_TIZEN_APP_ID] = "invalid_tizen_app_id"
            else:
                user_input[CONF_TIZEN_APP_ID] = app_id

        if CONF_FRAME_ART_MODE in user_input:
            user_input[CONF_FRAME_ART_MODE] = bool(user_input.get(CONF_FRAME_ART_MODE))

    return errors


async def _async_validate_cast_displays(
    hass: HomeAssistant, displays: list[str]
) -> str | None:
    """Return an error key if any display is not Cast or Samsung TV."""
    bad = unsupported_displays(hass, displays)
    if not bad:
        return None
    return "displays_not_cast"


class SpinJamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for SpinJam."""

    VERSION = 4

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            sources = user_input.get(CONF_SOURCE_PLAYERS) or []
            if not sources:
                errors[CONF_SOURCE_PLAYERS] = "no_sources"
            else:
                displays = _normalize_displays(user_input)
                user_input[CONF_DISPLAYS] = displays
                errors.update(_validate_flow_input(user_input, options=False))
                if not errors:
                    cast_error = await _async_validate_cast_displays(self.hass, displays)
                    if cast_error:
                        errors[CONF_DISPLAYS] = cast_error
                    else:
                        await self.async_set_unique_id(DOMAIN)
                        self._abort_if_unique_id_configured()
                        return self.async_create_entry(
                            title=user_input.get(CONF_NAME, DEFAULT_NAME),
                            data=user_input,
                        )

        return self.async_show_form(step_id="user", data_schema=_schema(), errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return SpinJamOptionsFlow()


class SpinJamOptionsFlow(config_entries.OptionsFlow):
    """Handle SpinJam options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Menu, unless a caller still posts the settings form here."""
        if user_input is not None:
            return await self.async_step_settings(user_input)
        return self.async_show_menu(
            step_id="init",
            menu_options=["settings", "rename_displays"],
        )

    def _current_options(self) -> dict[str, Any]:
        return {**self.config_entry.data, **self.config_entry.options}

    def _stored_display_names(self) -> dict[str, str]:
        from .display_catalog import normalize_display_name_map

        current = self._current_options()
        return normalize_display_name_map(current.get(CONF_DISPLAY_NAMES))

    def _preserve_display_names(self, user_input: dict[str, Any]) -> None:
        names = self._stored_display_names()
        if names:
            user_input[CONF_DISPLAY_NAMES] = names

    def _rename_candidates(self) -> list[Any]:
        from .display_catalog import collect_candidates

        current = self._current_options()
        configured = current.get(CONF_DISPLAYS) or []
        if isinstance(configured, str):
            configured = [configured]
        if not configured and current.get("display_entity"):
            configured = [current["display_entity"]]
        heartbeats: list[Any] = []
        selected = None
        coordinator = (self.hass.data.get(DOMAIN) or {}).get(self.config_entry.entry_id)
        if coordinator is not None:
            heartbeats = coordinator.display_heartbeats()
            selected = coordinator.selected_display
            configured = coordinator.displays
        return collect_candidates(
            self.hass,
            [str(item) for item in configured if item],
            heartbeats,
            now=time.monotonic(),
            current_target=selected,
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            displays = _normalize_displays(user_input)
            user_input[CONF_DISPLAYS] = displays
            sources = user_input.get(CONF_SOURCE_PLAYERS) or []
            if not sources:
                errors[CONF_SOURCE_PLAYERS] = "no_sources"
            else:
                errors.update(_validate_flow_input(user_input, options=True))
            if not errors:
                cast_error = await _async_validate_cast_displays(self.hass, displays)
                if cast_error:
                    errors[CONF_DISPLAYS] = cast_error
                else:
                    self._preserve_display_names(user_input)
                    return self.async_create_entry(title="", data=user_input)

        current = self._current_options()
        if not current.get(CONF_DISPLAYS) and current.get("display_entity"):
            current[CONF_DISPLAYS] = [current["display_entity"]]
        if not current.get(CONF_DASHBOARD_PATH):
            current[CONF_DASHBOARD_PATH] = DEFAULT_DASHBOARD_PATH
        return self.async_show_form(
            step_id="settings",
            data_schema=_schema(current, options=True),
            errors=errors,
        )

    def _rename_schema(self, fields: list[Any], overrides: dict[str, str]) -> vol.Schema:
        from .display_catalog import stored_display_override

        schema: dict[Any, Any] = {}
        for field in fields:
            current = stored_display_override(overrides, field)
            key: Any = field.key
            if current:
                key = vol.Optional(field.key, description={"suggested_value": current})
            else:
                key = vol.Optional(field.key)
            schema[key] = _text_selector()
        return vol.Schema(schema)

    async def async_step_rename_displays(self, user_input: dict[str, Any] | None = None):
        """Let the user name each known Cast or registered display."""
        from .display_catalog import display_rename_fields, update_display_name_map

        overrides = self._stored_display_names()
        if user_input is None:
            self._rename_fields = display_rename_fields(
                self._rename_candidates(), overrides
            )
            summary = "\n".join(field.summary for field in self._rename_fields)
            if not summary:
                summary = "No Cast players or registered screens yet."
            return self.async_show_form(
                step_id="rename_displays",
                data_schema=self._rename_schema(self._rename_fields, overrides),
                description_placeholders={"displays": summary},
            )

        fields = getattr(self, "_rename_fields", None)
        if not fields:
            fields = display_rename_fields(self._rename_candidates(), overrides)
        updated = overrides
        for field in fields:
            updated = update_display_name_map(
                updated,
                field.key,
                user_input.get(field.key, ""),
                clear_keys=field.clear_keys,
            )
        data = dict(self.config_entry.options)
        if updated:
            data[CONF_DISPLAY_NAMES] = updated
        else:
            data.pop(CONF_DISPLAY_NAMES, None)
        return self.async_create_entry(title="", data=data)
