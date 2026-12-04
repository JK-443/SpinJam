"""Optional Samsung Frame Art Mode.

Off unless the user turns the option on. The television host and websocket
token come from the Samsung TV config entry that owns the selected
media_player. ``samsungtvws`` (and its rename, ``samsungframetv``) is imported
only when an upload or art-mode change actually runs. Neither package is a
manifest requirement.

Album art is fitted to a 3840x2160 baseline JPEG before upload. A missing
library, a missing token, or a TV that does not support Art Mode logs a
warning and skips the upload. This does not start a pairing popup.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from io import BytesIO
import logging
import threading
from typing import Any

from aiohttp import ClientError, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import FRAME_ART_SOCKET_TIMEOUT_SEC, FRAME_ART_TIMEOUT_SEC

_LOGGER = logging.getLogger(__name__)

_ART_PORT = 8002
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_FETCH_TIMEOUT = ClientTimeout(total=10, connect=3, sock_read=8)
_MISSING_LIBRARY_LOGGED = False

# Frame panels want a full-HD canvas. Progressive JPEGs and the library's
# default shadowbox matte are what leave a half-drawn picture.
FRAME_CANVAS_WIDTH = 3840
FRAME_CANVAS_HEIGHT = 2160
FRAME_JPEG_MAX_BYTES = 2 * 1024 * 1024
_JPEG_QUALITY_START = 90
_JPEG_QUALITY_FLOOR = 40
_JPEG_QUALITY_STEP = 5
_PREPARED_CACHE_MAX = 8
_BACKGROUND_DIM = 0.6
_BLUR_RADIUS = 16

# 15s, 30s, 60s, … capped at 5 minutes.
_BACKOFF_START_SEC = 15.0
_BACKOFF_CAP_SEC = 300.0

_PREPARED: OrderedDict[str, bytes] = OrderedDict()
_GUARD = threading.Lock()
_IN_FLIGHT: set[str] = set()
_SOCKET_BUSY: set[str] = set()
_LAST_ERROR: str | None = None


class _MissingLibrary:
    """Sentinel: the optional art package is not installed."""


_MISSING_LIBRARY = _MissingLibrary()


def frame_art_backoff_seconds(failures: int) -> float:
    """Delay before another try. ``failures`` is 1 on the first miss."""
    if failures < 1:
        return 0.0
    delay = _BACKOFF_START_SEC * (2 ** (failures - 1))
    return min(_BACKOFF_CAP_SEC, delay)


def frame_art_blocked(entity_id: str) -> bool:
    """True when this TV already has an art task or a socket call running."""
    with _GUARD:
        return entity_id in _IN_FLIGHT or entity_id in _SOCKET_BUSY


def begin_frame_art(entity_id: str) -> bool:
    """Reserve ``entity_id``. False when a job is already reserved or running."""
    with _GUARD:
        if entity_id in _IN_FLIGHT or entity_id in _SOCKET_BUSY:
            return False
        _IN_FLIGHT.add(entity_id)
        return True


def end_frame_art(entity_id: str | None) -> None:
    """Drop the task reservation. A socket call still in a thread keeps the block."""
    if not entity_id:
        return
    with _GUARD:
        _IN_FLIGHT.discard(entity_id)


def _discard_executor_result(job: asyncio.Future) -> None:
    """Mark an executor future retrieved after the wait has moved on."""
    if not job.cancelled():
        job.exception()


def _mark_socket(entity_id: str, busy: bool) -> None:
    with _GUARD:
        if busy:
            _SOCKET_BUSY.add(entity_id)
        else:
            _SOCKET_BUSY.discard(entity_id)


def _remember(message: str) -> None:
    global _LAST_ERROR
    _LAST_ERROR = message


def clear_frame_art_error() -> None:
    """Drop the error recorded by the previous art call."""
    global _LAST_ERROR
    _LAST_ERROR = None


def take_frame_art_error() -> str | None:
    """Return and clear the error from the art call that just finished."""
    global _LAST_ERROR
    message = _LAST_ERROR
    _LAST_ERROR = None
    return message


def _report(warn: bool, message: str, *args: Any, exc_info: bool = False) -> None:
    """Remember ``message`` and log it once when the caller asked for a warning."""
    global _LAST_ERROR
    _LAST_ERROR = message % args if args else message
    if warn:
        _LOGGER.warning(message, *args, exc_info=exc_info)
    else:
        _LOGGER.debug(message, *args, exc_info=exc_info)


def clear_prepared_cache() -> None:
    """Drop prepared JPEGs. Tests use this so one URL does not leak into the next."""
    _PREPARED.clear()


def _cache_get(url: str) -> bytes | None:
    cached = _PREPARED.get(url)
    if cached is None:
        return None
    _PREPARED.move_to_end(url)
    return cached


def _cache_put(url: str, data: bytes) -> None:
    _PREPARED[url] = data
    _PREPARED.move_to_end(url)
    while len(_PREPARED) > _PREPARED_CACHE_MAX:
        _PREPARED.popitem(last=False)


def image_file_type(data: bytes) -> str | None:
    """Return ``JPEG`` or ``PNG`` when ``data`` looks like that image."""
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    return None


def _flatten_to_rgb(image: Any) -> Any:
    """Composite alpha onto black and return an RGB image that owns its pixels."""
    from PIL import Image

    if image.mode == "RGBA":
        background = Image.new("RGB", image.size, (0, 0, 0))
        background.paste(image, mask=image.getchannel("A"))
        return background
    if image.mode in ("LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    ):
        return _flatten_to_rgb(image.convert("RGBA"))
    if image.mode == "RGB":
        return image.copy()
    return image.convert("RGB")


def _resize(image: Any, width: int, height: int) -> Any:
    from PIL import Image

    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    return image.resize((width, height), resampling)


def _scale_to_cover(image: Any, width: int, height: int) -> Any:
    """Scale ``image`` so it covers ``width`` x ``height``, then center-crop."""
    scale = max(width / image.width, height / image.height)
    resized = _resize(
        image,
        max(1, round(image.width * scale)),
        max(1, round(image.height * scale)),
    )
    left = max(0, (resized.width - width) // 2)
    top = max(0, (resized.height - height) // 2)
    return resized.crop((left, top, left + width, top + height))


def _compose_frame_canvas(image: Any) -> Any:
    """Blurred, dimmed fill with the cover centered at the full canvas height."""
    from PIL import Image, ImageEnhance, ImageFilter

    background = _scale_to_cover(image, FRAME_CANVAS_WIDTH, FRAME_CANVAS_HEIGHT)
    # Blur a small copy. A Gaussian filter on the 4K frame is the same look
    # and much slower on the Home Assistant host.
    small_w = 480
    small_h = 270
    blurred = _resize(background, small_w, small_h).filter(
        ImageFilter.GaussianBlur(radius=_BLUR_RADIUS)
    )
    background = _resize(blurred, FRAME_CANVAS_WIDTH, FRAME_CANVAS_HEIGHT)
    background = ImageEnhance.Brightness(background).enhance(_BACKGROUND_DIM)

    scale = FRAME_CANVAS_HEIGHT / image.height
    cover_w = max(1, round(image.width * scale))
    cover = _resize(image, cover_w, FRAME_CANVAS_HEIGHT)
    if cover_w > FRAME_CANVAS_WIDTH:
        left = (cover_w - FRAME_CANVAS_WIDTH) // 2
        cover = cover.crop((left, 0, left + FRAME_CANVAS_WIDTH, FRAME_CANVAS_HEIGHT))
        cover_w = FRAME_CANVAS_WIDTH
    x = (FRAME_CANVAS_WIDTH - cover_w) // 2
    background.paste(cover, (x, 0))
    return background


def _encode_baseline_jpeg(image: Any, *, max_bytes: int | None = None) -> bytes:
    """Baseline JPEG, quality 90, stepping down until it fits ``max_bytes``."""
    limit = FRAME_JPEG_MAX_BYTES if max_bytes is None else max_bytes
    quality = _JPEG_QUALITY_START
    data = b""
    while True:
        buffer = BytesIO()
        image.save(
            buffer,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=False,
        )
        data = buffer.getvalue()
        if len(data) <= limit or quality <= _JPEG_QUALITY_FLOOR:
            return data
        quality -= _JPEG_QUALITY_STEP


def prepare_frame_jpeg(data: bytes) -> bytes:
    """Fit ``data`` to the Frame canvas and return a baseline JPEG.

    Runs in an executor. Alpha is flattened onto black. The canvas is a
    darkened, blurred scale-to-cover copy, with the artwork centered at the
    full 2160-pixel height.
    """
    from PIL import Image, ImageOps

    with Image.open(BytesIO(data)) as incoming:
        upright = ImageOps.exif_transpose(incoming) or incoming
        try:
            rgb = _flatten_to_rgb(upright)
            rgb.load()
        finally:
            if upright is not incoming:
                upright.close()
    try:
        canvas = _compose_frame_canvas(rgb)
        try:
            return _encode_baseline_jpeg(canvas)
        finally:
            canvas.close()
    finally:
        rgb.close()


def load_tv_client() -> Any | None:
    """Return the SamsungTVWS class, or None when neither package is installed."""
    for module_name in ("samsungtvws", "samsungframetv"):
        try:
            module = __import__(module_name, fromlist=["SamsungTVWS"])
        except ImportError:
            continue
        client = getattr(module, "SamsungTVWS", None)
        if client is not None:
            return client
    return None


def warn_missing_library() -> None:
    """Log once that Art Mode was requested without the optional package."""
    global _MISSING_LIBRARY_LOGGED
    if _MISSING_LIBRARY_LOGGED:
        return
    _MISSING_LIBRARY_LOGGED = True
    _LOGGER.warning(
        "Frame Art Mode is on, but neither samsungtvws nor samsungframetv "
        "is installed; skipping album-art upload"
    )


def samsungtv_host_and_token(
    hass: HomeAssistant, entity_id: str
) -> tuple[str, str] | None:
    """Host and token from the samsungtv config entry that owns ``entity_id``.

    Both values are whatever that integration stored. No address is assumed.
    Returns None when the entity is not a Samsung TV entry, or when that
    entry has no host or no websocket token. A missing token means we will
    not open a new pairing prompt.
    """
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity is None or not entity.config_entry_id:
        return None
    entry = hass.config_entries.async_get_entry(entity.config_entry_id)
    if entry is None or entry.domain != "samsungtv":
        return None
    data = dict(entry.data or {})
    host = data.get("host")
    token = data.get("token")
    if not host or not token:
        return None
    return str(host), str(token)


def _absolute_artwork_url(hass: HomeAssistant, url: str) -> str | None:
    value = str(url or "").strip()
    if value.startswith(("http://", "https://")):
        return value
    if not value.startswith("/"):
        return None
    try:
        from homeassistant.helpers.network import get_url

        base = get_url(hass)
    except Exception:  # noqa: BLE001 — internal URL may be unset
        return None
    return str(base).rstrip("/") + value


def _close_client(tv: Any) -> None:
    closer = getattr(tv, "close", None)
    if not callable(closer):
        return
    try:
        closer()
    except Exception:  # noqa: BLE001 — closing a failed socket is best-effort
        _LOGGER.debug("Closing the Frame art connection failed", exc_info=True)


def _set_artmode(art: Any, on: bool) -> None:
    """Call set_artmode with a bool, then the older ``on`` / ``off`` strings."""
    try:
        art.set_artmode(on)
    except TypeError:
        art.set_artmode("on" if on else "off")


def _content_ids(previous_id: str | list[str] | None) -> list[str]:
    if previous_id is None:
        return []
    if isinstance(previous_id, str):
        text = previous_id.strip()
        return [text] if text else []
    found: list[str] = []
    for item in previous_id:
        text = str(item or "").strip()
        if text and text not in found:
            found.append(text)
    return found


def _delete_previous(art: Any, content_ids: list[str]) -> list[str]:
    """Remove ``content_ids`` from My Photos.

    Uses ``delete_list`` when the installed library has it, then ``delete``.
    Ids that could not be removed are returned so they stay tracked. A missing
    method is skipped with no warning.
    """
    pending = [item for item in content_ids if item]
    if not pending:
        return []
    delete_list = getattr(art, "delete_list", None)
    if callable(delete_list):
        try:
            delete_list(list(pending))
            return []
        except TypeError:
            _LOGGER.debug("Frame art delete_list rejected the id list", exc_info=True)
        except Exception:  # noqa: BLE001 — fall through to delete one by one
            _LOGGER.debug("Frame art delete_list failed", exc_info=True)
    delete = getattr(art, "delete", None)
    if not callable(delete):
        return pending
    remaining: list[str] = []
    for content_id in pending:
        try:
            delete(content_id)
        except TypeError:
            try:
                delete([content_id])
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Could not remove a previous Frame upload", exc_info=True)
                remaining.append(content_id)
        except Exception:  # noqa: BLE001 — leaving the previous upload is acceptable
            _LOGGER.debug("Could not remove a previous Frame upload", exc_info=True)
            remaining.append(content_id)
    return remaining


def _content_id(uploaded: Any) -> str | None:
    if uploaded is None:
        return None
    if isinstance(uploaded, dict):
        value = uploaded.get("content_id") or uploaded.get("id")
        return str(value) if value else None
    text = str(uploaded).strip()
    return text or None


def _upload_image(art: Any, image: bytes, file_type: str) -> Any:
    """Upload with no matte. Older builds reject ``portrait_matte``, then ``matte``."""
    try:
        return art.upload(
            image,
            file_type=file_type,
            matte="none",
            portrait_matte="none",
        )
    except TypeError:
        try:
            return art.upload(image, file_type=file_type, matte="none")
        except TypeError:
            return art.upload(image, file_type=file_type)


def _open_art(client_cls: Any, host: str, token: str) -> Any:
    """Open the art websocket. Pass a socket timeout when the client accepts one.

    ``samsungtvws`` 3.0 (bundled with Home Assistant's samsungtv integration)
    is ``SamsungTVWS(host, token=None, token_file=None, port=8001, ...)``.
    A positional port is bound to ``token`` and then raises
    ``TypeError: got multiple values for argument 'token'``. Keywords only.

    The same 3.0 art API accepts the calls in :func:`push_cover_sync`:
    ``supported()``, ``upload(data, file_type=, matte=, portrait_matte=)``,
    ``select_image(content_id, show=True)``, ``set_artmode(True)``,
    ``delete(content_id)``, and ``delete_list([content_id])``.

    ``samsungtvws`` connects synchronously. Without a timeout that connect
    can block the worker thread until the TV answers. The timeout has to be
    long enough for a 4K JPEG; 10 seconds is what produced the read timeouts.
    """
    try:
        return client_cls(
            host,
            token=token,
            port=_ART_PORT,
            name="SpinJam",
            timeout=FRAME_ART_SOCKET_TIMEOUT_SEC,
        )
    except TypeError:
        return client_cls(host, token=token, port=_ART_PORT, name="SpinJam")


def push_cover_sync(
    client_cls: Any,
    host: str,
    token: str,
    image: bytes,
    file_type: str,
    previous_id: str | list[str] | None = None,
    *,
    warn: bool = True,
) -> str | None:
    """Upload ``image``, show it, and turn Art Mode on. Runs in an executor.

    When ``previous_id`` is a list, it is updated in place to the ids still
    on the TV (the new upload, plus any older one that could not be deleted).
    """
    tv = _open_art(client_cls, host, token)
    try:
        art = tv.art()
        supported = art.supported()
        if supported is False or supported is None:
            _report(
                warn,
                "Frame Art Mode skipped: this Samsung TV did not report Art Mode support",
            )
            return None
        try:
            uploaded = _upload_image(art, image, file_type)
        except TypeError:
            _report(warn, "Frame Art Mode upload was rejected by the art library")
            return None
        content_id = _content_id(uploaded)
        if not content_id:
            _report(warn, "Frame Art Mode upload did not return an art id")
            return None
        try:
            art.select_image(content_id, show=True)
        except TypeError:
            art.select_image(content_id)
        _set_artmode(art, True)
        tracked = previous_id if isinstance(previous_id, list) else None
        remaining = _delete_previous(
            art, [item for item in _content_ids(previous_id) if item != content_id]
        )
        if tracked is not None:
            tracked[:] = [*remaining, content_id]
        return content_id
    except Exception as err:  # noqa: BLE001 — TV socket, token, or art API
        _report(warn, "Frame Art Mode upload failed: %s", err, exc_info=True)
        return None
    finally:
        _close_client(tv)


def set_artmode_sync(client_cls: Any, host: str, token: str, on: bool) -> bool:
    """Turn Art Mode on or off. Runs in an executor."""
    tv = _open_art(client_cls, host, token)
    try:
        _set_artmode(tv.art(), on)
        return True
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Frame Art Mode switch failed: %s", err)
        return False
    finally:
        _close_client(tv)


async def async_fetch_artwork(
    hass: HomeAssistant, url: str, *, warn: bool = True
) -> tuple[bytes, str] | None:
    """Download album art and fit it to a Frame JPEG.

    The prepared bytes are cached by ``url`` so the same track is not encoded
    again. Returns the JPEG bytes and the file type ``JPEG``.
    """
    cached = _cache_get(url)
    if cached is not None:
        return cached, "JPEG"
    absolute = _absolute_artwork_url(hass, url)
    if not absolute:
        _report(warn, "Frame Art Mode skipped: album art URL is not fetchable")
        return None
    session = async_get_clientsession(hass)
    try:
        async with session.get(absolute, timeout=_FETCH_TIMEOUT) as response:
            if response.status != 200:
                _report(
                    warn,
                    "Frame Art Mode skipped: album art request returned %s",
                    response.status,
                )
                return None
            data = await response.content.read(_MAX_IMAGE_BYTES + 1)
    except (ClientError, TimeoutError, OSError) as err:
        _report(
            warn,
            "Frame Art Mode skipped: could not download album art (%s)",
            type(err).__name__,
        )
        return None
    if len(data) > _MAX_IMAGE_BYTES:
        _report(warn, "Frame Art Mode skipped: album art is too large")
        return None
    kind = image_file_type(data)
    if kind is None:
        _report(warn, "Frame Art Mode skipped: album art is not JPEG or PNG")
        return None
    try:
        prepared = await hass.async_add_executor_job(prepare_frame_jpeg, data)
    except Exception as err:  # noqa: BLE001 — a bad image must not escape
        _report(
            warn,
            "Frame Art Mode skipped: could not prepare album art (%s)",
            type(err).__name__,
        )
        return None
    if not prepared:
        _report(warn, "Frame Art Mode skipped: prepared album art was empty")
        return None
    _cache_put(url, prepared)
    return prepared, "JPEG"


async def _async_with_tv(
    hass: HomeAssistant,
    entity_id: str,
    worker: Any,
    *,
    warn: bool = True,
) -> Any:
    connection = samsungtv_host_and_token(hass, entity_id)
    if connection is None:
        _report(
            warn,
            "Frame Art Mode skipped for %s: the Samsung TV integration "
            "has no stored websocket token",
            entity_id,
        )
        return None
    host, token = connection

    def _run() -> Any:
        # Import and the websocket both do blocking I/O. Keep them off the loop.
        # The flag stays set if the wait above times out, so a new job is not
        # started while this thread is still inside art.upload.
        _mark_socket(entity_id, True)
        try:
            client = load_tv_client()
            if client is None:
                return _MISSING_LIBRARY
            return worker(client, host, token)
        finally:
            _mark_socket(entity_id, False)

    job = hass.async_add_executor_job(_run)
    # If the wait ends first, the worker is still running. Reading the
    # exception later keeps asyncio from logging an abandoned future.
    job.add_done_callback(_discard_executor_result)
    try:
        done, _pending = await asyncio.wait({job}, timeout=FRAME_ART_TIMEOUT_SEC)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a failed TV socket must not escape
        _report(warn, "Frame Art Mode failed for %s", entity_id, exc_info=True)
        return None
    if job not in done:
        _report(warn, "Frame Art Mode timed out talking to %s", entity_id)
        return None
    try:
        result = job.result()
    except Exception:  # noqa: BLE001
        _report(warn, "Frame Art Mode failed for %s", entity_id, exc_info=True)
        return None
    if result is _MISSING_LIBRARY:
        message = (
            "Frame Art Mode is on, but neither samsungtvws nor samsungframetv "
            "is installed; skipping album-art upload"
        )
        if warn:
            warn_missing_library()
        else:
            # The coordinator logs one warning for the streak.
            _remember(message)
        return None
    return result


async def async_push_cover(
    hass: HomeAssistant,
    entity_id: str,
    image: bytes,
    file_type: str,
    previous_id: str | list[str] | None,
    *,
    warn: bool = True,
) -> str | None:
    """Upload a cover to the Frame that owns ``entity_id`` and show it."""

    def _run(client: Any, host: str, token: str) -> str | None:
        return push_cover_sync(
            client,
            host,
            token,
            image,
            file_type,
            previous_id,
            warn=warn,
        )

    return await _async_with_tv(hass, entity_id, _run, warn=warn)


async def async_set_artmode(hass: HomeAssistant, entity_id: str, on: bool) -> bool:
    """Turn Art Mode on or off for the Frame that owns ``entity_id``."""

    def _run(client: Any, host: str, token: str) -> bool:
        return set_artmode_sync(client, host, token, on)

    result = await _async_with_tv(hass, entity_id, _run)
    return bool(result)
