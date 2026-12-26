from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any, Callable

from .ai_assistant import build_external_ai_prompt, parse_external_ai_response
from .composite import BlendMode, choose_processable_image, create_double_exposure, create_overlay_preview
from .config import Settings
from .gphoto import ConfigValue, GPhoto2, GPhotoError


class CameraService:
    def __init__(self, camera: GPhoto2, settings: Settings):
        self.camera = camera
        self.native = getattr(camera, "native", False)
        self.settings = settings
        self.camera_lock = asyncio.Lock()
        self.state_lock = asyncio.Lock()

        self._camera_info_cache: dict[str, Any] | None = None
        self._camera_info_cached_at = 0.0
        self._controls_cache: dict[str, Any] = {}

        self.liveview_active = False
        self.liveview_frame: bytes | None = None
        self.liveview_updated_at: float | None = None
        self.liveview_error: str | None = None

        self.bulb_active = False
        self.bulb_started_at: float | None = None
        self.bulb_deadline: float | None = None
        self.bulb_reason: str | None = None
        self.bulb_method: str | None = None
        self.bulb_timer_task: asyncio.Task[None] | None = None

        self.awake_until = 0.0
        self.awake_task = None
        self.awake_error = None
        self.movie_active = False
        self.movie_started_at: float | None = None
        self.movie_error: str | None = None
        self.pulling_focus = False
        self.movie_task: asyncio.Task[None] | None = None

        self.interval_task: asyncio.Task[None] | None = None
        self.interval_state: dict[str, Any] = self._blank_interval_state()

        self.double_state: dict[str, Any] = self._blank_double_state()

    async def _call(self, fn: Callable[..., Any], *args: Any, during_movie: bool = False, **kwargs: Any) -> Any:
        async with self.camera_lock:
            if self.movie_active and not during_movie:
                raise GPhotoError("Stop the movie recording before using other camera controls.")
            result = await asyncio.to_thread(fn, *args, **kwargs)
            self._mark_camera_ok()
            return result

    def _mark_camera_ok(self) -> None:
        if self._camera_info_cache:
            self._camera_info_cache["connected"] = True
            self._camera_info_cache["error"] = None

    async def _pause_liveview_for_action(self) -> bool:
        was_live = self.liveview_active
        if was_live:
            await self.stop_liveview()
        return was_live

    async def _resume_liveview_after_action(self, was_live: bool) -> None:
        if was_live and not self.movie_active and not self.bulb_active and not self.interval_state.get("active"):
            with contextlib.suppress(GPhotoError):
                await self.start_liveview()

    async def camera_info(self, force: bool = False) -> dict[str, Any]:
        # Do not re-open a USB session every second just because the phone polls status.
        # Frequent --auto-detect calls can make an older Canon LCD visibly blink.
        if (
            not force
            and self._camera_info_cache is not None
            and time.monotonic() - self._camera_info_cached_at < (3 if self.native else 15)
        ):
            return dict(self._camera_info_cache)
        if self.liveview_active or self.bulb_active or self.movie_active:
            return dict(self._camera_info_cache or {
                "connected": True,
                "cameras": [],
                "gphoto_version": None,
                "error": None,
            })
        try:
            cameras = await self._call(self.camera.auto_detect)
            info = {
                "connected": bool(cameras),
                "cameras": cameras,
                "gphoto_version": await self._call(self.camera.version),
                "error": None,
            }
        except GPhotoError as exc:
            info = {"connected": False, "cameras": [], "gphoto_version": None, "error": str(exc)}
        self._camera_info_cache = info
        self._camera_info_cached_at = time.monotonic()
        return dict(info)

    async def diagnostics(self) -> dict[str, Any]:
        if self.bulb_active:
            raise GPhotoError("Diagnostics are paused while Bulb owns the camera USB session. Stop the exposure first.")
        was_live = await self._pause_liveview_for_action()
        try:
            result: dict[str, Any] = {"camera": await self.camera_info(force=True)}
            for name, function in (("summary", self.camera.summary), ("storage", self.camera.storage_info)):
                try:
                    result[name] = await self._call(function)
                except GPhotoError as exc:
                    result[name] = None
                    result[f"{name}_error"] = str(exc)
            try:
                result["config_count"] = len(await self._call(self.camera.list_config, force=True))
            except GPhotoError as exc:
                result["config_count"] = 0
                result["config_error"] = str(exc)
            try:
                result["bulb_capabilities"] = await self._call(self.camera.bulb_capabilities)
                result["bulb_shutter_state"] = await self._call(self.camera.bulb_shutter_state)
            except GPhotoError as exc:
                result["bulb_capabilities"] = {"supported": False, "error": str(exc)}
            return result
        finally:
            await self._resume_liveview_after_action(was_live)

    async def essential_controls(self, force: bool = False) -> dict[str, Any]:
        if self.native and not self.bulb_active:
            self._controls_cache = await self._call(self.camera.essential_controls, during_movie=True)
            return dict(self._controls_cache)
        if self.movie_active:
            return dict(self._controls_cache)
        if self.bulb_active:
            if self._controls_cache:
                return dict(self._controls_cache)
            raise GPhotoError("Camera controls are unavailable while a Bulb exposure is active.")
        if self.liveview_active and self._controls_cache and not force:
            return dict(self._controls_cache)
        was_live = await self._pause_liveview_for_action()
        try:
            self._controls_cache = await self._call(self.camera.essential_controls)
            return dict(self._controls_cache)
        finally:
            await self._resume_liveview_after_action(was_live)

    async def config_paths(self) -> list[str]:
        if self.bulb_active:
            raise GPhotoError("Advanced configuration is unavailable during a Bulb exposure.")
        was_live = await self._pause_liveview_for_action()
        try:
            return await self._call(self.camera.list_config)
        finally:
            await self._resume_liveview_after_action(was_live)

    async def get_config(self, path: str) -> dict[str, Any]:
        if self.bulb_active:
            raise GPhotoError("Advanced configuration is unavailable during a Bulb exposure.")
        was_live = await self._pause_liveview_for_action()
        try:
            config: ConfigValue = await self._call(self.camera.get_config, path)
            return config.to_dict()
        finally:
            await self._resume_liveview_after_action(was_live)

    async def _set_config_no_pause(self, path: str, value: Any) -> dict[str, Any]:
        if self.native and path in {"iso", "aperture", "shutterspeed", "whitebalance", "picturestyle", "focusmode", "drivemode", "meteringmode", "exposurecompensation", "imageformat"} and not self.bulb_active:
            config = await self._call(self.camera.set_config, path, value, during_movie=True)
            return config.to_dict()
        if self.movie_active:
            raise GPhotoError("Stop the movie recording before changing camera settings.")
        if self.bulb_active:
            raise GPhotoError("Stop the active Bulb exposure before changing camera settings.")
        resolved = await self._call(self.camera.resolve_path, path) if not path.startswith("/") else path
        leaf = (resolved or path).rsplit("/", 1)[-1].lower()
        blocked_actions = {
            "bulb",
            "eosremoterelease",
            "remoterelease",
            "autofocusdrive",
            "manualfocusdrive",
            "capture",
            "eosviewfinder",
            "viewfinder",
            "movierecordtarget",
            "movierecord",
            "movie",
            "eosmovieswitch",
        }
        if leaf in blocked_actions or any(word in leaf for word in ("delete", "erase", "format")):
            raise GPhotoError(
                "That action is blocked in Advanced Configuration. Use CameraLink's dedicated, timed control so "
                "command locking and safety cleanup remain active."
            )
        config: ConfigValue = await self._call(self.camera.set_config, resolved or path, value)
        return config.to_dict()

    async def set_config(self, path: str, value: Any) -> dict[str, Any]:
        was_live = False if self.native and not path.startswith("/") else await self._pause_liveview_for_action()
        try:
            updated = await self._set_config_no_pause(path, value)
            await self._refresh_control_cache_entry(path, updated)
            return updated
        finally:
            await self._resume_liveview_after_action(was_live)

    async def _refresh_control_cache_entry(self, path_or_name: str, updated: dict[str, Any]) -> None:
        for name, config in self._controls_cache.items():
            if name == path_or_name or (config and config.get("path") == updated.get("path")):
                self._controls_cache[name] = updated

    async def set_named_control(self, name: str, value: Any) -> dict[str, Any]:
        return await self.set_config(name, value)

    async def apply_values(self, values: dict[str, Any]) -> dict[str, Any]:
        was_live = False if self.native else await self._pause_liveview_for_action()
        applied: dict[str, Any] = {}
        skipped: dict[str, str] = {}
        try:
            for name, value in values.items():
                try:
                    applied[name] = await self._set_config_no_pause(name, value)
                    await self._refresh_control_cache_entry(name, applied[name])
                except GPhotoError as exc:
                    skipped[name] = str(exc)
            return {"applied": applied, "skipped": skipped}
        finally:
            await self._resume_liveview_after_action(was_live)

    async def capture(self, backup_to_pi: bool = False) -> dict[str, Any]:
        if self.bulb_active:
            raise GPhotoError("Stop the active Bulb exposure before taking another photo.")
        was_live = await self._pause_liveview_for_action()
        try:
            return await self._call(self.camera.capture, backup_to_pi)
        finally:
            await self._resume_liveview_after_action(was_live)

    async def autofocus(self) -> None:
        if self.bulb_active:
            raise GPhotoError("Autofocus is unavailable during a Bulb exposure.")
        was_live = False if self.native else await self._pause_liveview_for_action()
        try:
            await self._call(self.camera.autofocus)
        finally:
            await self._resume_liveview_after_action(was_live)

    async def manual_focus(self, direction: str, step: str) -> dict[str, Any]:
        if self.bulb_active:
            raise GPhotoError("Manual focus drive is unavailable during a Bulb exposure.")
        if self.pulling_focus:
            raise GPhotoError("A focus pull is already running.")
        if step in ("pull", "fast"):
            filming = self.movie_active
            if not self.native or not (self.liveview_active or filming):
                raise GPhotoError("Start Live View or recording to pull focus.")
            self.pulling_focus = True
            try:
                # Pace each step on the Pi, independent of phone and Wi-Fi latency.
                widget = None
                for index in range(76):
                    if filming != self.movie_active or not (filming or self.liveview_active):
                        raise GPhotoError("Focus pull stopped with the camera session.")
                    started = time.monotonic()
                    widget = await self._call(
                        self.camera.pull_step, direction, filming, widget, during_movie=filming
                    )
                    edge = min(index, 75 - index, 10)
                    pace = 0.018 if step == "fast" else 0.045
                    interval = pace * (1 + (1 - edge / 10) ** 2)
                    await asyncio.sleep(max(0.002, interval - (time.monotonic() - started)))
                return {"direction": direction, "completed": True}
            finally:
                self.pulling_focus = False
        # Manual focus commands generally require Live View enabled. The persistent stream
        # owns the device, so stop it briefly, issue the drive step, then restore it.
        was_live = False if self.native else await self._pause_liveview_for_action()
        try:
            if step == "limit" and not self.native:
                raise GPhotoError("Full focus travel needs the native camera driver.")
            config: ConfigValue = await self._call(self.camera.manual_focus, direction, step)
            return config.to_dict()
        finally:
            await self._resume_liveview_after_action(was_live)

    # ---------- Live View ----------

    async def start_liveview(self) -> None:
        async with self.state_lock:
            if self.liveview_active:
                return
            if self.bulb_active:
                raise GPhotoError("Live View cannot start while a Bulb exposure is active.")
            if self.movie_active:
                raise GPhotoError("USB Live View is unavailable during movie recording.")
            loop = asyncio.get_running_loop()

            def on_frame(frame: bytes) -> None:
                loop.call_soon_threadsafe(self._accept_liveview_frame, frame)

            def on_error(message: str) -> None:
                loop.call_soon_threadsafe(self._accept_liveview_error, message)

            await self._call(self.camera.start_liveview_stream, on_frame, on_error)
            self.liveview_active = True
            self.liveview_error = None

    def _accept_liveview_frame(self, frame: bytes) -> None:
        if not self.liveview_active:
            return
        self.liveview_frame = frame
        self.liveview_updated_at = time.time()
        self.liveview_error = None

    def _accept_liveview_error(self, message: str) -> None:
        if self.liveview_active:
            self.liveview_error = message
            if self.native:
                self.liveview_active = False
                self.liveview_frame = None
                self._camera_info_cache = None
                self._controls_cache.clear()

    async def stop_liveview(self) -> None:
        async with self.state_lock:
            was_active = self.liveview_active
            self.liveview_active = False
        if was_active:
            await self._call(self.camera.stop_liveview_stream)
        self.liveview_frame = None

    # ---------- Bulb ----------

    async def start_movie(self) -> dict[str, Any]:
        if self.movie_active:
            return self.movie_status()
        await self.stop_liveview()
        async with self.state_lock:
            if self.movie_active:
                return self.movie_status()
            if self.bulb_active or self.interval_state.get("active") or self.double_state.get("active"):
                raise GPhotoError("Finish the current camera operation before recording video.")
            self.movie_active = True
            self.movie_error = None
            try:
                await self._call(self.camera.movie_start, during_movie=True)
                self.movie_started_at = time.time()
                self.movie_task = asyncio.create_task(self._watch_movie(), name="cameralink-movie-watch")
            except BaseException:
                self.movie_active = bool(getattr(self.camera, "recording", False))
                self.movie_started_at = time.time() if self.movie_active else None
                raise
        return self.movie_status()

    async def _watch_movie(self) -> None:
        try:
            deadline = time.monotonic() + 1799
            while time.monotonic() < deadline and await self._call(self.camera.movie_running, during_movie=True):
                await asyncio.sleep(1)
        except GPhotoError as exc:
            self.movie_error = str(exc)
        try:
            await self.stop_movie()
        except GPhotoError:
            pass

    async def stop_movie(self) -> dict[str, Any]:
        async with self.state_lock:
            if not self.movie_active:
                return self.movie_status()
            try:
                await self._call(self.camera.movie_stop, during_movie=True)
            except GPhotoError as exc:
                self.movie_error = str(exc)
                raise
            finally:
                self.movie_active = bool(getattr(self.camera, "recording", False))
                if not self.movie_active:
                    self.movie_started_at = None
                if self.movie_task and self.movie_task is not asyncio.current_task():
                    self.movie_task.cancel()
                self.movie_task = None
        return self.movie_status()

    def movie_status(self) -> dict[str, Any]:
        elapsed = time.time() - self.movie_started_at if self.movie_started_at else 0
        return {
            "active": self.movie_active,
            "starting": self.movie_active and self.movie_started_at is None,
            "elapsed_seconds": round(elapsed, 1),
            "error": self.movie_error,
            "destination": "camera SD card",
        }

    async def bulb_capabilities(self) -> dict[str, Any]:
        if self.bulb_active:
            return {"supported": True, "active": True, "method": self.bulb_method}
        was_live = await self._pause_liveview_for_action()
        try:
            return await self._call(self.camera.bulb_capabilities)
        finally:
            await self._resume_liveview_after_action(was_live)

    async def start_bulb(
        self,
        seconds: float | None = None,
        safety_seconds: int | None = None,
        strategy: str = "auto",
    ) -> dict[str, Any]:
        await self.stop_liveview()
        async with self.state_lock:
            if self.bulb_active:
                raise GPhotoError("A Bulb exposure is already active.")
            duration = seconds if seconds is not None else float(safety_seconds or self.settings.bulb_max_seconds)
            if duration <= 0:
                raise GPhotoError("Bulb duration must be greater than zero.")
            duration = min(duration, 86400)

            # Count from before USB startup so short timed exposures are not lengthened
            # by process launch time. gphoto2 also has its own finite wait as a second
            # independent safety release if the asyncio timer ever fails.
            requested_at = time.time()
            control = await self._call(
                self.camera.bulb_start,
                strategy,
                min(duration + 10.0, 86410.0),
            )
            elapsed_startup = max(0.0, time.time() - requested_at)
            remaining = max(0.01, duration - elapsed_startup)

            self.bulb_active = True
            self.bulb_started_at = requested_at
            self.bulb_deadline = requested_at + duration
            self.bulb_reason = "timed" if seconds is not None else "hold-with-safety-timeout"
            self.bulb_method = control.get("method")
            self.bulb_timer_task = asyncio.create_task(self._bulb_auto_stop(remaining), name="cameralink-bulb-timer")
        return {**self.bulb_status(), "control": control}

    async def _bulb_auto_stop(self, seconds: float) -> None:
        try:
            await asyncio.sleep(seconds)
            await self.stop_bulb(reason="timer")
        except asyncio.CancelledError:
            raise

    async def stop_bulb(self, reason: str = "user") -> dict[str, Any]:
        release_result: dict[str, Any] | None = None
        async with self.state_lock:
            if not self.bulb_active:
                return self.bulb_status()
            try:
                release_result = await self._call(self.camera.bulb_stop)
            finally:
                self.bulb_active = False
                self.bulb_reason = reason
                self.bulb_deadline = None
                timer = self.bulb_timer_task
                self.bulb_timer_task = None
                if timer and timer is not asyncio.current_task():
                    timer.cancel()
        return {**self.bulb_status(), "release": release_result}

    def bulb_status(self) -> dict[str, Any]:
        elapsed = time.time() - self.bulb_started_at if self.bulb_active and self.bulb_started_at else 0
        remaining = max(0.0, self.bulb_deadline - time.time()) if self.bulb_active and self.bulb_deadline else None
        return {
            "active": self.bulb_active,
            "started_at": self.bulb_started_at,
            "elapsed_seconds": round(elapsed, 1),
            "remaining_seconds": round(remaining, 1) if remaining is not None else None,
            "reason": self.bulb_reason,
            "method": self.bulb_method,
        }

    # ---------- Intervalometer ----------

    async def start_intervalometer(
        self,
        interval_seconds: float,
        shots: int,
        start_delay_seconds: float,
        backup_to_pi: bool,
    ) -> dict[str, Any]:
        if self.movie_active:
            raise GPhotoError("Stop the movie recording before starting an intervalometer sequence.")
        if self.interval_task and not self.interval_task.done():
            raise GPhotoError("An intervalometer sequence is already running.")
        if self.bulb_active:
            raise GPhotoError("Stop the Bulb exposure before starting the intervalometer.")
        await self.stop_liveview()
        self.interval_state = {
            "active": True,
            "requested_shots": shots,
            "completed_shots": 0,
            "interval_seconds": interval_seconds,
            "start_delay_seconds": start_delay_seconds,
            "backup_to_pi": backup_to_pi,
            "started_at": time.time(),
            "last_error": None,
        }
        self.interval_task = asyncio.create_task(
            self._interval_loop(interval_seconds, shots, start_delay_seconds, backup_to_pi),
            name="cameralink-intervalometer",
        )
        return dict(self.interval_state)

    async def _interval_loop(self, interval: float, shots: int, delay: float, backup: bool) -> None:
        try:
            if delay:
                await asyncio.sleep(delay)
            for index in range(shots):
                shot_started = time.monotonic()
                await self._call(self.camera.capture, backup)
                self.interval_state["completed_shots"] = index + 1
                if index < shots - 1:
                    await asyncio.sleep(max(0.0, interval - (time.monotonic() - shot_started)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # Keep task state readable even for unexpected hardware errors.
            self.interval_state["last_error"] = str(exc)
        finally:
            self.interval_state["active"] = False

    async def stop_intervalometer(self) -> dict[str, Any]:
        task = self.interval_task
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.interval_state["active"] = False
        return dict(self.interval_state)

    def interval_status(self) -> dict[str, Any]:
        return dict(self.interval_state)

    # ---------- Software double exposure ----------

    async def double_exposure_first(self) -> dict[str, Any]:
        if self.bulb_active or self.interval_state.get("active"):
            raise GPhotoError("Stop Bulb and intervalometer activity before starting a double exposure.")
        was_live = await self._pause_liveview_for_action()
        result = await self._call(self.camera.capture, True)
        first = choose_processable_image(result.get("saved", []))
        overlay = await asyncio.to_thread(create_overlay_preview, first, self.settings.capture_dir)
        self.double_state = {
            "active": True,
            "first": first.name,
            "second": None,
            "overlay": overlay.name,
            "composite": None,
            "mode": None,
            "started_at": time.time(),
            "liveview_was_active": was_live,
        }
        # The whole point of this workflow is alignment: automatically start
        # Live View after frame one even if it was off before. The overlay is
        # a separate Pi JPEG and never changes the SD-card original.
        with contextlib.suppress(GPhotoError):
            await self.start_liveview()
        return dict(self.double_state)

    async def double_exposure_complete(self, mode: BlendMode) -> dict[str, Any]:
        if not self.double_state.get("active") or not self.double_state.get("first"):
            raise GPhotoError("Capture the first double-exposure frame before capturing the second.")
        keep_liveview = bool(self.double_state.get("liveview_was_active"))
        was_live = await self._pause_liveview_for_action()
        try:
            result = await self._call(self.camera.capture, True)
            second = choose_processable_image(result.get("saved", []))
            first = self.settings.capture_dir / str(self.double_state["first"])
            output = await asyncio.to_thread(create_double_exposure, first, second, self.settings.capture_dir, mode)
            overlay_name = self.double_state.get("overlay")
            self.double_state.update(
                {
                    "active": False,
                    "second": second.name,
                    "overlay": None,
                    "composite": output.name,
                    "mode": mode,
                }
            )
            if overlay_name:
                with contextlib.suppress(OSError):
                    (self.settings.capture_dir / str(overlay_name)).unlink()
            return dict(self.double_state)
        finally:
            # Restore the user's original Live View preference, not the temporary
            # alignment stream CameraLink started after frame one.
            if keep_liveview:
                await self._resume_liveview_after_action(was_live)

    async def double_exposure_cancel(self) -> dict[str, Any]:
        # Cancel only forgets the workflow. It never deletes either source photo.
        # The generated low-resolution alignment preview is disposable and is
        # removed because it is not an original photograph.
        keep_liveview = bool(self.double_state.get("liveview_was_active"))
        overlay_name = self.double_state.get("overlay")
        if overlay_name:
            with contextlib.suppress(OSError):
                (self.settings.capture_dir / str(overlay_name)).unlink()
        if self.liveview_active and not keep_liveview:
            await self.stop_liveview()
        self.double_state = self._blank_double_state()
        return dict(self.double_state)

    def double_exposure_status(self) -> dict[str, Any]:
        return dict(self.double_state)

    # ---------- External AI bridge ----------

    async def external_ai_prompt(self) -> dict[str, str]:
        controls = await self.essential_controls()
        return {"prompt": build_external_ai_prompt(controls)}

    async def apply_external_ai_response(self, raw: str) -> dict[str, Any]:
        payload = parse_external_ai_response(raw)
        current = await self.essential_controls()
        allowed = {name for name, config in current.items() if config and not config.get("readonly")}
        rejected = {name: "Setting is not writable/exposed in the current camera mode." for name in payload["settings"] if name not in allowed}
        proposed = {name: value for name, value in payload["settings"].items() if name in allowed}
        result = await self.apply_values(proposed)
        result["skipped"].update(rejected)
        return {"recommendation": payload, **result}

    # ---------- Cleanup / files ----------

    def awake_status(self):
        remaining = max(0, self.awake_until - time.monotonic())
        return {"remaining": round(remaining, 1), "error": self.awake_error}

    async def set_awake(self, minutes):
        async with self.state_lock:
            if minutes and not self.native:
                raise GPhotoError("Keep Awake needs the native camera driver.")
            self.awake_error = None
            self.awake_until = time.monotonic() + minutes * 60 if minutes else 0
            if self.awake_task:
                self.awake_task.cancel()
                self.awake_task = None
            if minutes:
                self.awake_task = asyncio.create_task(self._maintain_awake())
            elif self.native and not (self.liveview_active or self.movie_active or self.bulb_active):
                await self._call(self.camera.close)
        return self.awake_status()

    async def _maintain_awake(self):
        while self.awake_until > time.monotonic():
            async with self.state_lock:
                if not (self.movie_active or self.bulb_active or self.liveview_active):
                    try:
                        await self._call(self.camera.keep_awake)
                        self.awake_error = None
                    except GPhotoError as exc:
                        self.awake_error = str(exc)
            await asyncio.sleep(min(12, max(0, self.awake_until - time.monotonic())))
        async with self.state_lock:
            if not (self.liveview_active or self.movie_active or self.bulb_active):
                await self._call(self.camera.close)
            self.awake_error = None
            self.awake_task = None

    async def release_camera(self) -> None:
        await self.set_awake(0)
        await self.stop_movie()
        await self.stop_liveview()
        await self.stop_intervalometer()
        if self.bulb_active:
            await self.stop_bulb(reason="release-camera")
        else:
            # Make sure a crashed/old live process cannot continue holding the USB interface.
            with contextlib.suppress(Exception):
                await self._call(self.camera.stop_liveview_stream)

    async def shutdown(self) -> None:
        with contextlib.suppress(Exception):
            await self.release_camera()

    def list_local_captures(self) -> list[dict[str, Any]]:
        files = []
        for path in sorted(self.settings.capture_dir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:120]:
            if path.name.startswith(".CameraLink_DoubleOverlay_"):
                continue
            if path.is_file():
                stat = path.stat()
                files.append({"name": path.name, "size": stat.st_size, "modified": stat.st_mtime})
        return files

    def local_capture_path(self, name: str) -> Path:
        safe = Path(name).name
        path = (self.settings.capture_dir / safe).resolve()
        if path.parent != self.settings.capture_dir.resolve() or not path.is_file():
            raise FileNotFoundError(safe)
        return path

    @staticmethod
    def _blank_interval_state() -> dict[str, Any]:
        return {
            "active": False,
            "requested_shots": 0,
            "completed_shots": 0,
            "interval_seconds": 0,
            "start_delay_seconds": 0,
            "backup_to_pi": False,
            "started_at": None,
            "last_error": None,
        }

    @staticmethod
    def _blank_double_state() -> dict[str, Any]:
        return {
            "active": False,
            "first": None,
            "second": None,
            "overlay": None,
            "composite": None,
            "mode": None,
            "started_at": None,
            "liveview_was_active": False,
        }
