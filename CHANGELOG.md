# Changelog

## 0.8.2

- `select.spinjam_display` builds its options from Google Cast `media_player` entities, TVs running the SpinJam app, and any displays still saved in options.
- Options are friendly names. Entity ids stay accepted by the selector and by `spinjam.start`, including a previously stored entity id.
- A display that drops offline stays selected for a short grace window. Other unavailable devices are hidden until they return.
- The Tizen app registers itself on connect and every 30 seconds (`spinjam/register_display`, also available as `spinjam.register_display`). Optional settings match it to an existing television entity.

## 0.8.1

- The Cast switch starts off after every Home Assistant restart. SpinJam does not launch a display during startup. Turn the switch on, or call `spinjam.start`, to cast.
- The "Re-cast on startup" option is removed. Existing config entries drop that key when they load.
- The Lovelace dashboard is no longer created or rewritten at startup. Google Cast still uses it. Call `spinjam.create_dashboard` to create it or refresh one that already exists. The Samsung app draws its own screen and does not use that dashboard.
- Television calls time out, and the optional Frame Art library is imported off the event loop.
