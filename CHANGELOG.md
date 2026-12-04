# Changelog

## 0.9.5

- Frame Art Mode fits the cover onto a 3840x2160 baseline JPEG before upload. Alpha is flattened, a blurred and darkened copy fills the screen, and the cover sits centered at full height. The matte and the portrait matte are both none. The same artwork URL is not encoded again.
- A failed upload is not started again on every refresh. One upload runs at a time. Retries wait 15 seconds, then 30, 60, and so on, up to 5 minutes. That wait resets when an upload succeeds or the track changes. The first failure in a streak is logged, and later tries stay quiet. The art socket timeout is 40 seconds.
- After a new cover is accepted, the previous SpinJam upload is deleted when the installed library provides `delete` or `delete_list`.

## 0.9.4

- Frame Art Mode opens `samsungtvws` with keywords only (`token`, `port` 8002, `name`, `timeout`). A positional port collided with `token` on samsungtvws 3.0, so every upload failed.
- With Frame Art Mode on and the Lyrics switch off, starting Cast on a Samsung TV uploads the cover and does not launch the Tizen app first. Turning lyrics back on still opens the app. The Cast switch stays on.
- Leaving the Tizen app sends `KEY_HOME` with `remote.send_command` on the Samsung remote entity from the device registry. If that remote is missing, the key is skipped.

## 0.9.3

- Artwork cache writes are scheduled back on the Home Assistant event loop. A flush that starts from a worker thread no longer raises a thread-safety error or leaves an un-awaited coroutine.
- Next-track prefetch calls Music Assistant `get_queue` only for a Music Assistant media player. When the selected player is something else, SpinJam looks for a Music Assistant player on the same device, or on a device with the same identifiers or connections. If there is none, the queue is not queried. A miss or a failed call is remembered so it is not repeated on every poll.
- `lyric_lines` on the now-playing player stays within Home Assistant's 16 KB recorder limit. Long songs stay windowed around the current line, and word timings are kept for the lines being sung when the full list would be too large. The attribute is excluded from the recorder. The TV app and the web card still follow the song as later lines arrive.

## 0.9.2

- Display names can be set in SpinJam options under **Rename displays**, or with `spinjam.set_display_name`. The mapping is stored by device id or media_player entity id. An empty name clears it. That name is what the Display select shows.
- When no custom name is set, a TV running the app uses the linked media player's entity registry name, then its friendly name. The name the app sends (often the TV model) is used only when the player has no name.
- The Tizen settings screen has an optional **Display name**. It is sent with `spinjam.register_display`. A name set in Home Assistant still wins. The stored Home Assistant address and access token are separate and are left in place on upgrade.
- Renaming a display does not change which screen is selected. `select.spinjam_display` keeps the entity id (or `tizen:` id), and automations that pass that entity id keep working.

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
