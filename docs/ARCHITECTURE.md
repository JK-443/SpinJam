# SpinJam architecture

SpinJam is a **general now-playing system**. Vinyl is one source among Music Assistant, Sonos, and other `media_player` entities.

## Components

| Piece | Runs where | Role |
| --- | --- | --- |
| `custom_components/spinjam` | Home Assistant (HACS) | Brain: pick active source, unify metadata, lyrics (LRCLIB then fallbacks), HD art, services, Cast |
| `spinjam/` Python service | Capture Pi (Zero 2 W / Pi 4) | Vinyl audio capture + Shazam/(optional ACR/AudD) → MQTT media_player |
| Lovelace card + Cast | HA → TV Cast targets | `spinjam-lyrics-card` (details + lyrics) + `cast.show_lovelace_view` on `spinjam.start` |

## Source rules

1. Configured media players are an **ordered priority list**.
2. Active source = any **playing** source beats paused; within a tier, list order wins. Paused only wins when nothing is playing.
3. If a Sonos/Port entity’s `source` is **Line-in**, use the vinyl MQTT player instead of Port metadata.
4. Streamed sources need **no** fingerprinting — lyric timing uses `media_position` + `media_position_updated_at` plus `sync_offset_ms`, then `lyric_offset_ms` for highlight fine-tuning.
5. Expected lyric highlight latency on Cast is roughly **0.5–2.0 s** before calibration; see [`TV_CAST.md`](TV_CAST.md).

## Displays + Cast

