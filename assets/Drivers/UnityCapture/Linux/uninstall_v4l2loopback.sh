#!/usr/bin/env bash
# Removes persistent UnityCapture v4l2loopback configuration and unloads the module.

set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (e.g. sudo $0)"
    exit 1
fi

rm -f /etc/modules-load.d/unitycapture.conf
rm -f /etc/modprobe.d/unitycapture.conf
modprobe -r v4l2loopback 2>/dev/null || echo "[Note] v4l2loopback is currently in use or not loaded."

echo "[OK] Removed UnityCapture Linux v4l2loopback configuration."
