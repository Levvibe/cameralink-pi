#!/usr/bin/env bash
set -euo pipefail

SSID="${1:-CameraLink}"
if [[ -n "${2:-}" ]]; then
  PASSWORD="$2"
else
  read -r -s -p "Choose a hotspot password (8-63 characters): " PASSWORD
  echo
fi
INTERFACE="${3:-wlan0}"
CONNECTION_NAME="CameraLink-Hotspot"

if (( ${#PASSWORD} < 8 || ${#PASSWORD} > 63 )); then
  echo "Hotspot password must contain 8-63 characters." >&2
  exit 1
fi
if ! command -v nmcli >/dev/null 2>&1; then
  echo "NetworkManager/nmcli is missing. Run: sudo apt install -y network-manager" >&2
  exit 1
fi
if ! nmcli -t -f DEVICE,TYPE device status | grep -q "^${INTERFACE}:wifi$"; then
  echo "Wi-Fi interface '$INTERFACE' was not found. Available devices:" >&2
  nmcli device status >&2
  exit 1
fi

echo "WARNING: Activating the hotspot on $INTERFACE will disconnect the current Wi-Fi SSH session."
echo "Your iPhone/iPad should then join '$SSID' and open http://10.42.0.1:8000"
read -r -p "Type HOTSPOT to continue: " CONFIRM
[[ "$CONFIRM" == "HOTSPOT" ]] || { echo "Cancelled."; exit 0; }

sudo nmcli radio wifi on
sudo nmcli connection delete "$CONNECTION_NAME" 2>/dev/null || true
sudo nmcli connection add type wifi ifname "$INTERFACE" con-name "$CONNECTION_NAME" autoconnect yes ssid "$SSID"
sudo nmcli connection modify "$CONNECTION_NAME" \
  connection.autoconnect yes \
  connection.autoconnect-priority 100 \
  connection.autoconnect-retries 0 \
  802-11-wireless.mode ap \
  802-11-wireless.band bg \
  802-11-wireless.channel 6 \
  wifi-sec.key-mgmt wpa-psk \
  wifi-sec.psk "$PASSWORD" \
  ipv4.method shared \
  ipv4.addresses 10.42.0.1/24 \
  ipv6.method disabled

# Keep remembered home networks available, but ensure this dedicated field
# hotspot wins whenever the Pi boots with this one Wi-Fi adapter.
while IFS=: read -r NAME TYPE; do
  [[ "$TYPE" == "802-11-wireless" || "$TYPE" == "wifi" ]] || continue
  [[ "$NAME" == "$CONNECTION_NAME" ]] && continue
  sudo nmcli connection modify "$NAME" connection.autoconnect-priority 0 2>/dev/null || true
done < <(nmcli -t -f NAME,TYPE connection show)

sudo systemctl enable cameralink.service
sudo nmcli connection up "$CONNECTION_NAME"
