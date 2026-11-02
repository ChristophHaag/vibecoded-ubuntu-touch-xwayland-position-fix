# xwayland-input-fix

Small Ubuntu Touch workaround for broken touch input in Xwayland apps (notably Firefox in X11 mode).

It runs a user service that watches X11 windows and moves any window that drifts out of horizontal bounds back to `x=0`, preventing touch coordinates from being clamped to the root edge.

It also restores X11 input focus when Mir drops it to `None` after a popup (e.g. Firefox long-press context menu) closes, which otherwise leaves the onscreen keyboard permanently hidden in Firefox. See `AGENTS.md`.

## Install

```bash
./deploy.sh
```

## Files

- `xwayland-input-fix.py` — main daemon
- `xwayland-input-fix.service` — systemd user unit
- `deploy.sh` — deploy helper
- `fix-stuck-touch.sh` — helper script for touch reset/recovery
