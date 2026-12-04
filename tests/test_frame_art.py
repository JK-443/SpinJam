"""Frame Art image prep, upload arguments, single-flight, and backoff."""

from __future__ import annotations

import asyncio
from io import BytesIO
import logging
import random
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("PIL")

from PIL import Image
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.spinjam.const import (
    CONF_DISPLAYS,
    CONF_FRAME_ART_MODE,
    CONF_LYRICS_ENABLED,
    CONF_SOURCE_PLAYERS,
    DOMAIN,
)
from custom_components.spinjam.coordinator import SpinJamCoordinator
from custom_components.spinjam.frame_art import (
    FRAME_CANVAS_HEIGHT,
    FRAME_CANVAS_WIDTH,
    FRAME_JPEG_MAX_BYTES,
    async_fetch_artwork,
    frame_art_backoff_seconds,
    frame_art_blocked,
    prepare_frame_jpeg,
    push_cover_sync,
)
import custom_components.spinjam.frame_art as frame_art

FRAME = "media_player.example_frame"
COVER = "https://example.com/cover.jpg"
OTHER = "https://example.com/other.jpg"


@pytest.fixture(autouse=True)
def _reset_frame_art_state() -> None:
    frame_art.clear_prepared_cache()
    frame_art.clear_frame_art_error()
    frame_art._MISSING_LIBRARY_LOGGED = False  # noqa: SLF001
    with frame_art._GUARD:  # noqa: SLF001
        frame_art._IN_FLIGHT.clear()  # noqa: SLF001
        frame_art._SOCKET_BUSY.clear()  # noqa: SLF001
    yield
    frame_art.clear_prepared_cache()
    with frame_art._GUARD:  # noqa: SLF001
        frame_art._IN_FLIGHT.clear()  # noqa: SLF001
        frame_art._SOCKET_BUSY.clear()  # noqa: SLF001


def _encoded(image: Image.Image, fmt: str, **kwargs: object) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def _is_progressive(data: bytes) -> bool:
    """True when a JPEG uses a progressive SOF2 marker."""
    index = 2
    while index + 1 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        while index < len(data) and data[index] == 0xFF:
            index += 1
        if index >= len(data):
            break
        marker = data[index]
        index += 1
        if marker == 0xC2:
            return True
        if marker == 0xC0:
            return False
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            break
        length = int.from_bytes(data[index : index + 2], "big")
        if length < 2:
            break
        index += length
    return False


def _assert_frame_jpeg(data: bytes) -> Image.Image:
    assert data.startswith(b"\xff\xd8\xff")
    assert not _is_progressive(data)
    assert len(data) <= FRAME_JPEG_MAX_BYTES
    opened = Image.open(BytesIO(data))
    assert opened.format == "JPEG"
    assert opened.size == (FRAME_CANVAS_WIDTH, FRAME_CANVAS_HEIGHT)
    assert opened.mode == "RGB"
    assert opened.info.get("progressive") in (None, False)
    return opened


