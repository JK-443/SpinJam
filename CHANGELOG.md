# Changelog

## 0.8.1

- The Cast switch starts off after every Home Assistant restart. SpinJam does not launch a display during startup. Turn the switch on, or call `spinjam.start`, to cast.
- The "Re-cast on startup" option is removed. Existing config entries drop that key when they load.
- The Lovelace dashboard is no longer created or rewritten at startup. Google Cast still uses it. Call `spinjam.create_dashboard` to create it or refresh one that already exists. The Samsung app draws its own screen and does not use that dashboard.
- Television calls time out, and the optional Frame Art library is imported off the event loop.
