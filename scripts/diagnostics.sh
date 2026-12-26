#!/usr/bin/env bash
set -u

echo "=== System ==="
uname -a
python3 --version
gphoto2 --version | head -n 4

echo -e "\n=== USB devices ==="
lsusb

echo -e "\n=== Camera detection ==="
gphoto2 --auto-detect

echo -e "\n=== Camera summary ==="
gphoto2 --summary

echo -e "\n=== Important camera controls ==="
for name in iso shutterspeed aperture whitebalance imageformat capturetarget bulb autofocusdrive manualfocusdrive eosviewfinder; do
  echo "--- $name ---"
  gphoto2 --get-config "$name" 2>&1 | sed -n '1,30p'
done

echo -e "\n=== Service ==="
systemctl --no-pager --full status cameralink.service
