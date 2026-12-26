from __future__ import annotations

import io
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from PIL import Image


class GPhotoError(RuntimeError):
    """A safe, user-displayable camera communication error."""


@dataclass(slots=True)
class CommandResult:
    stdout: str
    stderr: str
    returncode: int


@dataclass(slots=True)
class ConfigValue:
    path: str
    label: str = ""
    readonly: bool = True
    type: str = "TEXT"
    current: str = ""
    choices: list[str] | None = None
    bottom: float | None = None
    top: float | None = None
    step: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


PREFERRED_PATHS: dict[str, tuple[str, ...]] = {
    "iso": ("iso",),
    "shutterspeed": ("shutterspeed", "shutterspeed2"),
    "aperture": ("aperture",),
    "whitebalance": ("whitebalance",),
    "imageformat": ("imageformat", "imagequality"),
    "capturetarget": ("capturetarget",),
    "focusmode": ("focusmode",),
    "drivemode": ("drivemode",),
    "exposurecompensation": ("exposurecompensation", "exposurebiascompensation"),
    "picturestyle": ("picturestyle",),
    "meteringmode": ("meteringmode",),
    "battery": ("batterylevel", "battery"),
    "autoexposuremode": ("autoexposuremode",),
    "bulb": ("bulb",),
    "eosremoterelease": ("eosremoterelease", "remoterelease"),
    "autofocusdrive": ("autofocusdrive",),
    "manualfocusdrive": ("manualfocusdrive",),
    "viewfinder": ("eosviewfinder", "viewfinder"),
}

ESSENTIAL_CONTROLS = (
    "iso",
    "shutterspeed",
    "aperture",
    "whitebalance",
    "imageformat",
    "capturetarget",
    "focusmode",
    "drivemode",
    "exposurecompensation",
    "picturestyle",
    "meteringmode",
    "battery",
)


def parse_get_config(path: str, text: str) -> ConfigValue:
    config = ConfigValue(path=path, choices=[])
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("Label:"):
            config.label = line.split(":", 1)[1].strip()
        elif line.startswith("Readonly:"):
            config.readonly = line.split(":", 1)[1].strip() not in {"0", "false", "False"}
        elif line.startswith("Type:"):
            config.type = line.split(":", 1)[1].strip().upper()
        elif line.startswith("Current:"):
            config.current = line.split(":", 1)[1].strip()
        elif line.startswith("Choice:"):
            choice_text = line.split(":", 1)[1].strip()
            config.choices.append(re.sub(r"^\d+\s+", "", choice_text))
        elif line.startswith("Bottom:"):
            config.bottom = _float_or_none(line.split(":", 1)[1].strip())
        elif line.startswith("Top:"):
            config.top = _float_or_none(line.split(":", 1)[1].strip())
        elif line.startswith("Step:"):
            config.step = _float_or_none(line.split(":", 1)[1].strip())
    if not config.choices:
        config.choices = None
    return config


