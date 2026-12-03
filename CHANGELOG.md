# Changelog

## 0.9.1

- Synced lyrics keep LRCLIB word and syllable timings. A Lyricsfile (`lines[].words`, flagged by `hasWordSync`) is used ahead of line-only LRC. When `/api/get` is only line-synced, a duration match from `/api/search` that has word sync replaces it. The lyrics cache key version changed so older line-only hits are fetched again.
- The Samsung Tizen app fills each word or syllable as it is sung. A line with no word times still sweeps across the line.

## 0.9.0

- `select.spinjam_display` builds its options from Cast `media_player` entities in the entity registry, from TVs running the SpinJam app, and from displays saved in options.
- The Tizen app calls `spinjam.register_display` when it connects and about once a minute. A `spinjam_display_heartbeat` event is accepted as well.
- Options are friendly names. `select_option` and `spinjam.start` still accept an entity id or an older option string.
- An unavailable Cast player or a missed heartbeat drops off the list. The current selection stays for five minutes so a short dropout does not switch displays.

## 0.8.1

- The Cast switch starts off after every Home Assistant restart. SpinJam does not launch a display during startup. Turn the switch on, or call `spinjam.start`, to cast.
- The "Re-cast on startup" option is removed. Existing config entries drop that key when they load.
- The Lovelace dashboard is no longer created or rewritten at startup. Google Cast still uses it. Call `spinjam.create_dashboard` to create it or refresh one that already exists. The Samsung app draws its own screen and does not use that dashboard.
- Television calls time out, and the optional Frame Art library is imported off the event loop.
