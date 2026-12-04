from __future__ import annotations

import json
from pathlib import Path

from custom_components.spinjam.const import LYRICS_CACHE_VERSION, LYRIC_LINES_MAX_BYTES
from custom_components.spinjam.lyrics import (
    LyricLine,
    LyricsCache,
    LyricWord,
    _lrclib_result,
    line_at,
    lines_payload,
    lyric_lines_byte_size,
    parse_lrc,
    parse_lyricsfile,
    parse_word_tags,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "lrclib"


def test_parse_lrc_and_line_at() -> None:
    synced = """
[00:00.00] Intro
[00:12.50] First line
[00:20.00] Second line
[01:05.125] Third line
"""
    lines = parse_lrc(synced)
    assert len(lines) == 4
    assert lines[1].text == "First line"
    assert abs(lines[1].start - 12.5) < 0.001
    assert abs(lines[3].start - 65.125) < 0.001

    assert line_at(lines, 0.0) == ("Intro", "First line")
    assert line_at(lines, 12.5) == ("First line", "Second line")
    assert line_at(lines, 90.0) == ("Third line", None)
    assert line_at((), 1.0) == (None, None)


def test_parse_lrc_multiple_timestamps_per_line() -> None:
    """[00:12][00:40]text must create one entry per timestamp, sorted."""
    synced = """
[00:12.00][00:40.50] Shared line
[00:05.00] Earlier alone
"""
    lines = parse_lrc(synced)
    assert [round(line.start, 2) for line in lines] == [5.0, 12.0, 40.5]
    assert lines[0].text == "Earlier alone"
    assert lines[1].text == "Shared line"
    assert lines[2].text == "Shared line"
    assert line_at(lines, 12.0) == ("Shared line", "Shared line")
    assert line_at(lines, 40.5)[0] == "Shared line"


def test_parse_enhanced_word_tags() -> None:
    plain, words = parse_word_tags("<00:12.00>Hello <00:12.40>world")
    assert plain == "Hello world"
    assert len(words) == 2
    assert abs(words[0].start - 12.0) < 0.001
    assert words[0].text.strip() == "Hello"
    assert words[1].text.strip() == "world"

    synced = "[00:12.00]<00:12.00>Hello <00:12.40>world"
    lines = parse_lrc(synced)
    assert len(lines) == 1
    assert lines[0].text == "Hello world"
    assert lines[0].words
    payload = lines_payload(lines)
    assert payload is not None
    assert payload[0]["words"][0]["t"] == 12.0


def test_lines_payload_exposes_sync_times() -> None:
    """The Tizen app reads t (seconds) and text from lyric_lines."""
    payload = lines_payload(parse_lrc("[00:01.50] Hello\n[00:03.00] There\n"))
    assert payload == [
        {"t": 1.5, "text": "Hello"},
        {"t": 3.0, "text": "There"},
    ]


def test_lines_payload_windows_around_position() -> None:
    synced = "\n".join(f"[00:{i:02d}.00] Line {i}" for i in range(0, 60))
    # mm:ss only goes to 59 — build with minutes for a long list
    synced = "\n".join(
        f"[{i // 60:02d}:{i % 60:02d}.00] Line {i}" for i in range(0, 200)
    )
    lines = parse_lrc(synced)
    assert len(lines) == 200
    payload = lines_payload(lines, position=100.0, max_lines=120, before=40)
    assert payload is not None
    assert len(payload) == 120
    # Window should include the line near t=100
    texts = [row["text"] for row in payload]
    assert "Line 100" in texts
    assert "Line 0" not in texts


def test_lines_payload_keeps_word_timings_near_the_playhead_under_the_byte_budget() -> None:
    """A word-synced song must not push the attribute over the recorder cap."""
    lines = []
    for index in range(80):
        words = tuple(
            LyricWord(
                text=f"syllable-{index}-{part} ",
                start=index + part / 10,
                end=index + (part + 1) / 10,
            )
            for part in range(12)
        )
        text = "".join(word.text for word in words).strip()
        lines.append(
            LyricLine(start=float(index), text=text, words=words, end=float(index + 1))
        )
    payload = lines_payload(tuple(lines), position=40.0, max_lines=120, before=40)
    assert payload is not None
    assert lyric_lines_byte_size(payload) <= LYRIC_LINES_MAX_BYTES
    current = next(row for row in payload if row["t"] == 40.0)
    assert current["words"]
    assert current["words"][0]["text"].startswith("syllable-40-")
    # Lines far from the playhead drop word timings before the current line does.
    far = [row for row in payload if row["t"] == 0.0]
    if far:
        assert "words" not in far[0]


def test_parse_lyricsfile_word_times_and_syllable_fragments() -> None:
    """LRCLIB lyricsfile words map to seconds. 'Ram-' and 'pa-' stay glued."""
    rows = json.loads((_FIXTURES / "search_with_word_sync.json").read_text(encoding="utf-8"))
    word_sync = next(row for row in rows if row.get("hasWordSync") and row["duration"] == 186)
    lines = parse_lyricsfile(word_sync["lyricsfile"])
    assert [line.text for line in lines] == ["Hold the lantern", "Ram-pa-pam", "Goodnight"]
    assert lines[0].start == 1.2
    assert lines[0].end == 2.8
    assert [(word.text, word.start, word.end) for word in lines[0].words] == [
        ("Hold ", 1.2, 1.7),
        ("the ", 1.7, 1.9),
        ("lantern", 1.9, 2.8),
    ]
    assert [word.text for word in lines[1].words] == ["Ram-", "pa-", "pam"]
    assert "".join(word.text for word in lines[1].words) == "Ram-pa-pam"
    payload = lines_payload(lines)
    assert payload is not None
    assert payload[0]["words"][0] == {"t": 1.2, "text": "Hold ", "end": 1.7}
    assert payload[1]["t"] == 4.0
    assert payload[1]["end"] == 4.9


def test_lyricsfile_words_beat_enhanced_lrc_and_bad_yaml_falls_back() -> None:
    rows = json.loads((_FIXTURES / "search_with_word_sync.json").read_text(encoding="utf-8"))
    word_sync = next(row for row in rows if row["id"] == 1002)
    chosen = _lrclib_result(word_sync)
    assert chosen is not None
    assert chosen.lines[0].text == "Hold the lantern"
    assert chosen.lines[0].words[0].text == "Hold "

    line_only = json.loads((_FIXTURES / "get_line_only.json").read_text(encoding="utf-8"))
    from_lrc = _lrclib_result(line_only)
    assert from_lrc is not None
    assert [line.text for line in from_lrc.lines] == [
        "Hold the line",
        "Ram-pa-pam",
        "Stay a while",
    ]
    assert from_lrc.lines[0].words == ()

    broken = {
        "duration": 180,
        "hasWordSync": True,
        "syncedLyrics": "[00:02.00] Fallback line",
        "lyricsfile": "version: '1.0'\nlines: [",
    }
    fallback = _lrclib_result(broken)
    assert fallback is not None
    assert fallback.lines[0].text == "Fallback line"
    assert fallback.lines[0].words == ()


def test_bare_word_tokens_gain_spaces_but_syllables_do_not() -> None:
    raw = """
version: '1.0'
metadata:
  title: Paper Lantern
  artist: Northwind
lines:
  - text: Hold the lantern
    start_ms: 0
    words:
      - text: Hold
        start_ms: 0
      - text: the
        start_ms: 400
      - text: lantern
        start_ms: 700
  - text: Rampapam
    start_ms: 2000
    words:
      - text: Ram-
        start_ms: 2000
      - text: pa-
        start_ms: 2200
      - text: pam
        start_ms: 2400
"""
    lines = parse_lyricsfile(raw)
    assert [word.text for word in lines[0].words] == ["Hold ", "the ", "lantern"]
    assert "".join(word.text for word in lines[0].words) == "Hold the lantern"
    assert [word.text for word in lines[1].words] == ["Ram-", "pa-", "pam"]
    assert lines[1].text == "Rampapam"


def test_lyrics_cache_key_version_drops_line_only_entries() -> None:
    assert LYRICS_CACHE_VERSION >= 2
    key = LyricsCache.key("Northwind", "Paper Lantern", "Harbor Lights", 184)
    assert key.startswith(f"v{LYRICS_CACHE_VERSION}|")
    assert key.endswith("northwind|paper lantern|harbor lights|184")


def test_lyrics_cache_lru() -> None:
    cache = LyricsCache(maxsize=2)
    cache.set("a", None)
    cache.set("b", None)
    assert cache.get("a") is None
    cache.set("c", None)
    assert cache.get("b") is Ellipsis
    assert cache.get("a") is None
    assert cache.get("c") is None
