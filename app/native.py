"""Keep one libgphoto2 connection for the preview, lens and exposure controls."""
import os
import subprocess
import threading
import time
from contextlib import contextmanager, suppress

import gphoto2 as gp

from .gphoto import ConfigValue, ESSENTIAL_CONTROLS, GPhoto2, GPhotoError, _match_choice


class NativeCamera(GPhoto2):
    native = True

    def __init__(self, *args):
        super().__init__(*args)
        self.device = None
        self.lock = threading.RLock()
        self.recording = False
        self.last_use = 0

    @contextmanager
    def session(self):
        with self.lock:
            try:
                if self.device is None:
                    camera = gp.Camera()
                    try:
                        camera.init()
                    except gp.GPhoto2Error as exc:
                        if exc.code != -53:
                            raise
                        # Release only the EOS desktop photo mount on the Pi.
                        bus = f"/run/user/{os.getuid()}/bus"
                        try:
                            subprocess.run(
                                ["gio", "mount", "-u", "gphoto2://Canon_Inc._Canon_Digital_Camera/"],
                                env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + bus},
                                timeout=4, capture_output=True, check=True,
                            )
                        except (OSError, subprocess.SubprocessError) as problem:
                            raise GPhotoError("Camera USB is busy. Close the camera importer and retry.") from problem
                        time.sleep(0.3)
                        camera = gp.Camera()
                        camera.init()
                    self.device = camera
                yield self.device
            except gp.GPhoto2Error as exc:
                if not self.recording and not self._live_thread:
                    self.close()
                if exc.code == -105:
                    raise GPhotoError("Wake the camera and check its USB connection.") from exc
                raise GPhotoError(f"Canon USB: {exc}") from exc
            finally:
                self.last_use = time.monotonic()

    def close(self):
        with self.lock:
            if self.device and not self.recording:
                with suppress(gp.GPhoto2Error):
                    self.device.exit()
                self.device = None

    def _run(self, *args, **kwargs):
        with self.lock:
            if self.recording:
                raise GPhotoError("Stop recording first.")
            self.close()
            return super()._run(*args, **kwargs)

    def auto_detect(self):
        with self.lock:
            if self.device and not self._live_thread and not self.recording and time.monotonic() - self.last_use > 60:
                self.close()
            try:
                found = [{"model": model, "port": port} for model, port in gp.Camera.autodetect()]
            except gp.GPhoto2Error as exc:
                raise GPhotoError(str(exc)) from exc
            if not found:
                self.close()
            return found

    def version(self):
        return "libgphoto2 " + gp.gp_library_version(gp.GP_VERSION_SHORT)[0]

    @staticmethod
    def describe(widget, path):
        kind = widget.get_type()
        radio = kind in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU)
        choices = list(widget.get_choices()) if radio else None
        label = widget.get_label()
        style = "RADIO" if radio else "TOGGLE" if kind == gp.GP_WIDGET_TOGGLE else "TEXT"
        return ConfigValue(path, label, bool(widget.get_readonly()), style, str(widget.get_value()), choices)

    def essential_controls(self):
        with self.session() as camera:
            tree = camera.get_config()
            controls = {}
            for name in (*ESSENTIAL_CONTROLS, "autoexposuremode"):
                try:
                    widget = tree.get_child_by_name(name)
                    config = self.describe(widget, name)
                    if name in ("autoexposuremode", "capturetarget", "battery"):
                        config.readonly = True
                    controls[name] = config.to_dict()
                except gp.GPhoto2Error:
                    controls[name] = None
            if not any(controls.values()):
                raise GPhotoError("Camera returned no settings. Wake the camera and refresh controls.")
            return controls

    @staticmethod
    def write(camera, name, value):
        widget = camera.get_single_config(name)
        config = NativeCamera.describe(widget, name)
        if config.readonly:
            raise GPhotoError(f"{name} is read-only in this mode.")
        value = _match_choice(config, value)
        widget.set_value(int(value) if config.type == "TOGGLE" else value)
        camera.set_single_config(name, widget)
        return config

    def reference_frame(self):
        with self.lock:
            try:
                return self.frame()
            finally:
                if not self._live_thread and not self.recording:
                    self.close()

    def ensure_card_target(self):
        self.close()
        return super().ensure_card_target()

    def set_config(self, path, value):
        if path.startswith("/"):
            return super().set_config(path, value)
        with self.session() as camera:
            if self.recording and path not in ("iso", "aperture", "shutterspeed", "whitebalance"):
                raise GPhotoError("Only exposure and white balance can be adjusted while filming.")
            self.write(camera, path, value)
            for _ in range(5):
                result = self.describe(camera.get_single_config(path), path)
                if result.current == str(value):
                    return result
                time.sleep(0.05)
            raise GPhotoError(f"Camera kept {path} at {result.current}. Check the camera exposure mode.")

    def keep_awake(self):
        with self.session() as camera:
            camera.wait_for_event(50)
            camera.get_storageinfo()

    def frame(self):
        with self.session() as camera:
            preview = camera.capture_preview()
            return bytes(preview.get_data_and_size())

    def start_liveview_stream(self, on_frame, on_error):
        self._live_stop.clear()
        on_frame(self.frame())

        def preview():
            while not self._live_stop.wait(0.05):
                try:
                    on_frame(self.frame())
                except GPhotoError as exc:
                    self.close()
                    on_error(str(exc))
                    break

        self._live_thread = threading.Thread(target=preview, daemon=True)
        self._live_thread.start()

    def stop_liveview_stream(self):
        self._live_stop.set()
        if self._live_thread:
            self._live_thread.join()
            self._live_thread = None
        if not self.recording:
            self.close()

    def drive(self, name, value):
        with self.session() as camera:
            if not self._live_thread:
                self.frame()
            try:
                return self.write(camera, name, value)
            finally:
                if not self._live_thread and not self.recording:
                    self.close()

    def autofocus(self):
        self.drive("autofocusdrive", 1)

    def pull_step(self, direction, filming, widget):
        with self.session() as camera:
            if not (self.recording if filming else self._live_thread):
                raise GPhotoError("Focus pull stopped with the camera session.")
            # Reuse the validated drive command for this pull only.
            if widget is None:
                widget = camera.get_single_config("manualfocusdrive")
                config = self.describe(widget, "manualfocusdrive")
                if config.readonly:
                    raise GPhotoError("Focus drive is unavailable. Check the lens AF switch.")
                widget.set_value(_match_choice(config, direction.title() + " 2"))
            widget.set_changed(1)
            camera.set_single_config("manualfocusdrive", widget)
            return widget

    def manual_focus(self, direction, step):
        if step == "limit":
            with self.session() as camera:
                try:
                    if not self._live_thread:
                        self.frame()
                    # The 60D exposes relative drive only. Bound travel for the EF-S 18-200.
                    for _ in range(16):
                        result = self.write(camera, "manualfocusdrive", f"{direction.title()} 3")
                        time.sleep(0.15)
                    return result
                finally:
                    if not self._live_thread and not self.recording:
                        self.close()
        size = {"small": 1, "medium": 2, "large": 3}[step]
        return self.drive("manualfocusdrive", f"{direction.title()} {size}")

    def movie_start(self):
        with self.session() as camera:
            if camera.get_single_config("autoexposuremode").get_value() != "Movie":
                raise GPhotoError("Set the physical dial to Movie mode.")
            if camera.get_single_config("movierecordtarget").get_value() == "Card":
                raise GPhotoError("Camera is already recording. Stop it on the camera first.")
            self.frame()
            self.write(camera, "capturetarget", "Memory card")
            self.write(camera, "movierecordtarget", "Card")
            self.recording = True
            try:
                for _ in range(10):
                    time.sleep(0.1)
                    if self.movie_running():
                        return
                raise GPhotoError("Recording was not confirmed. Check the SD card and camera display.")
            except Exception:
                self.movie_stop()
                raise

    def movie_running(self):
        with self.session() as camera:
            return camera.get_single_config("movierecordtarget").get_value() == "Card"

    def movie_stop(self):
        with self.session() as camera:
            if self.movie_running():
                self.write(camera, "movierecordtarget", "None")
            for _ in range(20):
                time.sleep(0.1)
                if not self.movie_running():
                    self.recording = False
                    self.close()
                    return
            raise GPhotoError("Stop not confirmed. Check the camera recording indicator.")
