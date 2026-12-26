#!/usr/bin/env bash
set -euo pipefail

HOTSPOT="CameraLink-Hotspot"
if [[ $# -lt 1 ]]; then
  echo "Saved Wi-Fi connections:"
  nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless" || $2=="wifi" {print "  " $1}'
  echo "Usage: $0 'Your saved Wi-Fi connection name'"
  exit 1
fi

TARGET="$1"
sudo nmcli connection modify "$TARGET" connection.autoconnect yes connection.autoconnect-priority 110
sudo nmcli connection down "$HOTSPOT" 2>/dev/null || true
sudo nmcli connection up "$TARGET"
