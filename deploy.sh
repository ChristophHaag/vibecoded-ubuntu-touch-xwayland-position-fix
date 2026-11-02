#!/bin/bash
# Deploy xwayland-input-fix to the Ubuntu Touch device
set -e

DEVICE="phablet@192.168.1.120"
REMOTE_DIR="/home/phablet/xwayland-input-fix"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=== Deploying xwayland-input-fix ==="

# Copy files
ssh "$DEVICE" "mkdir -p $REMOTE_DIR"
scp "$SCRIPT_DIR/xwayland-input-fix.py" "$DEVICE:$REMOTE_DIR/"
scp "$SCRIPT_DIR/xwayland-input-fix.service" "$DEVICE:$REMOTE_DIR/"

# Install systemd user service
ssh "$DEVICE" "mkdir -p ~/.config/systemd/user && \
    ln -sf $REMOTE_DIR/xwayland-input-fix.service ~/.config/systemd/user/ && \
    systemctl --user daemon-reload && \
    systemctl --user enable xwayland-input-fix.service && \
    systemctl --user restart xwayland-input-fix.service"

echo "=== Done. Checking status: ==="
ssh "$DEVICE" "systemctl --user status xwayland-input-fix.service --no-pager"
