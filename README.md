# CameraLink Pi

Control a USB-tethered camera from a phone or computer on your local network. CameraLink Pi combines a browser interface, a Raspberry Pi, and libgphoto2.

- Live View, exposure controls, autofocus, and manual focus steps
- Still photos, intervalometer, Bulb exposure, and a double-exposure workflow
- Movie recording to the camera's SD card, supported exposure changes during recording, and manually triggered Fast and Slow focus pulls
- Timed Keep Awake and an optional copy/paste workflow for AI-assisted exposure suggestions

## Tested hardware and software

| Component | Tested setup |
| --- | --- |
| Raspberry Pi | Raspberry Pi 3 Model B, board revision 1.2 |
| OS | 64-bit Debian 13 (Trixie) userspace with Raspberry Pi kernel 6.18.34+rpt-rpi-v8 |
| Runtime | Python 3.13, gphoto2 CLI 2.5.28, libgphoto2 2.5.31 |
| Camera | Canon EOS 60D via USB data cable |
| Focus-pull lens | Canon EF-S 18–200mm f/3.5–5.6 IS |

Use 64-bit Raspberry Pi OS based on Debian 13 for a comparable setup. The exact image edition on the development Pi was not recorded.

### Camera compatibility

The **Canon EOS 60D** is the verified model for this release. Movie start/stop, video to SD, exposure changes while recording, Live View, and focus pulls were exercised on the 60D. Lens drive and setting availability depend on the lens, camera mode, firmware, and libgphoto2 version. Fast focus pulls were timed on hardware outside recording, and the Slow pull was verified in a saved clip.

The EOS 550D/T2i, 600D/T3i, 650D/T4i, 7D, 5D Mark II, 5D Mark III, and 6D are **untested candidates** with upstream remote-capture or viewfinder support. Camera detection alone does not establish compatibility. Movie recording and lens drive use Canon-specific controls, and still capture requires a camera that exposes an SD/card capture target. Check [gPhoto’s remote-control compatibility table](https://gphoto.github.io/doc/remote/) before trying another model.

## Install on the Pi

Connect the Pi to a trusted local network. Run these commands as a regular Pi user with sudo access, from a directory you can keep for the installation.

```bash
sudo apt update
sudo apt install -y git
git clone https://github.com/Levvibe/cameralink-pi.git
cd cameralink-pi
bash scripts/install.sh
```

If you downloaded the release ZIP, unzip it on the Pi, enter the extracted folder, and run `bash scripts/install.sh`. The installer sets up Python and camera dependencies and enables a systemd service at boot. Keep the source folder in place while using the service.

1. Put an SD card in the camera and connect it to the Pi with a USB **data** cable. Power the camera on.
2. On your phone or computer, join the same network and open the address printed by the installer. If the address changes, run `hostname -I` on your Pi and open its LAN address on port **8000**. You can also use the Pi's own `.local` hostname if your network supports it.
3. For photos, choose a still mode on the camera and open **Live View**, **Exposure**, or **Capture**. Picture settings depend on the selected mode.
4. For video, turn the camera dial to **Movie**, set manual movie exposure if you want direct control, and tap **Start Recording**. Use **Pull closer** or **Pull farther** during the take. **Fast** and **Slow** change the pace of the move. Lens moves are relative, so rehearse each pull from your starting focus. Tap **Stop Recording** to save to the camera SD card.
5. To keep the camera responsive, set a duration under **Keep Awake**. To use the external AI assistant, open **Presets**, copy the prompt, share the reference image with your chosen chat app, then paste the suggested JSON back into CameraLink. CameraLink validates it against camera-reported settings.

## Configuration and troubleshooting

- Keep port 8000 on a trusted local network. For shared Wi-Fi, set your own `CAMERALINK_PIN` in the Pi's `.env` and run `sudo systemctl restart cameralink`. This local HTTP interface does not encrypt traffic.
- If camera access is busy, close any desktop camera importer and refresh controls. On the Pi, run `journalctl -u cameralink -n 50` to see service errors. For standalone `gphoto2 --auto-detect`, first release the camera in CameraLink.
- To set up a separate field network with NetworkManager, run `bash scripts/setup_hotspot.sh` from a local terminal or Ethernet session. The script prompts for a hotspot password and prints the browser address. Switching Wi-Fi can disconnect SSH.
- After updating the source, run `bash scripts/update.sh` from the install folder. The scripts use the existing local `.env`, presets, and capture directory.
- For optional browser shutdown, configure a PIN and run `bash scripts/install.sh --enable-poweroff`. This installs a fixed shutdown helper and limits passwordless sudo to that specific command without arguments. Standard installs can shut down at the Pi terminal using `sudo poweroff`.

## Development

From an installed checkout, run `.venv/bin/python -m pytest -q`. To try the UI without a camera, install `requirements.txt` into a Python virtual environment and run `CAMERALINK_FAKE_CAMERA=1 python -m uvicorn app.main:app`.

Released under the [MIT License](LICENSE).
