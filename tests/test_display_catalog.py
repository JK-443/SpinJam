"""Pure tests for automatic display options and heartbeats."""

from __future__ import annotations

from custom_components.spinjam.const import (
    DISPLAY_HEARTBEAT_TTL_SEC,
    DISPLAY_OFFLINE_GRACE_SEC,
)
from custom_components.spinjam.display_catalog import (
    DisplayCandidate,
    DisplayHeartbeat,
    DisplayHeartbeatBook,
    assemble_display_options,
    display_rename_fields,
    heartbeat_candidates,
    match_option,
    merge_candidates,
    parse_display_announcement,
    update_display_name_map,
)


def _cast(target: str, name: str, *, available: bool | None = True, area: str | None = None) -> DisplayCandidate:
    return DisplayCandidate(
        target=target,
        name=name,
        area=area,
        available=available,
        source="cast",
    )


def test_unavailable_cast_is_hidden_unless_it_is_the_current_choice() -> None:
    rows = [
        _cast("media_player.example_tv", "Example Screen"),
        _cast("media_player.example_tv_2", "Example Booth", available=False),
    ]
    options, clock = assemble_display_options(
        rows,
        current_target="media_player.example_tv",
        now=100.0,
        offline_since={},
    )
    assert [option.label for option in options] == ["Example Screen"]
    assert "media_player.example_tv_2" in clock

    kept, _clock = assemble_display_options(
        rows,
        current_target="media_player.example_tv_2",
        now=100.0,
        offline_since={"media_player.example_tv_2": 100.0},
    )
    assert [option.label for option in kept] == [
        "Example Screen",
        "Example Booth (offline)",
    ]
    assert match_option(kept, "Example Booth") == "media_player.example_tv_2"
    assert match_option(kept, "media_player.example_tv_2") == "media_player.example_tv_2"

    dropped, _clock = assemble_display_options(
        rows,
        current_target="media_player.example_tv_2",
        now=100.0 + DISPLAY_OFFLINE_GRACE_SEC,
        offline_since={"media_player.example_tv_2": 100.0},
    )
    assert [option.label for option in dropped] == ["Example Screen"]


def test_configured_extra_stays_and_duplicate_names_get_a_suffix() -> None:
    rows = [
        _cast("media_player.example_tv", "Example Screen", area="Example Lounge"),
        _cast("media_player.example_tv_2", "Example Screen", area="Example Den"),
        DisplayCandidate(
            target="media_player.example_panel",
            name=None,
            available=False,
            source="configured",
        ),
    ]
    options, _clock = assemble_display_options(
        rows,
        current_target="media_player.example_tv",
        now=1.0,
        offline_since={},
    )
    labels = [option.label for option in options]
    assert labels == [
        "Example Screen (Example Lounge)",
        "Example Screen (Example Den)",
        "Example Panel (offline)",
    ]
    assert all(label != option.target for option, label in zip(options, labels, strict=True))
    assert match_option(options, "Example Panel") == "media_player.example_panel"
    assert match_option(options, "media_player.example_panel") == "media_player.example_panel"


def test_registry_name_alias_still_matches_the_old_option_string() -> None:
    options, _clock = assemble_display_options(
        [_cast("media_player.example_tv", "Wall Screen")],
        current_target=None,
        now=1.0,
        offline_since={},
    )
    assert options[0].label == "Wall Screen"
    assert match_option(options, "Example Tv") == "media_player.example_tv"
    assert match_option(options, "Wall Screen") == "media_player.example_tv"


def test_heartbeat_listing_and_expiry() -> None:
    fresh = DisplayHeartbeat("example-display-1", "Example Panel", None, last_seen=0.0)
    other = DisplayHeartbeat("example-display-2", "Example Booth", "media_player.example_tv", last_seen=0.0)
    rows = heartbeat_candidates(
        [fresh, other],
        now=10.0,
        current_target=None,
    )
    options, _clock = assemble_display_options(
        rows,
        current_target=None,
        now=10.0,
        offline_since={},
    )
    assert [option.label for option in options] == ["Example Panel", "Example Booth"]
    assert options[0].target == "tizen:example-display-1"
    assert options[1].target == "media_player.example_tv"

    stale_now = DISPLAY_HEARTBEAT_TTL_SEC + 1
    hidden = heartbeat_candidates(
        [fresh, other],
        now=stale_now,
        current_target="tizen:example-display-1",
    )
    assert [row.target for row in hidden] == ["tizen:example-display-1"]
    assert hidden[0].available is False


def test_configured_display_wins_over_an_offline_cast_row() -> None:
    merged = merge_candidates(
        [
            _cast("media_player.example_tv", "Example Screen", available=False),
            DisplayCandidate(
                target="media_player.example_tv",
                name="Example Screen",
                available=False,
                source="configured",
            ),
        ]
    )
    assert len(merged) == 1
    assert merged[0].source == "configured"
    options, _clock = assemble_display_options(
        merged,
        current_target=None,
        now=1.0,
        offline_since={},
    )
    assert options[0].label == "Example Screen (offline)"