def _float_or_none(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


class GPhoto2:
    def __init__(self, executable: str = "gphoto2", timeout: float = 20, capture_dir: Path | None = None):
        self.executable = executable
        self.timeout = timeout
        self.capture_dir = (capture_dir or Path("captures")).resolve()
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        self._paths_cache: tuple[float, list[str]] = (0.0, [])
        self._resolved_cache: dict[str, str | None] = {}
        self._bulb_control: dict[str, Any] | None = None
        self._bulb_process: subprocess.Popen[str] | None = None
        self._bulb_stdout: list[str] = []
        self._bulb_stderr: list[str] = []
        self._bulb_reader_threads: list[threading.Thread] = []
        self._movie_process: subprocess.Popen[str] | None = None
        self._movie_log: deque[str] = deque(maxlen=100)
        self._movie_path: str | None = None
        self._movie_stop_value: str | None = None
        self._movie_reader: threading.Thread | None = None

        self._live_process: subprocess.Popen[bytes] | None = None
        self._live_thread: threading.Thread | None = None
        self._live_stop = threading.Event()
        self._live_stderr: list[bytes] = []

    def verify_installed(self) -> None:
        if os.path.sep in self.executable:
            exists = Path(self.executable).exists()
        else:
            exists = shutil.which(self.executable) is not None
        if not exists:
            raise GPhotoError(f"{self.executable!r} is not installed or not in PATH.")

    def _environment(self) -> dict[str, str]:
        return {**os.environ, "LANG": "C", "LC_ALL": "C"}

    def _run(
        self,
        args: Iterable[str],
        *,
        timeout: float | None = None,
        binary: bool = False,
    ) -> CommandResult | bytes:
        self.verify_installed()
        command = [self.executable, *[str(arg) for arg in args]]
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout or self.timeout,
                check=False,
                env=self._environment(),
            )
        except subprocess.TimeoutExpired as exc:
            raise GPhotoError(f"Camera command timed out after {exc.timeout} seconds.") from exc
        except OSError as exc:
            raise GPhotoError(f"Could not launch gphoto2: {exc}") from exc

        stderr = completed.stderr.decode("utf-8", errors="replace")
        if completed.returncode != 0:
            detail = stderr.strip() or completed.stdout.decode("utf-8", errors="replace").strip()
            raise GPhotoError(_friendly_error(detail))
        if binary:
            return bytes(completed.stdout)
        return CommandResult(
            stdout=completed.stdout.decode("utf-8", errors="replace"),
            stderr=stderr,
            returncode=completed.returncode,
        )

    def version(self) -> str:
        result = self._run(["--version"])
        assert isinstance(result, CommandResult)
        return result.stdout.strip().splitlines()[0] if result.stdout.strip() else "gphoto2"

    def auto_detect(self) -> list[dict[str, str]]:
        result = self._run(["--auto-detect"])
        assert isinstance(result, CommandResult)
        cameras: list[dict[str, str]] = []
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("Model") or set(stripped) <= {"-"}:
                continue
            match = re.match(r"(.+?)\s{2,}(\S+)$", stripped)
            if match:
                cameras.append({"model": match.group(1).strip(), "port": match.group(2).strip()})
        return cameras

    def summary(self) -> str:
        result = self._run(["--summary"], timeout=max(self.timeout, 30))
        assert isinstance(result, CommandResult)
        return result.stdout.strip()

    def storage_info(self) -> str:
        result = self._run(["--storage-info"], timeout=max(self.timeout, 30))
        assert isinstance(result, CommandResult)
        return result.stdout.strip()

    def list_config(self, *, force: bool = False) -> list[str]:
        cached_at, cached = self._paths_cache
        if not force and cached and time.monotonic() - cached_at < 30:
            return list(cached)
        result = self._run(["--list-config"], timeout=max(self.timeout, 30))
        assert isinstance(result, CommandResult)
        paths = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("/")]
        self._paths_cache = (time.monotonic(), paths)
        self._resolved_cache.clear()
        return list(paths)

    def get_config(self, path: str) -> ConfigValue:
        if not path.startswith("/"):
            resolved = self.resolve_path(path)
            if not resolved:
                raise GPhotoError(f"Camera does not expose a configuration named {path!r}.")
            path = resolved
        result = self._run(["--get-config", path])
        assert isinstance(result, CommandResult)
        return parse_get_config(path, result.stdout)

    def _set_config_raw(self, path: str, value: str | int | float | bool, *, wait_event: bool = False) -> None:
        args = ["--set-config-value", f"{path}={value}"]
        if wait_event:
            args.append("--wait-event=2s")
        result = self._run(args, timeout=max(self.timeout, 15))
        assert isinstance(result, CommandResult)

    def set_config(self, path: str, value: str | int | float | bool) -> ConfigValue:
        if not path.startswith("/"):
            resolved = self.resolve_path(path)
            if not resolved:
                raise GPhotoError(f"Camera does not expose a writable setting named {path!r}.")
            path = resolved
        current = self.get_config(path)
        if current.readonly:
            raise GPhotoError(f"{current.label or path} is read-only in the camera's current mode.")
        resolved_value = _match_choice(current, value)
        self._set_config_raw(path, resolved_value)
        return self.get_config(path)

    def resolve_path(self, name: str) -> str | None:
        if name.startswith("/"):
            return name
        if name in self._resolved_cache:
            return self._resolved_cache[name]
        leaves = PREFERRED_PATHS.get(name, (name,))
        paths = self.list_config()
        by_leaf = {path.rsplit("/", 1)[-1].lower(): path for path in paths}
        resolved = next((by_leaf[leaf.lower()] for leaf in leaves if leaf.lower() in by_leaf), None)
        self._resolved_cache[name] = resolved
        return resolved

    def essential_controls(self) -> dict[str, dict[str, Any] | None]:
        result: dict[str, dict[str, Any] | None] = {}
        for name in ESSENTIAL_CONTROLS:
            path = self.resolve_path(name)
            if not path:
                result[name] = None
                continue
            try:
                result[name] = self.get_config(path).to_dict()
            except GPhotoError:
                result[name] = None
        return result

    def ensure_card_target(self) -> ConfigValue:
        """Fail closed unless capturetarget can be verified as the memory card."""
        path = self.resolve_path("capturetarget")
        if not path:
            raise GPhotoError(
                "CameraLink cannot verify the capture destination because this camera did not expose capturetarget. "
                "For SD safety, capture is blocked rather than risking a temporary-RAM-only image."
            )
        config = self.get_config(path)
        card_choice = next((choice for choice in (config.choices or []) if "card" in choice.lower()), None)
        if not card_choice:
            raise GPhotoError(
                f"{config.label or 'Capture target'} does not report a memory-card choice. Capture was blocked for safety."
            )
        if "card" not in config.current.lower():
            if config.readonly:
                raise GPhotoError(
                    "Capture target is not the memory card and is read-only in the current camera mode. "
                    "Change the physical mode or camera setting, then refresh."
                )
            config = self.set_config(path, card_choice)
        return config

    def capture(self, backup_to_pi: bool = False) -> dict[str, Any]:
        target = self.ensure_card_target()
        if backup_to_pi:
            filename = self.capture_dir / "CameraLink_%Y%m%d_%H%M%S_%n.%C"
            args = ["--capture-image-and-download", "--keep", "--filename", str(filename)]
        else:
            args = ["--capture-image"]
        result = self._run(args, timeout=max(self.timeout, 90))
        assert isinstance(result, CommandResult)
        saved = _extract_saved_files(result.stdout + "\n" + result.stderr)
        return {
            "backup_to_pi": backup_to_pi,
            "capture_target": target.current,
            "saved": saved,
            "message": (result.stdout or result.stderr).strip(),
        }

    # ---------- Camera-native video recording ----------

    def movie_start(self) -> None:
        self.verify_installed()
        self.list_config(force=True)
        path = self.resolve_path("movierecordtarget")
        if not path:
            raise GPhotoError("Movie recording is unavailable. Set the camera dial to Movie mode and try again.")
        movie = self.get_config(path)
        choices = {value.lower(): value for value in movie.choices or []}
        if movie.readonly or not {"card", "none"} <= choices.keys():
            raise GPhotoError("The camera does not expose writable Card/None movie recording controls in this mode.")
        if movie.current.lower() != "none":
            raise GPhotoError("Stop any existing movie recording on the camera first.")

        target = self.ensure_card_target()
        args = []
        viewfinder = self.resolve_path("viewfinder")
        if viewfinder:
            config = self.get_config(viewfinder)
            if not config.readonly:
                args.extend(["--set-config-value", f"{viewfinder}=1"])
        args.extend([
            "--set-config-value", f"{target.path}={target.current}",
            "--set-config-value", f"{path}={choices['card']}",
            "--wait-event=1799s",
            "--set-config-value", f"{path}={choices['none']}",
            "--wait-event=3s",
        ])
        self._movie_log.clear()
        ready = threading.Event()
        command = [self.executable, *args]
        if shutil.which("stdbuf"):
            command = ["stdbuf", "-oL", "-eL", *command]
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1, env=self._environment(), start_new_session=True)
        except OSError as exc:
            raise GPhotoError(f"Could not start movie recording: {exc}") from exc
        self._movie_process = process
        self._movie_path = path
        self._movie_stop_value = choices["none"]

        def read_output() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                self._movie_log.append(line.strip())
                if "waiting for" in line.lower() and "event" in line.lower():
                    ready.set()

        self._movie_reader = threading.Thread(target=read_output, daemon=True)
        self._movie_reader.start()
        deadline = time.monotonic() + 15
        while not ready.wait(0.2) and process.poll() is None and time.monotonic() < deadline:
            pass
        log = "\n".join(self._movie_log)
        if not ready.is_set() or process.poll() is not None or "*** Error" in log:
            try:
                self.movie_stop()
            except GPhotoError:
                pass
            raise GPhotoError(_friendly_error(log or "Camera did not confirm entry into the movie recording session."))

    def movie_running(self) -> bool:
        return self._movie_process is not None and self._movie_process.poll() is None

    def movie_stop(self) -> None:
        process = self._movie_process
        if process is None:
            return
        try:
            if process.poll() is None:
                process.send_signal(signal.SIGUSR2)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
            if self._movie_reader:
                self._movie_reader.join(timeout=1)
            if process.returncode != 0 or any("*** Error" in line for line in self._movie_log):
                if self._movie_path and self._movie_stop_value:
                    self._set_config_raw(self._movie_path, self._movie_stop_value, wait_event=True)
                raise GPhotoError("Movie session ended unexpectedly. Check the camera and its SD card.")
        finally:
            self._movie_process = None
            self._movie_reader = None
            self._movie_path = self._movie_stop_value = None

    # ---------- Persistent USB preview stream ----------

    def start_liveview_stream(
        self,
        on_frame: Callable[[bytes], None],
        on_error: Callable[[str], None],
    ) -> None:
        """Start one persistent gphoto2 preview process and emit JPEG frames.

        The old implementation launched --capture-preview for every frame. That repeatedly
        opened/closed a camera session, which looked like the LCD was flashing and could feel
        like repeated still captures. gphoto2's documented --capture-movie stream keeps one
        preview session open and does not save photos to the SD card.
        """
        if self._live_process and self._live_process.poll() is None:
            return
        self.verify_installed()
        self._live_stop.clear()
        self._live_stderr.clear()
        try:
            process = subprocess.Popen(
                [self.executable, "--capture-movie", "--stdout"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._environment(),
                start_new_session=True,
                bufsize=0,
            )
        except OSError as exc:
            raise GPhotoError(f"Could not start the Live View process: {exc}") from exc
        self._live_process = process

        def read_stderr() -> None:
            if not process.stderr:
                return
            while not self._live_stop.is_set():
                chunk = process.stderr.read(4096)
                if not chunk:
                    break
                self._live_stderr.append(chunk)
                if sum(len(item) for item in self._live_stderr) > 131072:
                    self._live_stderr = self._live_stderr[-8:]

        def read_frames() -> None:
            stderr_thread = threading.Thread(target=read_stderr, name="cameralink-liveview-stderr", daemon=True)
            stderr_thread.start()
            buffer = bytearray()
            try:
                if not process.stdout:
                    raise GPhotoError("Live View process did not provide a video stream.")
                while not self._live_stop.is_set():
                    chunk = process.stdout.read(65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while True:
                        start = buffer.find(b"\xff\xd8")
                        if start < 0:
                            if len(buffer) > 2_000_000:
                                del buffer[:-2]
                            break
                        end = buffer.find(b"\xff\xd9", start + 2)
                        if end < 0:
                            if start:
                                del buffer[:start]
                            if len(buffer) > 16_000_000:
                                del buffer[:-2]
                            break
                        frame = bytes(buffer[start : end + 2])
                        del buffer[: end + 2]
                        if len(frame) > 100:
                            on_frame(frame)
            except Exception as exc:  # Thread boundary: report instead of silently dying.
                if not self._live_stop.is_set():
                    on_error(str(exc))
            finally:
                stderr_thread.join(timeout=0.5)
                returncode = process.poll()
                if not self._live_stop.is_set() and returncode not in (None, 0):
                    detail = b"".join(self._live_stderr).decode("utf-8", errors="replace")
                    on_error(_friendly_error(detail or f"Live View exited with code {returncode}."))

        self._live_thread = threading.Thread(target=read_frames, name="cameralink-liveview", daemon=True)
        self._live_thread.start()

    def stop_liveview_stream(self) -> None:
        self._live_stop.set()
        process = self._live_process
        self._live_process = None
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGINT)
                process.wait(timeout=4)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    process.kill()
        thread = self._live_thread
        self._live_thread = None
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

    # ---------- Bulb / remote release ----------

    def bulb_capabilities(self) -> dict[str, Any]:
        paths = self.list_config()
        action_paths = [path for path in paths if "/actions/" in path]
        details: dict[str, Any] = {"supported": False, "methods": [], "action_paths": action_paths}
        for key in ("bulb", "eosremoterelease"):
            path = self.resolve_path(key)
            if not path:
                continue
            try:
                config = self.get_config(path)
                details["methods"].append(
                    {
                        "name": key,
                        "path": path,
                        "readonly": config.readonly,
                        "current": config.current,
                        "choices": config.choices or [],
                    }
                )
                if not config.readonly:
                    details["supported"] = True
            except GPhotoError as exc:
                details["methods"].append({"name": key, "path": path, "error": str(exc)})
        return details

    @staticmethod
    def _normalized_choice_map(config: ConfigValue) -> dict[str, str]:
        return {
            re.sub(r"[^a-z0-9]+", " ", choice.lower()).strip(): choice
            for choice in (config.choices or [])
        }

    @classmethod
    def _remote_release_pair(cls, config: ConfigValue, strategy: str = "auto") -> tuple[str, str, str]:
        """Choose a real button-down/button-up pair exposed by libgphoto2.

        The EOS 60D reports both ``Press Full``/``Release Full`` and
        ``Immediate``/``None``.  ``Immediate`` is a trigger-style action on some
        Canon generations, so it is not a reliable held Bulb press.  Prefer the
        literal full-button pair for the 60D, while retaining a selectable
        compatibility path for cameras/libgphoto2 builds that behave differently.
        """
        choices = cls._normalized_choice_map(config)
        press_full = choices.get("press full") or choices.get("full press")
        release_full = choices.get("release full") or choices.get("full release")
        immediate = choices.get("immediate")
        neutral = choices.get("off") or choices.get("none") or release_full

        if strategy not in {"auto", "press_full", "immediate"}:
            raise GPhotoError(f"Unknown Bulb compatibility method: {strategy}")

        if strategy in {"auto", "press_full"} and press_full and release_full:
            return "press-full", press_full, release_full
        if strategy in {"auto", "immediate"} and immediate and neutral:
            return "immediate", immediate, neutral

        available = ", ".join(config.choices or []) or "none"
        raise GPhotoError(
            f"The camera did not expose the requested Bulb press/release pair. Available actions: {available}."
        )

    def bulb_shutter_state(self) -> dict[str, Any]:
        """Return the physical/exposure state that matters for Bulb diagnostics."""
        state: dict[str, Any] = {}
        for name in ("autoexposuremode", "shutterspeed"):
            path = self.resolve_path(name)
            if not path:
                state[name] = None
                continue
            try:
                state[name] = self.get_config(path).to_dict()
            except GPhotoError as exc:
                state[name] = {"path": path, "error": str(exc)}
        return state

    def _prepare_bulb_shutter(self) -> dict[str, Any]:
        """Best-effort selection of Bulb while respecting the 60D's physical B dial."""
        before = self.bulb_shutter_state()
        shutter = before.get("shutterspeed")
        if isinstance(shutter, dict) and not shutter.get("error"):
            choices = shutter.get("choices") or []
            bulb_choice = next((choice for choice in choices if "bulb" in str(choice).lower()), None)
            current = str(shutter.get("current", ""))
            if bulb_choice and "bulb" not in current.lower() and not shutter.get("readonly"):
                try:
                    self.set_config(str(shutter["path"]), bulb_choice)
                except GPhotoError:
                    # The dedicated physical B position can make this read-only or
                    # reject a software change even though remote release still works.
                    pass
        return {"before": before, "after": self.bulb_shutter_state()}

    def _trim_bulb_logs(self) -> None:
        self._bulb_stdout = self._bulb_stdout[-120:]
        self._bulb_stderr = self._bulb_stderr[-120:]

    def _stop_bulb_process(self, *, force: bool = False) -> None:
        process = self._bulb_process
        self._bulb_process = None
        if not process:
            return
        if process.poll() is None:
            try:
                if force:
                    os.killpg(process.pid, signal.SIGINT)
                else:
                    process.terminate()
                process.wait(timeout=4)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                    process.wait(timeout=2)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    pass
        for thread in self._bulb_reader_threads:
            if thread is not threading.current_thread():
                thread.join(timeout=0.35)
        self._bulb_reader_threads.clear()

    def _best_effort_bulb_release(self, path: str, release: str) -> None:
        """Try to leave the camera in button-up state after a failed start."""
        try:
            self._set_config_raw(path, release, wait_event=True)
        except GPhotoError:
            # Preserve the original, more useful startup error. A later user
            # action can still run the dedicated Stop/Release recovery path.
            pass

    def _start_bulb_process(
        self,
        *,
        path: str,
        press: str,
        release: str,
        strategy: str,
        wait_seconds: float,
        shutter_state: dict[str, Any],
    ) -> dict[str, Any]:
        """Open the shutter and keep one gphoto2 process/session alive.

        gphoto2 processes command-line actions sequentially.  We press the
        shutter, enter ``--wait-event``, then place the release action after the
        wait in the *same* process.  On user release, CameraLink sends SIGUSR2;
        gphoto2 documents that SIGUSR2 safely ends wait-event mode, allowing the
        queued button-up action to run.  A finite wait is also an independent
        fail-safe if the web service timer ever stops.
        """
        self.verify_installed()
        self._stop_bulb_process(force=True)
        self._bulb_stdout.clear()
        self._bulb_stderr.clear()

        safe_wait = min(max(float(wait_seconds), 1.0), 86410.0)
        safe_wait_ms = max(1000, int(round(safe_wait * 1000)))
        command = [
            self.executable,
            "--set-config-value",
            f"{path}={press}",
            f"--wait-event={safe_wait_ms}ms",
            "--set-config-value",
            f"{path}={release}",
            "--wait-event=3s",
        ]
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=self._environment(),
                start_new_session=True,
            )
        except OSError as exc:
            raise GPhotoError(f"Could not start the Bulb camera process: {exc}") from exc
        self._bulb_process = process

        def reader(stream: Any, target: list[str]) -> None:
            if stream is None:
                return
            try:
                for line in iter(stream.readline, ""):
                    target.append(line.rstrip())
                    self._trim_bulb_logs()
            except (OSError, ValueError):
                return

        self._bulb_reader_threads = [
            threading.Thread(target=reader, args=(process.stdout, self._bulb_stdout), daemon=True, name="bulb-stdout"),
            threading.Thread(target=reader, args=(process.stderr, self._bulb_stderr), daemon=True, name="bulb-stderr"),
        ]
        for thread in self._bulb_reader_threads:
            thread.start()

        # Give the process a brief opportunity to reject the action while keeping
        # sub-second timed exposures reasonably accurate.  CameraService counts
        # exposure time from before this call, not after it returns.
        time.sleep(0.35)
        combined = "\n".join([*self._bulb_stdout, *self._bulb_stderr]).strip()
        if process.poll() is not None:
            returncode = process.returncode
            self._stop_bulb_process(force=True)
            self._best_effort_bulb_release(path, release)
            raise GPhotoError(
                _friendly_error(combined or f"Bulb process exited immediately with code {returncode}.")
            )
        lowered = combined.lower()
        failure_markers = (
            "*** error",
            "failed to set",
            "could not set",
            "property is read only",
            "not supported",
            "bad parameters",
            "choice ",
        )
        if any(marker in lowered for marker in failure_markers):
            self._stop_bulb_process(force=True)
            self._best_effort_bulb_release(path, release)
            raise GPhotoError(_friendly_error(combined))

        method = f"eosremoterelease-{strategy}"
        self._bulb_control = {
            "method": method,
            "path": path,
            "press": press,
            "release": release,
            "wait_seconds": safe_wait,
        }
        return {**self._bulb_control, "shutter_state": shutter_state}

    def bulb_start(self, strategy: str = "auto", wait_seconds: float = 1810) -> dict[str, Any]:
        shutter_state = self._prepare_bulb_shutter()
        remote_path = self.resolve_path("eosremoterelease")
        if not remote_path:
            raise GPhotoError(
                "This libgphoto2 build does not expose Canon EOS Remote Release for the connected camera."
            )
        config = self.get_config(remote_path)
        if config.readonly:
            raise GPhotoError(f"{config.label or remote_path} is read-only in the camera's current mode.")
        selected, press, release = self._remote_release_pair(config, strategy)
        return self._start_bulb_process(
            path=remote_path,
            press=press,
            release=release,
            strategy=selected,
            wait_seconds=wait_seconds,
            shutter_state=shutter_state,
        )

    def _standalone_bulb_release(self, control: dict[str, Any]) -> None:
        self._set_config_raw(str(control["path"]), str(control["release"]), wait_event=True)

    def bulb_stop(self) -> dict[str, Any]:
        control = self._bulb_control
        process = self._bulb_process
        if not control:
            # Best-effort recovery after a service restart: prefer Release Full,
            # then the neutral/None action if that is all the camera exposes.
            remote_path = self.resolve_path("eosremoterelease")
            if not remote_path:
                raise GPhotoError("No Canon remote-release action is available.")
            config = self.get_config(remote_path)
            selected, _, release = self._remote_release_pair(config, "auto")
            self._set_config_raw(remote_path, release, wait_event=True)
            return {"method": f"recovery-{selected}", "released": True}

        release_error: Exception | None = None
        try:
            if process and process.poll() is None:
                # gphoto2 >= 2.5.26 documents SIGUSR2 as a safe way to end
                # --wait-event mode. The process then executes the queued release.
                os.kill(process.pid, signal.SIGUSR2)
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired as exc:
                    release_error = exc
            elif process:
                release_error = GPhotoError("The Bulb process ended before CameraLink requested release.")
            else:
                release_error = GPhotoError("The Bulb process handle was lost.")

            for thread in self._bulb_reader_threads:
                if thread is not threading.current_thread():
                    thread.join(timeout=0.5)
            combined = "\n".join([*self._bulb_stdout, *self._bulb_stderr]).strip()
            if process and process.returncode not in (None, 0):
                release_error = GPhotoError(
                    _friendly_error(combined or f"Bulb process exited with code {process.returncode}.")
                )
            lowered = combined.lower()
            if any(marker in lowered for marker in ("*** error", "failed to set", "could not set")):
                release_error = GPhotoError(_friendly_error(combined))
        except (ProcessLookupError, OSError) as exc:
            release_error = exc
        finally:
            if process and process.poll() is None:
                self._stop_bulb_process(force=True)
            else:
                self._bulb_process = None
                self._bulb_reader_threads.clear()
            self._bulb_control = None

        if release_error:
            try:
                self._standalone_bulb_release(control)
            except GPhotoError as fallback_exc:
                raise GPhotoError(
                    f"Bulb release was uncertain ({release_error}); the fallback release also failed: {fallback_exc}. "
                    "Turn the camera off now to guarantee the shutter closes."
                ) from fallback_exc
        return {
            "method": control.get("method"),
            "released": True,
            "log_tail": [*self._bulb_stdout[-12:], *self._bulb_stderr[-12:]],
        }

    def autofocus(self) -> None:
        path = self.resolve_path("autofocusdrive")
        if not path:
            raise GPhotoError("Autofocus drive is not exposed by this camera in its current mode.")
        self.set_config(path, 1)

    def manual_focus(self, direction: str, step: str) -> ConfigValue:
        path = self.resolve_path("manualfocusdrive")
        if not path:
            raise GPhotoError("Manual focus drive is not exposed. Turn on Live View and check that the lens supports electronic focus.")
        config = self.get_config(path)
        if not config.choices:
            raise GPhotoError("Manual focus drive did not report selectable near/far steps.")
        strength = {"small": "1", "medium": "2", "large": "3"}[step]
        wanted = direction.lower()
        candidates = [choice for choice in config.choices if wanted in choice.lower()]
        choice = next((item for item in candidates if strength in item), None)
        if not choice and candidates:
            choice = candidates[min({"small": 0, "medium": 1, "large": 2}[step], len(candidates) - 1)]
        if not choice:
            raise GPhotoError(f"No {direction} manual-focus choice was reported by the camera.")
        return self.set_config(path, choice)