def test_prepare_frame_jpeg_fits_a_square_cover() -> None:
    raw = _encoded(Image.new("RGB", (2400, 2400), (200, 20, 20)), "PNG")
    prepared = prepare_frame_jpeg(raw)
    opened = _assert_frame_jpeg(prepared)
    # The sharp cover is centered. Baseline JPEG rounding can move a channel by 1.
    center = opened.getpixel((FRAME_CANVAS_WIDTH // 2, FRAME_CANVAS_HEIGHT // 2))
    assert all(abs(actual - expected) <= 2 for actual, expected in zip(center, (200, 20, 20)))
    corner = opened.getpixel((0, 0))
    assert corner[0] < center[0] - 40


def test_prepare_frame_jpeg_flattens_png_alpha() -> None:
    raw = _encoded(Image.new("RGBA", (800, 800), (200, 0, 0, 128)), "PNG")
    opened = _assert_frame_jpeg(prepare_frame_jpeg(raw))
    center = opened.getpixel((FRAME_CANVAS_WIDTH // 2, FRAME_CANVAS_HEIGHT // 2))
    assert 80 <= center[0] <= 120
    assert center[1] == 0
    assert center[2] == 0
    corner = opened.getpixel((0, 0))
    assert corner[0] < center[0]


def test_prepare_frame_jpeg_writes_baseline_from_a_progressive_source() -> None:
    raw = _encoded(
        Image.new("RGB", (640, 640), (8, 16, 32)),
        "JPEG",
        quality=80,
        progressive=True,
    )
    assert _is_progressive(raw)
    prepared = prepare_frame_jpeg(raw)
    _assert_frame_jpeg(prepared)
    assert not _is_progressive(prepared)


def test_encoder_steps_quality_down_until_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(frame_art, "FRAME_JPEG_MAX_BYTES", 1)
    image = Image.new("RGB", (48, 48))
    pixels = image.load()
    assert pixels is not None
    rng = random.Random(1)
    for y in range(48):
        for x in range(48):
            pixels[x, y] = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
    qualities: list[int] = []
    original = Image.Image.save

    def _spy(self: Image.Image, fp: object, format: str | None = None, **kwargs: object) -> None:
        quality = kwargs.get("quality")
        assert isinstance(quality, int)
        qualities.append(quality)
        assert kwargs.get("progressive") is False
        original(self, fp, format=format, **kwargs)

    monkeypatch.setattr(Image.Image, "save", _spy)
    data = frame_art._encode_baseline_jpeg(image)  # noqa: SLF001
    assert qualities[0] == 90
    assert qualities[-1] == 40
    assert qualities == list(range(90, 35, -5))
    assert data.startswith(b"\xff\xd8\xff")
    assert not _is_progressive(data)


class _Art:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] | None = None
        self.deleted: object = None
        self.deleted_list: list[str] | None = None
        self.delete_calls = 0

    def supported(self) -> bool:
        return True

    def upload(self, data: bytes, **kwargs: object) -> str:
        self.kwargs = {"bytes": data, **kwargs}
        return "MY-9"

    def select_image(self, content_id: str, show: bool = True) -> None:
        return None

    def set_artmode(self, mode: bool | str) -> None:
        return None

    def delete(self, content_id: str) -> bool:
        self.delete_calls += 1
        self.deleted = content_id
        return True

    def delete_list(self, content_ids: list[str]) -> None:
        self.deleted_list = list(content_ids)


class _Client:
    def __init__(self, host: str, **kwargs: object) -> None:
        self.host = host
        self.kwargs = kwargs
        self.art_api = _Art()
        self.closed = False

    def art(self) -> _Art:
        return self.art_api

    def close(self) -> None:
        self.closed = True


def test_upload_sends_no_matte_and_no_portrait_matte() -> None:
    created: dict[str, _Client] = {}

    class _Recording(_Client):
        def __init__(self, host: str, **kwargs: object) -> None:
            super().__init__(host, **kwargs)
            created["client"] = self

    assert (
        push_cover_sync(
            _Recording, "frame.example", "test-token", b"\xff\xd8\xff\x00", "JPEG", "MY-0"
        )
        == "MY-9"
    )
    art = created["client"].art_api
    assert art.kwargs == {
        "bytes": b"\xff\xd8\xff\x00",
        "file_type": "JPEG",
        "matte": "none",
        "portrait_matte": "none",
    }
    # delete_list is preferred when the library has it.
    assert art.deleted_list == ["MY-0"]
    assert art.delete_calls == 0
    assert created["client"].closed is True


def test_upload_drops_portrait_matte_then_matte_on_type_error() -> None:
    held: dict[str, _Art] = {}

    class _NoPortrait(_Art):
        def upload(  # type: ignore[override]
            self,
            data: bytes,
            file_type: str = "png",
            matte: str = "shadowbox_polar",
        ) -> str:
            self.kwargs = {"file_type": file_type, "matte": matte}
            return "MY-4"

    class _NoMatte(_Art):
        def upload(self, data: bytes, file_type: str = "png") -> str:  # type: ignore[override]
            self.kwargs = {"file_type": file_type}
            return "MY-5"

    class _PortraitClient(_Client):
        def __init__(self, host: str, **kwargs: object) -> None:
            super().__init__(host, **kwargs)
            self.art_api = _NoPortrait()
            held["portrait"] = self.art_api

    class _MatteClient(_Client):
        def __init__(self, host: str, **kwargs: object) -> None:
            super().__init__(host, **kwargs)
            self.art_api = _NoMatte()
            held["bare"] = self.art_api

    assert (
        push_cover_sync(
            _PortraitClient, "frame.example", "test-token", b"\xff\xd8\xff", "JPEG", None
        )
        == "MY-4"
    )
    assert held["portrait"].kwargs == {"file_type": "JPEG", "matte": "none"}

    assert (
        push_cover_sync(
            _MatteClient, "frame.example", "test-token", b"\xff\xd8\xff", "JPEG", None
        )
        == "MY-5"
    )
    assert held["bare"].kwargs == {"file_type": "JPEG"}


def test_delete_is_quiet_when_the_library_has_neither_method(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Keep(_Art):
        # None is not callable, so both delete paths are skipped.
        delete = None
        delete_list = None

    class _KeepClient(_Client):
        def __init__(self, host: str, **kwargs: object) -> None:
            super().__init__(host, **kwargs)
            self.art_api = _Keep()

    tracked = ["MY-0"]
    with caplog.at_level(logging.WARNING):
        assert (
            push_cover_sync(
                _KeepClient, "frame.example", "test-token", b"\xff\xd8\xff", "JPEG", tracked
            )
            == "MY-9"
        )
    assert tracked == ["MY-0", "MY-9"]
    assert not [rec for rec in caplog.records if rec.levelno >= logging.WARNING]


def test_backoff_doubles_until_five_minutes() -> None:
    assert frame_art_backoff_seconds(1) == 15
    assert frame_art_backoff_seconds(2) == 30
    assert frame_art_backoff_seconds(3) == 60
    assert frame_art_backoff_seconds(4) == 120
    assert frame_art_backoff_seconds(5) == 240
    assert frame_art_backoff_seconds(6) == 300
    assert frame_art_backoff_seconds(9) == 300


@pytest.mark.asyncio
async def test_fetch_reuses_prepared_bytes_for_the_same_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared = prepare_frame_jpeg(_encoded(Image.new("RGB", (32, 32), (1, 2, 3)), "PNG"))
    frame_art._cache_put(COVER, prepared)  # noqa: SLF001

    def _boom(_data: bytes) -> bytes:
        raise AssertionError("prepared art was encoded again")

    monkeypatch.setattr(frame_art, "prepare_frame_jpeg", _boom)

    class _Hass:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(name)

    fetched = await async_fetch_artwork(_Hass(), COVER)  # type: ignore[arg-type]
    assert fetched == (prepared, "JPEG")


def _frame_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        rec
        for rec in caplog.records
        if rec.levelno >= logging.WARNING and "Frame Art Mode" in rec.message
    ]


def _coordinator(hass: HomeAssistant) -> SpinJamCoordinator:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "SpinJam",
            CONF_SOURCE_PLAYERS: ["media_player.example_player"],
            CONF_DISPLAYS: [FRAME],
            CONF_FRAME_ART_MODE: True,
            CONF_LYRICS_ENABLED: True,
        },
        title="SpinJam",
        unique_id=f"{DOMAIN}_frame_art_retry",
    )
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "media_player",
        "samsungtv",
        "example_frame_player",
        suggested_object_id="example_frame",
    )
    coordinator = SpinJamCoordinator(hass, entry)
    coordinator._cast_active = True  # noqa: SLF001
    coordinator._cast_display = FRAME  # noqa: SLF001
    coordinator._lyrics_display_enabled = False  # noqa: SLF001
    return coordinator