def _linked_name(_entity_id: str) -> tuple[str | None, str | None]:
    return "Kitchen TV", None


def test_linked_player_name_beats_the_model_the_app_sent() -> None:
    beat = DisplayHeartbeat("example-duid", "MODEL-X", "media_player.example_tv", last_seen=0.0)
    rows = heartbeat_candidates(
        [beat],
        now=1.0,
        current_target=None,
        describe=_linked_name,
    )
    options, _clock = assemble_display_options(
        rows,
        current_target=None,
        now=1.0,
        offline_since={},
    )
    assert options[0].label == "Kitchen TV"
    assert options[0].target == "media_player.example_tv"
    assert match_option(options, "MODEL-X") == "media_player.example_tv"
    assert match_option(options, "media_player.example_tv") == "media_player.example_tv"

    reported, _clock = assemble_display_options(
        heartbeat_candidates(
            [beat],
            now=1.0,
            current_target=None,
            describe=lambda _entity_id: (None, None),
        ),
        current_target=None,
        now=1.0,
        offline_since={},
    )
    assert reported[0].label == "MODEL-X"


def test_display_name_override_wins_and_keeps_the_target_id() -> None:
    beat = DisplayHeartbeat("example-duid", "MODEL-X", "media_player.example_tv", last_seen=0.0)
    rows = heartbeat_candidates(
        [beat],
        now=1.0,
        current_target=None,
        describe=_linked_name,
    )
    options, _clock = assemble_display_options(
        rows,
        current_target="media_player.example_tv",
        now=1.0,
        offline_since={},
        name_overrides={"example-duid": "Den Screen"},
    )
    assert options[0].label == "Den Screen"
    assert options[0].target == "media_player.example_tv"
    assert match_option(options, "media_player.example_tv") == "media_player.example_tv"
    assert match_option(options, "Kitchen TV") == "media_player.example_tv"
    assert match_option(options, "MODEL-X") == "media_player.example_tv"
    assert match_option(options, "example-duid") == "media_player.example_tv"

    cast_named, _clock = assemble_display_options(
        [_cast("media_player.example_tv", "Example Screen")],
        current_target="media_player.example_tv",
        now=1.0,
        offline_since={},
        name_overrides={"media_player.example_tv": "Kitchen TV"},
    )
    assert cast_named[0].label == "Kitchen TV"
    assert cast_named[0].target == "media_player.example_tv"
    assert match_option(cast_named, "Example Screen") == "media_player.example_tv"


def test_rename_fields_are_keyed_by_device_id_and_an_empty_name_clears() -> None:
    beat = DisplayHeartbeat("example-duid", "MODEL-X", "media_player.example_tv", last_seen=0.0)
    rows = heartbeat_candidates(
        [beat],
        now=1.0,
        current_target=None,
        describe=_linked_name,
    )
    fields = display_rename_fields(rows, {"example-duid": "Den Screen"})
    assert [field.key for field in fields] == ["example-duid"]
    assert "Den Screen" in fields[0].summary
    assert "media_player.example_tv" in fields[0].clear_keys
    assert "tizen:example-duid" in fields[0].clear_keys
    cleared = update_display_name_map(
        {"example-duid": "Den Screen", "media_player.example_tv": "Other"},
        fields[0].key,
        "  ",
        clear_keys=fields[0].clear_keys,
    )
    assert cleared == {}
    renamed = update_display_name_map({}, fields[0].key, "Kitchen TV", clear_keys=fields[0].clear_keys)
    assert renamed == {"example-duid": "Kitchen TV"}


def test_parse_announcement_and_heartbeat_book() -> None:
    assert parse_display_announcement({}) is None
    assert parse_display_announcement({"name": "Example"}) is None
    parsed = parse_display_announcement(
        {
            "device_id": " example-display-1 ",
            "friendly_name": "Example Panel",
            "entity_id": "media_player.example_tv",
        }
    )
    assert parsed == ("example-display-1", "Example Panel", "media_player.example_tv")
    ignored = parse_display_announcement(
        {"device_id": "example-display-1", "media_player": "not an entity"}
    )
    assert ignored == ("example-display-1", "", None)

    book = DisplayHeartbeatBook()
    book.note("example-display-1", "Example Panel", None, now=0.0)
    book.note("example-display-2", "Example Booth", "media_player.example_tv", now=0.0)
    assert book.next_delay(0.0, None) == DISPLAY_HEARTBEAT_TTL_SEC
    book.prune(DISPLAY_HEARTBEAT_TTL_SEC, "tizen:example-display-1")
    remaining = {beat.device_id for beat in book.items()}
    assert remaining == {"example-display-1"}
    book.prune(DISPLAY_HEARTBEAT_TTL_SEC + DISPLAY_OFFLINE_GRACE_SEC, "tizen:example-display-1")
    assert book.items() == []