class FakeGPhoto2(GPhoto2):
    """In-memory camera used for tests and UI development."""

    @staticmethod
    def _make_jpeg() -> bytes:
        """Create a small, standards-compliant JPEG for preview/composite tests."""
        buffer = io.BytesIO()
        Image.new("RGB", (96, 64), (56, 82, 110)).save(buffer, format="JPEG", quality=90)
        return buffer.getvalue()

    def __init__(self, capture_dir: Path | None = None):
        super().__init__("fake-gphoto2", timeout=1, capture_dir=capture_dir)
        self.controls: dict[str, ConfigValue] = {
            "/main/imgsettings/iso": ConfigValue("/main/imgsettings/iso", "ISO Speed", False, "RADIO", "100", ["Auto", "100", "200", "400", "640", "800", "1600", "3200", "6400"]),
            "/main/capturesettings/shutterspeed": ConfigValue("/main/capturesettings/shutterspeed", "Shutter Speed", False, "RADIO", "1/125", ["bulb", "30", "20", "10", "5", "2", "1", "1/30", "1/60", "1/100", "1/125", "1/200", "1/1000"]),
            "/main/capturesettings/aperture": ConfigValue("/main/capturesettings/aperture", "Aperture", False, "RADIO", "5.6", ["2.8", "4", "5.6", "8", "11", "16"]),
            "/main/imgsettings/whitebalance": ConfigValue("/main/imgsettings/whitebalance", "White Balance", False, "RADIO", "Auto", ["Auto", "Daylight", "Cloudy", "Tungsten", "Fluorescent"]),
            "/main/imgsettings/imageformat": ConfigValue("/main/imgsettings/imageformat", "Image Format", False, "RADIO", "RAW + Large Fine JPEG", ["Large Fine JPEG", "RAW", "RAW + Large Fine JPEG"]),
            "/main/settings/capturetarget": ConfigValue("/main/settings/capturetarget", "Capture Target", False, "RADIO", "Memory card", ["Internal RAM", "Memory card"]),
            "/main/capturesettings/focusmode": ConfigValue("/main/capturesettings/focusmode", "Focus Mode", False, "RADIO", "One Shot", ["One Shot", "AI Focus", "AI Servo"]),
            "/main/capturesettings/drivemode": ConfigValue("/main/capturesettings/drivemode", "Drive Mode", False, "RADIO", "Single", ["Single", "Continuous", "Timer 2 sec"]),
            "/main/capturesettings/exposurecompensation": ConfigValue("/main/capturesettings/exposurecompensation", "Exposure Compensation", False, "RADIO", "0", ["-2", "-1", "-0.3", "0", "+0.3", "+1", "+2"]),
            "/main/imgsettings/picturestyle": ConfigValue("/main/imgsettings/picturestyle", "Picture Style", False, "RADIO", "Standard", ["Standard", "Portrait", "Landscape", "Neutral", "Monochrome"]),
            "/main/capturesettings/meteringmode": ConfigValue("/main/capturesettings/meteringmode", "Metering Mode", False, "RADIO", "Evaluative", ["Evaluative", "Partial", "Spot", "Center-weighted"]),
            "/main/status/batterylevel": ConfigValue("/main/status/batterylevel", "Battery", True, "TEXT", "86%", None),
            "/main/actions/bulb": ConfigValue("/main/actions/bulb", "Bulb", False, "TOGGLE", "0", None),
            "/main/actions/eosremoterelease": ConfigValue("/main/actions/eosremoterelease", "EOS Remote Release", False, "RADIO", "None", ["None", "Immediate", "Press Half", "Press Full", "Release Half", "Release Full"]),
            "/main/actions/autofocusdrive": ConfigValue("/main/actions/autofocusdrive", "Autofocus", False, "TOGGLE", "0", None),
            "/main/actions/manualfocusdrive": ConfigValue("/main/actions/manualfocusdrive", "Manual Focus", False, "RADIO", "None", ["Near 1", "Near 2", "Near 3", "Far 1", "Far 2", "Far 3"]),
        }
        self.bulb_open = False
        self._fake_movie = False
        self._fake_live_thread: threading.Thread | None = None

    def verify_installed(self) -> None:
        return

    def version(self) -> str:
        return "gphoto2 fake-camera mode"

    def auto_detect(self) -> list[dict[str, str]]:
        return [{"model": "Canon EOS 60D (simulated)", "port": "usb:FAKE"}]

    def summary(self) -> str:
        return "Model: Canon EOS 60D (simulated)\nMode: Manual\nSerial Number: hidden"

    def storage_info(self) -> str:
        return "Memory card: 28.4 GB free (simulated)"

    def list_config(self, *, force: bool = False) -> list[str]:
        return list(self.controls)

    def get_config(self, path: str) -> ConfigValue:
        if not path.startswith("/"):
            path = self.resolve_path(path) or ""
        if path not in self.controls:
            raise GPhotoError(f"No simulated config at {path!r}.")
        item = self.controls[path]
        return ConfigValue(**item.to_dict())

    def _set_config_raw(self, path: str, value: str | int | float | bool, *, wait_event: bool = False) -> None:
        item = self.get_config(path)
        matched = _match_choice(item, value)
        self.controls[path].current = str(matched)
        if path.endswith("/bulb"):
            self.bulb_open = str(matched).lower() in {"1", "true", "on"}
        if path.endswith("/eosremoterelease"):
            self.bulb_open = "press full" in str(matched).lower()

    def set_config(self, path: str, value: str | int | float | bool) -> ConfigValue:
        if not path.startswith("/"):
            path = self.resolve_path(path) or ""
        item = self.get_config(path)
        if item.readonly:
            raise GPhotoError(f"{item.label} is read-only.")
        self._set_config_raw(path, value)
        return self.get_config(path)

    def capture(self, backup_to_pi: bool = False) -> dict[str, Any]:
        target = self.ensure_card_target()
        saved: list[str] = []
        if backup_to_pi:
            path = self.capture_dir / f"CameraLink_{time.time_ns()}.jpg"
            path.write_bytes(self._make_jpeg())
            saved.append(str(path))
        return {
            "backup_to_pi": backup_to_pi,
            "capture_target": target.current,
            "saved": saved,
            "message": "Simulated capture complete; original kept on card.",
        }

    def bulb_start(self, strategy: str = "auto", wait_seconds: float = 1810) -> dict[str, Any]:
        self.bulb_open = True
        self._bulb_control = {
            "method": f"fake-{strategy}",
            "path": "/main/actions/eosremoterelease",
            "press": "Press Full",
            "release": "Release Full",
            "wait_seconds": wait_seconds,
        }
        return dict(self._bulb_control)

    def bulb_stop(self) -> dict[str, Any]:
        method = (self._bulb_control or {}).get("method", "fake-recovery")
        self.bulb_open = False
        self._bulb_control = None
        return {"method": method, "released": True}

    def movie_start(self) -> None:
        self._fake_movie = True

    def movie_running(self) -> bool:
        return self._fake_movie

    def movie_stop(self) -> None:
        self._fake_movie = False

    def start_liveview_stream(self, on_frame: Callable[[bytes], None], on_error: Callable[[str], None]) -> None:
        if self._fake_live_thread and self._fake_live_thread.is_alive():
            return
        self._live_stop.clear()

        def loop() -> None:
            while not self._live_stop.wait(0.1):
                on_frame(self._make_jpeg())

        self._fake_live_thread = threading.Thread(target=loop, daemon=True)
        self._fake_live_thread.start()

    def stop_liveview_stream(self) -> None:
        self._live_stop.set()
        if self._fake_live_thread:
            self._fake_live_thread.join(timeout=1)
        self._fake_live_thread = None


