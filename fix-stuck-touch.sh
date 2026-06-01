#!/bin/bash
# fix-stuck-touch.sh - Recover from stuck Xwayland touch by restarting Xwayland + Firefox
#
# The stuck touch bug: long-pressing an image in Firefox opens a context menu + new window.
# During this transition, a wl_touch.down event reaches Xwayland but the corresponding
# wl_touch.up never arrives (compositor bug). This creates a phantom touch point that
# makes single-finger input appear as pinch-zoom.
#
# The only reliable fix is restarting Xwayland (which clears all internal touch state).
# Lomiri automatically respawns Xwayland when the next X11 app connects.
#
# Usage: ssh phablet@192.168.1.120 'bash ~/xwayland-input-fix/fix-stuck-touch.sh'

set -e

echo "=== Stuck Touch Recovery ==="

# 1. Stop the input fix service (it holds an X11 connection keeping Xwayland alive)
echo "[1/5] Stopping xwayland-input-fix service..."
systemctl --user stop xwayland-input-fix 2>/dev/null || true

# 2. Kill Firefox
echo "[2/5] Killing Firefox..."
pkill -f "lib/aarch64-linux-gnu/bin/firefox" 2>/dev/null || true
sleep 1

# 3. Kill Xwayland (SIGKILL needed - SIGTERM doesn't work with -terminate flag when WM is connected)
echo "[3/5] Killing Xwayland..."
XWPID=$(pgrep -f "Xwayland :0" 2>/dev/null | head -1)
if [ -n "$XWPID" ]; then
    python3 -c "import os, signal; os.kill($XWPID, signal.SIGKILL)"
    sleep 2
fi

# 4. Restart input fix service (this also creates a new X11 connection, triggering Xwayland respawn)
echo "[4/5] Restarting xwayland-input-fix service..."
systemctl --user start xwayland-input-fix
sleep 2

# 5. Relaunch Firefox
echo "[5/5] Launching Firefox..."
systemd-run --user --collect -- bash -c "
export APP_ID=firefox.fuseteam_navigator_150.0.2
export MOZ_ENABLE_WAYLAND=0
export MOZ_USE_XINPUT2=1
export XDG_DATA_HOME=/home/phablet/.local/share
export XDG_CONFIG_HOME=/home/phablet/.config
export XDG_CACHE_HOME=/home/phablet/.cache
export APP_DIR=/opt/click.ubuntu.com/firefox.fuseteam/150.0.2
cd /opt/click.ubuntu.com/firefox.fuseteam/150.0.2
exec python3 lib/aarch64-linux-gnu/bin/firefox.sh
"

echo ""
echo "=== Recovery complete ==="
echo "Firefox should appear in a few seconds with fresh touch input."
