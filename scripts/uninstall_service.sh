#!/usr/bin/env bash
set -euo pipefail
sudo systemctl disable --now cameralink.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/cameralink.service
sudo systemctl daemon-reload
echo "CameraLink service removed. Project files and captures were kept."