def _match_choice(config: ConfigValue, value: str | int | float | bool) -> str:
    raw = str(value)
    if config.choices:
        canonical = _canonical_choice(raw)
        exact = next((choice for choice in config.choices if _canonical_choice(choice) == canonical), None)
        if exact is not None:
            return exact
        raise GPhotoError(
            f"{raw!r} is not available for {config.label or config.path}. Supported values: {', '.join(config.choices)}"
        )
    if config.type == "TOGGLE":
        return "1" if raw.lower() in {"1", "true", "on", "yes"} else "0"
    return raw


def _canonical_choice(value: str) -> str:
    """Normalize harmless formatting differences without fuzzy/substring guessing."""
    text = value.strip().lower()
    text = re.sub(r"^f\s*/\s*", "", text)
    text = re.sub(r"\s*(seconds?|secs?|s|\")$", "", text)
    compact = re.sub(r"\s+", "", text)
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", compact):
        number = float(compact)
        return f"num:{number:g}"
    if re.fullmatch(r"\d+\s*/\s*\d+", text):
        numerator, denominator = re.split(r"\s*/\s*", text)
        return f"frac:{int(numerator)}/{int(denominator)}"
    return "text:" + re.sub(r"[^a-z0-9.+/-]", "", text)


def _friendly_error(detail: str) -> str:
    clean = " ".join(detail.split())
    lowered = clean.lower()
    if "could not claim the usb device" in lowered or "resource busy" in lowered:
        return (
            "The camera USB connection is busy. Stop any other gphoto2/Canon app; on Raspberry Pi Desktop, "
            "run: pkill -f 'gvfs.*gphoto'"
        )
    if "no camera found" in lowered:
        return "No camera was found. Check power, the Mini-USB data cable, and the camera's USB connection."
    if "not supported" in lowered:
        return f"The camera rejected that operation in its current physical mode. Details: {clean}"
    if "ptp device busy" in lowered or "0x2019" in lowered:
        return "The Canon reports PTP Device Busy. Stop Live View, wait for the red SD-write light to turn off, then retry."
    return clean or "gphoto2 returned an unknown camera error."


def _extract_saved_files(text: str) -> list[str]:
    results: list[str] = []
    for line in text.splitlines():
        match = re.search(r"Saving file as\s+(.+)$", line.strip(), re.IGNORECASE)
        if match:
            results.append(match.group(1).strip())
    return results