1. Config/options `displays` is an optional list of extra Google Cast or Samsung TV `media_player` entities (for example `media_player.example_tv`). The picker is not limited to one integration, because the entity selector can filter to only a single platform. Known platforms that are neither Cast nor Samsung TV are rejected. The Display select does not depend on this list.
2. `select.spinjam_display` builds options from the entity registry (`media_player` entries whose platform is `cast`), from Tizen heartbeats, and from those configured extras. Labels are friendly names (registry name, then original name, then that entity's `friendly_name`, or the name the app sent). Two identical names get the area, or the entity id, as a suffix. Unavailable Cast entities are left off the list. The current choice stays for 5 minutes if its device drops offline, and is not replaced by another display during that window. Restored after restart. `spinjam.start` and the select accept a friendly name, an older option string, or an entity id. Nothing in the launch path hard-codes an entity id.
3. The Tizen app calls `spinjam.register_display` on the websocket when it connects and about every 60 seconds, with a stable device id, a friendly name, and the Samsung `media_player` entity id when the registry contains exactly one. A `spinjam_display_heartbeat` event with the same fields is also accepted. Heartbeats older than about three minutes are offline. A native screen with no linked media player is still listed; start fires `spinjam_start` and does not call Cast, because the app is already connected.
4. `spinjam.start` / `switch.spinjam_cast` on (optional `display`) validates against that discovered set, updates the select, and fires `spinjam_start`. When **built-in display launch** is on (default), a Cast entity gets `cast.show_lovelace_view` (`dashboard_path` / `view_path`, defaults `spinjam-tv` / `now`). A Samsung TV entity is woken and then `media_player.play_media` launches the Tizen application id from options. Other platforms are skipped with a warning. The event still fires.
5. Optional re-cast while playing recovers dropped Cast sessions on a Google Cast display. Nothing is cast during Home Assistant startup. The old **recast on startup** option is removed when an entry migrates to version 4.
6. `switch.spinjam_cast` is the **on/off**: on wakes the display if needed, casts with verification, and enables tracking; off quits Cast, disables tracking, and clears now-playing to idle. It does not restore its previous state, so it is off after every restart until the user turns it on or calls `spinjam.start`. Tracking is derived state (no tracking switch). Upgrades remove `switch.spinjam_tracking` from the entity registry.
7. Cast receivers cache Lovelace resources once per session. SpinJam tracks the card JS hash last cast per display; when it changes, quit before re-cast. Display watcher ignores flaps for ~20 s around launches; a Cast session ends on `unavailable` or when `app_name` leaves the HA Lovelace app (not on brief `off`). Samsung sessions ignore `app_name` (the TV does not report the Lovelace receiver) and still end on `unavailable`. The Tizen app reconnects its own websocket, so the re-cast interval does not relaunch it.
8. `spinjam.stop` / Cast switch off, when built-in launch is on: Cast uses `media_player.turn_off` (app quit; the panel usually stays on). Samsung sends the Home key so the panel stays on. Optional power-off uses `remote.turn_off` or `media_player.turn_off`. Always fires `spinjam_stop`.
9. `select.spinjam_source` (RestoreEntity, default `Automatic`): Automatic uses the ranking above. A specific option monitors only that player (configured sources by friendly name, plus the vinyl player when set). Options refresh when integration options change. `selected_source` and `active_source` are attributes on `media_player.spinjam_now_playing`.
10. `switch.spinjam_lyrics` (default on, RestoreEntity): off stops lyric fetches and switches the TV card live from the two-panel layout to one full-width stage (no Cast restart). The stage is a blurred, darkened cover fill, a centred square (~60% of the height), title, artist, album, and a slim progress bar. State is exposed as `lyrics_enabled` on `media_player.spinjam_now_playing`. Optional **Frame Art Mode** (default off) uploads that cover to the Frame while lyrics are off, using `samsungtvws` or `samsungframetv` if one of those packages is installed and the Samsung TV config entry already has a websocket token. The host is read from that entry. A missing library or token logs a warning and skips the upload. Turning lyrics back on leaves Art Mode and opens the Tizen app again.
11. `number.spinjam_lyric_offset` (friendly name Lyric delay) and `sync_offset_ms` update live without config-entry reload. Positive lyric delay means lyrics appear later. `sync_offset_ms` is added to the playhead and is not applied again by the card. Buttons `Lyrics earlier` / `Lyrics later` nudge by `lyric_nudge_ms` (default 250); `Reset lyric delay` restores the value from the last options load. The TV card defaults `offset_entity` to the number entity and shows a short toast when the delay changes.
12. Legacy single `display_entity` config is migrated into a one-item `displays` list when present.
13. Google Cast still shows a Lovelace dashboard. Call `spinjam.create_dashboard` to create it or refresh one that already exists. Startup does not create or rewrite it. The Cast view is a panel (`panel: true`) with one `mode: cast` card: lyrics on is the split layout, lyrics off is the full-bleed stage. The service replaces a generated two-card row with that card and logs the change at warning. Other cards stay. A custom layout that still has two cards collapses the lyrics card (including its grid column) when lyrics are off. Card JS is a Lovelace module resource at `/spinjam/spinjam-lyrics-card.js?v=<hash>` (plus the same URL via `add_extra_js_url`); a new hash quits and relaunches Cast. `spinjam-now-playing-card` remains a deprecated alias. The Samsung app does not load that dashboard. It draws now-playing from the websocket. The Home Assistant address and a long-lived access token are typed on the TV, not stored in the integration. See [`tizen/README.md`](../tizen/README.md).
14. HD album art (option `hd_artwork`, default on): on track change, SpinJam queries the iTunes Search API and rewrites `artworkUrl100` to a large size, falls back to MusicBrainz + Cover Art Archive (`front-1200`), then `entity_picture`. Results are scored and cached (memory + small on-disk LRU). Exposed as `artwork_hd` / `artwork_source`; the card crossfades from low-res once HD loads.
15. Prefetch (option `prefetch`, default on): when the active source exposes a next item (queue attributes or Music Assistant `get_queue`), SpinJam preloads next-track HD art and lyrics; the card preloads `artwork_next`. Degrades gracefully if MA is absent.
16. Lyrics fallback (option `fallback_providers`, default `lyricsovh`): after LRCLIB misses, try the selected providers in order. QQ Music is an unofficial endpoint for personal use and is off by default. Hits stay in the LRU. `not_found` expires after 6 hours. Network errors, timeouts, and HTTP 5xx are not cached. The lookup runs in a background task (6 s per request, 12 s per track) and publishes `lyrics_status` / `lyrics_source` when it finishes. `switch.spinjam_lyrics` off sets `lyrics_status` to `disabled` and the card uses the full-width stage.

## Memory constraints

HA runs on a Pi 4 that is (or was) memory-starved. The integration must stay light:

- No Shazam/ACR on the HA host
- `aiohttp` via Home Assistant’s shared session only
- Small in-memory LRU for lyrics and artwork URLs (URLs only — images are not downloaded on the HA host); optional tiny on-disk artwork URL cache under the config dir
- Event-driven updates + a low-frequency lyric tick while playing
- `media_position` attribute writes are throttled (track/play changes, >1 s seeks, or every 30 s) so Cast clients are not re-anchored every second; the TV card clock compensates for delivery delay and never steps lyrics/progress backward within a track
- Vanilla JS TV card (no Lit); `lyric_lines` capped (~120) and windowed around the current position; optional per-line `words` from an LRCLIB Lyricsfile or enhanced LRC tags; clock logic in `spinjam-playback-clock.js`
