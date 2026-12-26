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

echo "[1/6] Installing system packages..."
sudo apt-get update
sudo apt-get install -y gphoto2 python3-venv python3-pip python3-gphoto2 libglib2.0-bin avahi-daemon curl network-manager

echo "[2/6] Creating Python virtual environment..."
python3 -m venv --system-site-packages "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip wheel
"$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"

echo "[3/6] Preparing writable directories..."
mkdir -p "$ROOT/data" "$ROOT/captures"
chown -R "$USER_NAME":"$USER_NAME" "$ROOT/data" "$ROOT/captures"
if [[ ! -f "$ROOT/.env" ]]; then
  install -m 0600 "$ROOT/.env.example" "$ROOT/.env"
fi

# plugdev is the conventional group used by libgphoto2 udev rules on Debian/Raspberry Pi OS.
sudo usermod -aG plugdev "$USER_NAME" || true

if [[ "${1:-}" == "--enable-poweroff" ]]; then
  # Allow only CameraLink's tiny fixed poweroff helper to run without a password.
  sudo install -o root -g root -m 0755 "$ROOT/scripts/cameralink-poweroff" /usr/local/sbin/cameralink-poweroff
  echo "$USER_NAME ALL=(root) NOPASSWD: /usr/local/sbin/cameralink-poweroff \"\"" | sudo tee /etc/sudoers.d/cameralink-poweroff >/dev/null
  sudo chmod 0440 /etc/sudoers.d/cameralink-poweroff
  sudo visudo -cf /etc/sudoers.d/cameralink-poweroff >/dev/null
fi

echo "[4/6] Installing systemd service..."
sed -e "s|__USER__|$USER_NAME|g" -e "s|__ROOT__|$ROOT|g" "$SERVICE_TEMPLATE" | sudo tee "$SERVICE_FILE" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now cameralink.service

echo "[5/6] Waiting for the web service..."
for _ in {1..20}; do
  if curl -fsS http://127.0.0.1:8000/api/auth/status >/dev/null; then break; fi
  sleep 1
done

echo "[6/6] Installation complete."
echo
echo "Open: http://$(hostname -I | awk '{print $1}'):8000"
echo "Service: sudo systemctl status cameralink"
echo "Logs:    journalctl -u cameralink -f"
echo
echo "Log out and back in (or reboot) so the plugdev group membership is fully applied."
