# Xwayland Input Fix - Agent Notes

## Problem

On Ubuntu Touch, Firefox runs in X11 mode (`MOZ_ENABLE_WAYLAND=0`) under Xwayland
(rootless mode). The Lomiri compositor sometimes positions X11 windows at non-zero
X coordinates (e.g., x=732 on a 1080-wide screen).

Since X11 clamps pointer/touch coordinates to root window bounds (1080), any touch
on the right portion of the window gets clamped to the root edge. The result:
- Touches on the left half work normally
- Touches on the right half get "snapped" to approximately the middle

## Root Cause

```
Root window: 1080x2400
Firefox window: 1080x2337 at position (732, 52)
  → Window extends from x=732 to x=1812
  → But root ends at x=1080
  → Touches at screen x>1080 get clamped to 1080
  → Window-relative coordinate: 1080 - 732 = 348 (≈ middle)
```

Xwayland translates Wayland surface-relative touch coordinates to X11 root
coordinates by adding the window position. The X11 protocol then clamps to root
bounds before delivering to the window.

## Fix

A systemd user service polls every second and moves any oversized windows back to
x=0 when they drift out of bounds.

### Resource Cost
- RSS: ~17 MB (Python 3 interpreter + libX11)
- CPU: ~0% idle (event-driven via X11 SubstructureNotify + select())
- Reacts instantly to window moves; 5-second fallback poll as safety net
- The overhead is negligible compared to the compositor and Firefox themselves

### Deployment

```bash
./deploy.sh
```

Or manually:
```bash
ssh phablet@192.168.1.120
mkdir -p ~/xwayland-input-fix
# copy files...
mkdir -p ~/.config/systemd/user
ln -sf ~/xwayland-input-fix/xwayland-input-fix.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now xwayland-input-fix.service
```

### Files
- `xwayland-input-fix.py` — the daemon
- `xwayland-input-fix.service` — systemd user unit
- `deploy.sh` — one-shot deployment script

## Technical Context

- Xwayland: `/usr/bin/Xwayland` version 23.2.6 (launched via `/usr/libexec/Xwayland.lomiri` wrapper)
- Running as: `-rootless -shm` with a window manager connection (fd 181)
- Firefox env: `GDK_DPI_SCALE=2.625`, `GRID_UNIT_PX=21`, `MOZ_USE_XINPUT2=1`
- The WM (likely part of Lomiri) positions windows arbitrarily in X11 space
- Screen: 1080x2400 physical pixels, portrait orientation locked

## Future Improvements

- Could be rewritten in C for lower memory footprint (~1MB instead of ~17MB)
- Upstream fix: the Lomiri/qtmir window manager should constrain windows within root bounds
- Investigate: the WM seems to actively reposition windows during use (possibly when
  popups/subwindows open that would extend beyond screen edge)