@pytest.mark.asyncio
async def test_one_upload_runs_at_a_time(hass: HomeAssistant) -> None:
    coordinator = _coordinator(hass)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def _push(*_args: object, **_kwargs: object) -> str:
        calls.append("push")
        started.set()
        await release.wait()
        return "MY-4"

    with (
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new=_push,
        ),
    ):
        coordinator._maybe_schedule_frame_art(COVER, force=True)  # noqa: SLF001
        await asyncio.wait_for(started.wait(), timeout=2)
        coordinator._maybe_schedule_frame_art(COVER, force=True)  # noqa: SLF001
        coordinator._maybe_schedule_frame_art(OTHER)  # noqa: SLF001
        await asyncio.sleep(0)
        assert calls == ["push"]
        assert frame_art_blocked(FRAME)
        release.set()
        await hass.async_block_till_done()
    assert calls == ["push"]
    assert coordinator._frame_art_active is True  # noqa: SLF001
    assert not frame_art_blocked(FRAME)
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_backoff_skips_reschedule_until_the_timer_or_the_track_changes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = _coordinator(hass)
    clock = {"now": 1_000.0}
    calls: list[str] = []
    results = iter([None, "MY-1", None])

    async def _push(*_args: object, **_kwargs: object) -> str | None:
        calls.append("push")
        return next(results)

    def _monotonic() -> float:
        return clock["now"]

    with (
        patch("custom_components.spinjam.coordinator.time.monotonic", _monotonic),
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new=_push,
        ),
        caplog.at_level(logging.WARNING),
    ):
        coordinator._maybe_schedule_frame_art(COVER, force=True)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push"]
        warnings = _frame_warnings(caplog)
        assert len(warnings) == 1
        assert "next try in 15 seconds" in warnings[0].message

        clock["now"] = 1_014.0
        coordinator._maybe_schedule_frame_art(COVER)  # noqa: SLF001
        coordinator._maybe_schedule_frame_art(COVER, force=True)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push"]
        assert len(_frame_warnings(caplog)) == 1

        # A different cover is a track change, so it does not sit through the backoff.
        coordinator._maybe_schedule_frame_art(OTHER, force=True)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push", "push"]
        assert coordinator._frame_art_active is True  # noqa: SLF001

        # Success cleared the streak. The next miss warns again, once.
        coordinator._maybe_schedule_frame_art(COVER, force=True)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push", "push", "push"]
        assert len(_frame_warnings(caplog)) == 2

        clock["now"] = 1_020.0
        coordinator._maybe_schedule_frame_art(COVER)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push", "push", "push"]
        assert len(_frame_warnings(caplog)) == 2
    await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_same_url_retries_once_the_backoff_has_elapsed_without_a_second_warning(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = _coordinator(hass)
    clock = {"now": 5_000.0}
    calls: list[str] = []

    async def _push(*_args: object, **_kwargs: object) -> None:
        calls.append("push")
        return None

    def _monotonic() -> float:
        return clock["now"]

    with (
        patch("custom_components.spinjam.coordinator.time.monotonic", _monotonic),
        patch(
            "custom_components.spinjam.coordinator.async_fetch_artwork",
            new_callable=AsyncMock,
            return_value=(b"\xff\xd8\xff\x00", "JPEG"),
        ),
        patch(
            "custom_components.spinjam.coordinator.async_push_cover",
            new=_push,
        ),
        caplog.at_level(logging.DEBUG),
    ):
        coordinator._maybe_schedule_frame_art(COVER)  # noqa: SLF001
        await hass.async_block_till_done()
        coordinator._maybe_schedule_frame_art(COVER)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push"]
        warnings = [
            rec
            for rec in caplog.records
            if rec.levelno >= logging.WARNING and "Frame Art Mode" in rec.message
        ]
        assert len(warnings) == 1

        clock["now"] = 5_015.0
        coordinator._maybe_schedule_frame_art(COVER)  # noqa: SLF001
        await hass.async_block_till_done()
        assert calls == ["push", "push"]
        warnings = [
            rec
            for rec in caplog.records
            if rec.levelno >= logging.WARNING and "Frame Art Mode" in rec.message
        ]
        assert len(warnings) == 1
        assert any("attempt 2" in rec.message for rec in caplog.records)
    await coordinator.async_shutdown()
