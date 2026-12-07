#!/usr/bin/env bash
# Sets up v4l2loopback virtual camera device(s) for UnityCapture on Linux.
# Uses exclusive_caps=1 so PipeWire, Wayland, Flatpak, Chrome, Firefox, OBS, Zoom,
# and Discord automatically detect the virtual camera(s).
#
# Usage:
#   sudo ./install_v4l2loopback.sh [num_devices] [base_video_nr] [--persist]
# Examples:
#   sudo ./install_v4l2loopback.sh 1 10 --persist
#   sudo ./install_v4l2loopback.sh 2 10

set -euo pipefail

NUM_DEVICES="${1:-1}"
BASE_NR="${2:-10}"
PERSIST="${3:-}"

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (e.g. sudo $0 $NUM_DEVICES $BASE_NR --persist)"
    exit 1
fi

if ! modinfo v4l2loopback >/dev/null 2>&1; then
    echo "[Error] v4l2loopback kernel module is not installed."
    echo "Install it first using your distribution's package manager:"
    echo "  Ubuntu/Debian: sudo apt install v4l2loopback-dkms v4l2loopback-utils"
    echo "  Fedora:        sudo dnf install akmod-v4l2loopback v4l2loopback"
    echo "  Arch Linux:    sudo pacman -S v4l2loopback-dkms"
    exit 1
fi

VIDEO_NRS=""
CARD_LABELS=""
for ((i=0; i<NUM_DEVICES; i++)); do
    NR=$((BASE_NR + i))
    if [[ $i -eq 0 ]]; then
        LABEL="Unity Video Capture"
    else
        LABEL="Unity Video Capture #$((i + 1))"
    fi
    VIDEO_NRS="${VIDEO_NRS:+${VIDEO_NRS},}${NR}"
    CARD_LABELS="${CARD_LABELS:+${CARD_LABELS},}\"${LABEL}\""
done

# Unload existing module if loaded (ignore if busy/not loaded)
modprobe -r v4l2loopback 2>/dev/null || true

echo "Loading v4l2loopback with ${NUM_DEVICES} device(s): /dev/video[${VIDEO_NRS}]"
modprobe v4l2loopback \
    devices="${NUM_DEVICES}" \
    video_nr="${VIDEO_NRS}" \
    card_label="${CARD_LABELS//\"/}" \
    exclusive_caps=1 \
    max_buffers=2

if [[ "${PERSIST}" == "--persist" ]]; then
    echo "Persisting v4l2loopback configuration across reboots..."
    mkdir -p /etc/modules-load.d /etc/modprobe.d
    echo "v4l2loopback" > /etc/modules-load.d/unitycapture.conf
    cat > /etc/modprobe.d/unitycapture.conf <<EOF
options v4l2loopback devices=${NUM_DEVICES} video_nr=${VIDEO_NRS} card_label=${CARD_LABELS} exclusive_caps=1 max_buffers=2
EOF
    echo "[OK] Wrote /etc/modules-load.d/unitycapture.conf and /etc/modprobe.d/unitycapture.conf"
fi

echo "[OK] UnityCapture Linux virtual camera(s) ready:"
for ((i=0; i<NUM_DEVICES; i++)); do
    DEV="/dev/video$((BASE_NR + i))"
    if [[ -e "$DEV" ]]; then
        echo "  - $DEV"
    fi
done
