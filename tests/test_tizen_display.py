"""Samsung TV launch, Tizen app id, and optional Frame Art Mode."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.spinjam.cast_entities import (
    display_platform,
    unsupported_displays,
)
from custom_components.spinjam.config_flow import _validate_flow_input, displays_selector
from custom_components.spinjam.const import (
    CONF_DASHBOARD_PATH,
    CONF_DISPLAYS,
    CONF_FRAME_ART_MODE,
    CONF_LYRIC_NUDGE_MS,
    CONF_LYRIC_OFFSET_MS,
    CONF_LYRICS_ENABLED,
    CONF_POWER_OFF_DISPLAY_ON_STOP,
    CONF_RECAST_INTERVAL,
    CONF_SOURCE_PLAYERS,
    CONF_SYNC_OFFSET_MS,
    CONF_TIZEN_APP_ID,
    CONF_VIEW_PATH,
    DOMAIN,
    EVENT_SPINJAM_START,
    FRAME_ART_SOCKET_TIMEOUT_SEC,
)
from custom_components.spinjam.coordinator import SpinJamCoordinator
from custom_components.spinjam.frame_art import (
    image_file_type,
    push_cover_sync,
    samsungtv_host_and_token,
    warn_missing_library,
)
from custom_components.spinjam.tizen_display import (
    async_exit_tizen_app,
    async_launch_tizen_app,
)

APP_ID = "AbCdEfGhIj.Display"
FRAME = "media_player.example_frame"
CAST = "media_player.example_tv"


def _entry(**overrides) -> MockConfigEntry:
    data = {
        CONF_NAME: "SpinJam",
        CONF_SOURCE_PLAYERS: ["media_player.example_player"],
        CONF_DISPLAYS: [FRAME],
        CONF_LYRICS_ENABLED: False,
        CONF_SYNC_OFFSET_MS: 0,
        CONF_DASHBOARD_PATH: "spinjam-tv",
        CONF_VIEW_PATH: "now",
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        title="SpinJam",
        unique_id=overrides.get("unique_id", f"{DOMAIN}_tizen"),
    )


def _register(hass: HomeAssistant, entity_id: str, platform: str) -> None:
    object_id = entity_id.split(".", 1)[1]
    er.async_get(hass).async_get_or_create(
        "media_player",
        platform,
        f"{platform}_{object_id}",
        suggested_object_id=object_id,
    )


def _link_frame_device(hass: HomeAssistant, *, with_remote: bool) -> str | None:
    """Put the example Frame and, optionally, its remote on one device."""
    tv = MockConfigEntry(
        domain="samsungtv",
        data={"host": "frame.example", "token": "test-token"},
        unique_id="example-frame-device",
    )
    tv.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=tv.entry_id,
        identifiers={("samsungtv", "example-frame")},
    )
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame_player",
        suggested_object_id="example_frame",
        config_entry=tv,
        device_id=device.id,
    )
    if not with_remote:
        return None
    remote = registry.async_get_or_create(
        "remote",
        "samsungtv",
        "example_frame_remote",
        suggested_object_id="example_frame",
        config_entry=tv,
        device_id=device.id,
    )
    return remote.entity_id


def _options(**extra: object) -> dict:
    base = {
        CONF_SYNC_OFFSET_MS: 0,
        CONF_LYRIC_OFFSET_MS: 0,
        CONF_DASHBOARD_PATH: "spinjam-tv",
        CONF_VIEW_PATH: "now",
        CONF_RECAST_INTERVAL: 45,
        CONF_LYRIC_NUDGE_MS: 250,
    }
    base.update(extra)
    return base


def test_image_file_type_recognises_jpeg_and_png() -> None:
    assert image_file_type(b"\xff\xd8\xff\x00") == "JPEG"
    assert image_file_type(b"\x89PNG\r\n\x1a\nrest") == "PNG"
    assert image_file_type(b"GIF89a") is None


def test_displays_selector_is_not_limited_to_cast() -> None:
    config = displays_selector().config
    domain = config.get("domain")
    assert domain == "media_player" or domain == ["media_player"]
    assert "integration" not in config


def test_tizen_app_id_must_look_like_an_installed_id() -> None:
    invalid = _validate_flow_input(
        _options(**{CONF_TIZEN_APP_ID: "not an id"}), options=True
    )
    assert invalid[CONF_TIZEN_APP_ID] == "invalid_tizen_app_id"
    assert _validate_flow_input(_options(**{CONF_TIZEN_APP_ID: APP_ID}), options=True) == {}
    payload = _options(**{CONF_TIZEN_APP_ID: "  "})
    assert _validate_flow_input(payload, options=True) == {}
    assert payload[CONF_TIZEN_APP_ID] == ""


class _Art:
    """samsungtvws 3.0 ``SamsungTVArt`` shape: keywords, not a positional port."""

    def __init__(self) -> None:
        self.uploaded = None
        self.selected = None
        self.mode = None
        self.deleted = None
        self.support = True

    def supported(self) -> bool:
        return self.support

    def upload(
        self,
        file: bytes,
        matte: str = "shadowbox_polar",
        portrait_matte: str = "shadowbox_polar",
        file_type: str = "png",
        date: str | None = None,
    ) -> str:
        self.uploaded = (file, file_type, matte, portrait_matte, date)
        return "MY-1"

    def select_image(
        self, content_id: str, category: str | None = None, show: bool = True
    ) -> None:
        self.selected = (content_id, category, show)

    def set_artmode(self, mode: bool | str) -> None:
        self.mode = mode

    def delete(self, content_id: str) -> bool:
        self.deleted = content_id
        return True


class _Client:
    """samsungtvws 3.0 ``SamsungTVWS`` constructor.

    A positional port lands in ``token`` and then collides with ``token=``.
    """

    def __init__(
        self,
        host: str,
        token: str | None = None,
        token_file: str | None = None,
        port: int = 8001,
        timeout: float | None = None,
        key_press_delay: float = 1,
        name: str = "SamsungTvRemote",
    ) -> None:
        self.host = host
        self.token = token
        self.token_file = token_file
        self.port = port
        self.timeout = timeout
        self.key_press_delay = key_press_delay
        self.name = name
        self.art_api = _Art()
        self.closed = False

    def art(self) -> _Art:
        return self.art_api

    def close(self) -> None:
        self.closed = True


def test_push_cover_uses_the_host_and_token_it_was_given() -> None:
    created: dict[str, _Client] = {}

    class _Recording(_Client):
        def __init__(
            self,
            host: str,
            token: str | None = None,
            token_file: str | None = None,
            port: int = 8001,
            timeout: float | None = None,
            key_press_delay: float = 1,
            name: str = "SamsungTvRemote",
        ) -> None:
            super().__init__(
                host,
                token=token,
                token_file=token_file,
                port=port,
                timeout=timeout,
                key_press_delay=key_press_delay,
                name=name,
            )
            created["client"] = self

    content_id = push_cover_sync(
        _Recording,
        "frame.example",
        "test-token",
        b"\xff\xd8\xff\x00",
        "JPEG",
        "MY-0",
    )
    client = created["client"]
    assert content_id == "MY-1"
    assert client.host == "frame.example"
    assert client.token == "test-token"
    assert client.port == 8002
    assert client.name == "SpinJam"
    assert client.timeout == FRAME_ART_SOCKET_TIMEOUT_SEC
    assert client.art_api.uploaded == (
        b"\xff\xd8\xff\x00",
        "JPEG",
        "none",
        "none",
        None,
    )
    assert client.art_api.selected == ("MY-1", None, True)
    assert client.art_api.deleted == "MY-0"
    assert client.art_api.mode is True
    assert client.closed is True


def test_push_cover_uses_keywords_on_the_samsungtvws_3_constructor() -> None:
    """A positional port raises TypeError on the real 3.0 signature."""
    with pytest.raises(TypeError, match="multiple values"):
        _Client("frame.example", 8002, token="test-token", name="SpinJam")

    created: dict[str, _Client] = {}

    class _Recording(_Client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]
            created["client"] = self

    content_id = push_cover_sync(
        _Recording,
        "frame.example",
        "test-token",
        b"\xff\xd8\xff\x00",
        "JPEG",
        None,
    )
    client = created["client"]
    assert content_id == "MY-1"
    assert client.port == 8002
    assert client.token == "test-token"
    assert isinstance(client.port, int)


def test_push_cover_falls_back_when_timeout_is_not_accepted() -> None:
    created: dict[str, _Client] = {}

    class _NoTimeout:
        def __init__(
            self,
            host: str,
            token: str | None = None,
            token_file: str | None = None,
            port: int = 8001,
            key_press_delay: float = 1,
            name: str = "SamsungTvRemote",
        ) -> None:
            self.inner = _Client(
                host,
                token=token,
                token_file=token_file,
                port=port,
                name=name,
                key_press_delay=key_press_delay,
            )
            created["client"] = self.inner

        def art(self) -> _Art:
            return self.inner.art()

        def close(self) -> None:
            self.inner.close()

    assert (
        push_cover_sync(
            _NoTimeout,
            "frame.example",
            "test-token",
            b"\xff\xd8\xff\x00",
            "JPEG",
            None,
        )
        == "MY-1"
    )
    assert created["client"].port == 8002
    assert created["client"].token == "test-token"
    assert created["client"].timeout is None


def test_push_cover_skips_when_art_mode_is_not_supported(caplog: pytest.LogCaptureFixture) -> None:
    class _Unsupported(_Client):
        def __init__(
            self,
            host: str,
            token: str | None = None,
            token_file: str | None = None,
            port: int = 8001,
            timeout: float | None = None,
            key_press_delay: float = 1,
            name: str = "SamsungTvRemote",
        ) -> None:
            super().__init__(
                host,
                token=token,
                token_file=token_file,
                port=port,
                timeout=timeout,
                key_press_delay=key_press_delay,
                name=name,
            )
            self.art_api.support = False

    with caplog.at_level("WARNING"):
        assert (
            push_cover_sync(_Unsupported, "frame.example", "test-token", b"\xff\xd8\xff", "JPEG", None)
            is None
        )
    assert any("did not report Art Mode" in rec.message for rec in caplog.records)


def test_missing_art_library_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    import custom_components.spinjam.frame_art as frame_art

    frame_art._MISSING_LIBRARY_LOGGED = False  # noqa: SLF001
    with caplog.at_level("WARNING"):
        warn_missing_library()
        warn_missing_library()
    warnings = [rec for rec in caplog.records if "samsungtvws" in rec.message]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"


@pytest.mark.asyncio
async def test_launch_uses_play_media_app() -> None:
    hass = MagicMock()
    hass.services.has_service.return_value = True
    hass.services.async_call = AsyncMock()
    with patch(
        "custom_components.spinjam.tizen_display.async_wake_display",
        new_callable=AsyncMock,
        return_value=True,
    ):
        ok = await async_launch_tizen_app(hass, FRAME, APP_ID)
    assert ok is True
    hass.services.async_call.assert_awaited_once_with(
        "media_player",
        "play_media",
        {
            "entity_id": FRAME,
            "media_content_type": "app",
            "media_content_id": APP_ID,
        },
        blocking=True,
    )


@pytest.mark.asyncio
async def test_launch_without_an_app_id_does_not_call_the_tv() -> None:
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    ok = await async_launch_tizen_app(hass, FRAME, "  ")
    assert ok is False
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_exit_sends_home_on_the_device_remote(hass: HomeAssistant) -> None:
    remote_id = _link_frame_device(hass, with_remote=True)
    assert remote_id is not None
    calls: list[ServiceCall] = []

    async def _capture(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("remote", "send_command", _capture)
    assert await async_exit_tizen_app(hass, FRAME, power_off=False) is True
    assert len(calls) == 1
    assert calls[0].data["entity_id"] == remote_id
    assert calls[0].data["command"] == ["KEY_HOME"]
    with patch(
        "custom_components.spinjam.tizen_display.async_power_off_display",
        new_callable=AsyncMock,
        return_value=True,
    ) as power:
        assert await async_exit_tizen_app(hass, FRAME, power_off=True) is True
    power.assert_awaited_once()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_exit_skips_home_when_the_device_has_no_remote(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    assert _link_frame_device(hass, with_remote=False) is None
    calls: list[ServiceCall] = []

    async def _capture(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("remote", "send_command", _capture)
    with caplog.at_level("WARNING"):
        assert await async_exit_tizen_app(hass, FRAME, power_off=False) is True
    assert calls == []
    assert not [rec for rec in caplog.records if rec.levelname == "WARNING"]


@pytest.mark.asyncio
async def test_platforms_cast_and_samsung_are_displays(hass: HomeAssistant) -> None:
    _register(hass, CAST, "cast")
    _register(hass, FRAME, "samsungtv")
    _register(hass, "media_player.example_speaker", "sonos")
    assert display_platform(hass, CAST) == "cast"
    assert display_platform(hass, FRAME) == "samsungtv"
    assert display_platform(hass, "media_player.example_speaker") == "unsupported"
    assert display_platform(hass, "media_player.not_registered") == "unknown"
    assert unsupported_displays(
        hass, [CAST, FRAME, "media_player.example_speaker", "media_player.not_registered"]
    ) == ["media_player.example_speaker"]


@pytest.mark.asyncio
async def test_start_launches_the_tizen_app_for_a_samsung_tv(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_tizen_start", **{CONF_TIZEN_APP_ID: APP_ID})
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    events: list[dict] = []
    hass.bus.async_listen(EVENT_SPINJAM_START, lambda event: events.append(event.data))
    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ) as launch,
        patch(
            "custom_components.spinjam.coordinator.async_show_now_playing",
            new_callable=AsyncMock,
        ) as show,
    ):
        target = await coordinator.async_start(FRAME)
        await hass.async_block_till_done()
    assert target == FRAME
    assert coordinator.cast_active is True
    launch.assert_awaited()
    assert launch.await_args.args[1:] == (FRAME, APP_ID)
    show.assert_not_awaited()
    assert events[-1]["display"] == FRAME
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_art_mode_start_skips_the_app_and_keeps_cast_on(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_art_only_start",
        **{
            CONF_FRAME_ART_MODE: True,
            CONF_TIZEN_APP_ID: APP_ID,
            CONF_LYRICS_ENABLED: True,
        },
    )
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    await coordinator.async_set_lyrics_enabled(False)
    coordinator._current_artwork_url = lambda: "https://example.com/cover.jpg"  # type: ignore[method-assign]
    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ) as launch,
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new_callable=AsyncMock,
            return_value="MY-1",
        ) as push,
    ):
        await coordinator.async_start(FRAME)
        await hass.async_block_till_done()
        assert coordinator.cast_active is True
        launch.assert_not_awaited()
        push.assert_awaited()
        assert push.await_args.args[1] == FRAME
        assert coordinator._frame_art_active is True  # noqa: SLF001

        with patch(
            "custom_components.spinjam.coordinator.async_set_artmode",
            new_callable=AsyncMock,
            return_value=True,
        ):
            await coordinator.async_set_lyrics_enabled(True)
            await hass.async_block_till_done()
        launch.assert_awaited()
        assert launch.await_args.args[1:] == (FRAME, APP_ID)
        assert coordinator.cast_active is True
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_art_mode_start_stays_on_without_a_tizen_app_id(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_art_only_no_app",
        **{CONF_FRAME_ART_MODE: True, CONF_LYRICS_ENABLED: True},
    )
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    await coordinator.async_set_lyrics_enabled(False)
    with patch(
        "custom_components.spinjam.coordinator.async_launch_tizen_app",
        new_callable=AsyncMock,
        return_value=False,
    ) as launch:
        await coordinator.async_start(FRAME)
        await hass.async_block_till_done()
    launch.assert_not_awaited()
    assert coordinator.cast_active is True
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_frame_art_with_lyrics_on_still_launches_the_tizen_app(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_art_lyrics_on",
        **{
            CONF_FRAME_ART_MODE: True,
            CONF_TIZEN_APP_ID: APP_ID,
            CONF_LYRICS_ENABLED: True,
        },
    )
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    with patch(
        "custom_components.spinjam.coordinator.async_launch_tizen_app",
        new_callable=AsyncMock,
        return_value=True,
    ) as launch:
        await coordinator.async_start(FRAME)
        await hass.async_block_till_done()
    launch.assert_awaited()
    assert launch.await_args.args[1:] == (FRAME, APP_ID)
    assert coordinator.cast_active is True
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_registered_cast_display_still_uses_lovelace(hass: HomeAssistant) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_cast_still",
        **{CONF_DISPLAYS: [CAST]},
    )
    entry.add_to_hass(hass)
    _register(hass, CAST, "cast")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
        ) as launch,
        patch(
            "custom_components.spinjam.coordinator.async_wake_display",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "custom_components.spinjam.coordinator.async_show_now_playing",
            new_callable=AsyncMock,
            return_value=True,
        ) as show,
        patch(
            "custom_components.spinjam.coordinator.async_wait_for_lovelace_app",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        await coordinator.async_start(CAST)
        await hass.async_block_till_done()
    show.assert_awaited()
    launch.assert_not_awaited()
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_missing_tizen_app_id_turns_the_switch_back_off(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_tizen_missing_id")
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator.async_request_refresh = AsyncMock()  # type: ignore[method-assign]
    with patch(
        "custom_components.spinjam.coordinator.async_show_now_playing",
        new_callable=AsyncMock,
    ) as show:
        await coordinator.async_start(FRAME)
        await hass.async_block_till_done()
    show.assert_not_awaited()
    assert coordinator.cast_active is False
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_stop_on_samsung_sends_home_and_does_not_end_cast(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_tizen_stop")
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    with (
        patch(
            "custom_components.spinjam.coordinator.async_exit_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ) as leave,
        patch(
            "custom_components.spinjam.coordinator.async_end_cast",
            new_callable=AsyncMock,
        ) as end_cast,
    ):
        await coordinator.async_stop()
    leave.assert_awaited_once()
    assert leave.await_args.kwargs["power_off"] is False
    end_cast.assert_not_awaited()
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_samsung_stop_can_power_off_when_asked(hass: HomeAssistant) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_tizen_power",
        **{CONF_POWER_OFF_DISPLAY_ON_STOP: True},
    )
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    with patch(
        "custom_components.spinjam.coordinator.async_exit_tizen_app",
        new_callable=AsyncMock,
        return_value=True,
    ) as leave:
        await coordinator.async_stop()
    assert leave.await_args.kwargs["power_off"] is True
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_recast_interval_does_not_relaunch_samsung(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_tizen_recast", **{CONF_TIZEN_APP_ID: APP_ID})
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    with (
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
        ) as launch,
        patch(
            "custom_components.spinjam.coordinator.async_show_now_playing",
            new_callable=AsyncMock,
        ) as show,
    ):
        await coordinator._async_recast_tick()  # noqa: SLF001
    launch.assert_not_awaited()
    show.assert_not_awaited()
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_frame_art_stays_off_unless_the_option_is_on(hass: HomeAssistant) -> None:
    entry = _entry(unique_id=f"{DOMAIN}_art_off")
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    assert coordinator.frame_art_mode is False
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    with patch(
        "custom_components.spinjam.coordinator.async_push_cover",
        new_callable=AsyncMock,
    ) as push:
        await coordinator.async_set_lyrics_enabled(False)
        await hass.async_block_till_done()
    push.assert_not_awaited()
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_frame_art_uploads_when_lyrics_are_off_and_leaves_when_on(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        unique_id=f"{DOMAIN}_art_on",
        **{
            CONF_FRAME_ART_MODE: True,
            CONF_TIZEN_APP_ID: APP_ID,
            CONF_LYRICS_ENABLED: True,
        },
    )
    entry.add_to_hass(hass)
    _register(hass, FRAME, "samsungtv")
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    coordinator.data = replace(
        coordinator.data, artwork_hd="https://example.com/cover.jpg"
    )
    with (
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new_callable=AsyncMock,
            return_value="MY-1",
        ) as push,
    ):
        await coordinator.async_set_lyrics_enabled(False)
        await hass.async_block_till_done()
    push.assert_awaited()
    assert push.await_args.args[1] == FRAME
    assert push.await_args.args[2] == b"\xff\xd8\xff\x00"
    assert coordinator._frame_art_active is True  # noqa: SLF001

    with (
        patch(
            "custom_components.spinjam.coordinator.async_set_artmode",
            new_callable=AsyncMock,
            return_value=True,
        ) as artmode,
        patch(
            "custom_components.spinjam.coordinator.async_launch_tizen_app",
            new_callable=AsyncMock,
            return_value=True,
        ) as launch,
    ):
        await coordinator.async_set_lyrics_enabled(True)
        await hass.async_block_till_done()
    artmode.assert_awaited()
    assert artmode.await_args.args[1:] == (FRAME, False)
    launch.assert_awaited()
    assert launch.await_args.args[1:] == (FRAME, APP_ID)
    assert coordinator._frame_art_active is False  # noqa: SLF001
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_art_host_comes_from_the_samsung_config_entry(hass: HomeAssistant) -> None:
    tv = MockConfigEntry(
        domain="samsungtv",
        data={"host": "frame.example", "token": "test-token"},
        unique_id="frame-entry",
    )
    tv.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame_link",
        suggested_object_id="example_frame",
        config_entry=tv,
    )
    assert samsungtv_host_and_token(hass, FRAME) == ("frame.example", "test-token")

    bare = MockConfigEntry(
        domain="samsungtv",
        data={"host": "frame.example"},
        unique_id="frame-no-token",
    )
    bare.add_to_hass(hass)
    registry.async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame_notoken",
        suggested_object_id="example_frame_notoken",
        config_entry=bare,
    )
    assert samsungtv_host_and_token(hass, "media_player.example_frame_notoken") is None
