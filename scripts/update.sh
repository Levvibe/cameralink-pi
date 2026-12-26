#!/usr/bin/env bash
set -euo pipefail

if (( EUID == 0 )); then
  echo "Run as your regular Pi user with sudo access." >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USER_NAME="${SUDO_USER:-$USER}"
SERVICE_TEMPLATE="$ROOT/systemd/cameralink.service"
SERVICE_FILE="/etc/systemd/system/cameralink.service"

if [[ ! -f "$ROOT/requirements.txt" || ! -f "$SERVICE_TEMPLATE" ]]; then
  echo "Run this script from the updated CameraLink-Pi folder." >&2
  exit 1
fi

echo "[1/6] Stopping CameraLink cleanly..."
sudo systemctl stop cameralink.service 2>/dev/null || true

echo "[2/6] Installing required packages..."
sudo apt-get update
sudo apt-get install -y gphoto2 python3-venv python3-pip python3-gphoto2 libglib2.0-bin avahi-daemon curl network-manager

echo "[3/6] Updating the Python environment..."
python3 -m venv --system-site-packages "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip wheel
"$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"

echo "[4/6] Preserving data and refreshing permissions..."
mkdir -p "$ROOT/data" "$ROOT/captures"
if [[ ! -f "$ROOT/.env" ]]; then
  install -m 0600 "$ROOT/.env.example" "$ROOT/.env"
fi
sudo chown -R "$USER_NAME":"$USER_NAME" "$ROOT/data" "$ROOT/captures" "$ROOT/.env"
chmod +x "$ROOT"/scripts/*.sh
sudo usermod -aG plugdev "$USER_NAME" || true

if [[ "${1:-}" == "--enable-poweroff" ]]; then
  # Allow only CameraLink's tiny fixed poweroff helper to run without a password.
  sudo install -o root -g root -m 0755 "$ROOT/scripts/cameralink-poweroff" /usr/local/sbin/cameralink-poweroff
  echo "$USER_NAME ALL=(root) NOPASSWD: /usr/local/sbin/cameralink-poweroff \"\"" | sudo tee /etc/sudoers.d/cameralink-poweroff >/dev/null
  sudo chmod 0440 /etc/sudoers.d/cameralink-poweroff
  sudo visudo -cf /etc/sudoers.d/cameralink-poweroff >/dev/null
fi

echo "[5/6] Reinstalling and enabling the boot service..."
sed -e "s|__USER__|$USER_NAME|g" -e "s|__ROOT__|$ROOT|g" "$SERVICE_TEMPLATE" | sudo tee "$SERVICE_FILE" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable cameralink.service
sudo systemctl restart cameralink.service

echo "[6/6] Checking the API..."
for _ in {1..25}; do
  if curl -fsS http://127.0.0.1:8000/api/auth/status >/dev/null; then
    echo "CameraLink is responding."
    break
  fi
  sleep 1
done

sudo systemctl --no-pager --full status cameralink.service || true
echo
echo "Update complete. Existing .env, presets, captures, and SD-card files were not deleted."
echo "Logs: journalctl -u cameralink -f"
