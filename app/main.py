from __future__ import annotations

import asyncio
import hmac
import logging
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .gphoto import FakeGPhoto2, GPhoto2, GPhotoError
from .models import (
    AdvancedSetRequest,
    AIApplyRequest,
    ApplyPresetRequest,
    BulbStartRequest,
    CaptureRequest,
    DoubleExposureCompleteRequest,
    IntervalometerRequest,
    ManualFocusRequest,
    PinRequest,
    PresetPayload,
    SetControlRequest,
    TimedBulbRequest,
)
from .presets import PresetStore
from .service import CameraService

logger = logging.getLogger("cameralink")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    try:
        from .native import NativeCamera
    except ImportError:
        NativeCamera = GPhoto2
    camera = FakeGPhoto2(settings.capture_dir) if settings.fake_camera else NativeCamera(
        settings.gphoto2_path,
        settings.command_timeout,
        settings.capture_dir,
    )
    service = CameraService(camera, settings)
    presets = PresetStore(settings.data_dir / "presets.json")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await service.shutdown()

    app = FastAPI(title="CameraLink Pi", version="1.7.4", lifespan=lifespan)
    app.state.settings = settings
    app.state.camera_service = service
    app.state.presets = presets

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        response = await call_next(request)
        # Avoid iOS Safari showing an old UI after a field update.
        if request.url.path == "/" or request.url.path.startswith("/static/") or request.url.path in {"/sw.js", "/manifest.webmanifest"}:
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.middleware("http")
    async def pin_guard(request: Request, call_next):
        if not request.url.path.startswith("/api/") or request.url.path in {"/api/auth/status", "/api/auth/unlock"}:
            return await call_next(request)
        if not settings.pin:
            return await call_next(request)
        supplied = request.headers.get("X-CameraLink-PIN", "")
        if not hmac.compare_digest(supplied, settings.pin):
            return JSONResponse(status_code=401, content={"detail": "CameraLink PIN required."})
        return await call_next(request)

    @app.exception_handler(GPhotoError)
    async def camera_error_handler(request: Request, exc: GPhotoError):
        logger.warning("Camera operation rejected on %s: %s", request.url.path, exc)
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.get("/api/auth/status")
    async def auth_status():
        return {"required": bool(settings.pin)}

    @app.post("/api/auth/unlock")
    async def auth_unlock(payload: PinRequest):
        if settings.pin and not hmac.compare_digest(payload.pin, settings.pin):
            raise HTTPException(status_code=401, detail="Incorrect CameraLink PIN.")
        return {"ok": True}

    @app.get("/api/status")
    async def status():
        return {
            "camera": await service.camera_info(),
            "bulb": service.bulb_status(),
            "movie": service.movie_status(),
            "awake": service.awake_status(),
            "liveview": {
                "active": service.liveview_active,
                "updated_at": service.liveview_updated_at,
                "error": service.liveview_error,
            },
            "intervalometer": service.interval_status(),
            "double_exposure": service.double_exposure_status(),
            "fake_camera": settings.fake_camera,
            "version": app.version,
        }

    @app.get("/api/diagnostics")
    async def diagnostics():
        return await service.diagnostics()

    @app.get("/api/controls")
    async def controls(force: bool = False):
        return await service.essential_controls(force=force)

    @app.post("/api/controls/{name}")
    async def set_control(name: str, payload: SetControlRequest):
        return await service.set_named_control(name, payload.value)

    @app.get("/api/config/paths")
    async def config_paths():
        return {"paths": await service.config_paths()}

    @app.get("/api/config")
    async def get_config(path: str):
        return await service.get_config(path)

    @app.post("/api/config")
    async def set_config(payload: AdvancedSetRequest):
        return await service.set_config(payload.path, payload.value)

    @app.post("/api/capture")
    async def capture(payload: CaptureRequest):
        return await service.capture(payload.backup_to_pi)

    @app.post("/api/autofocus")
    async def autofocus():
        await service.autofocus()
        return {"ok": True}

    @app.post("/api/manual-focus")
    async def manual_focus(payload: ManualFocusRequest):
        return await service.manual_focus(payload.direction, payload.step)

    @app.post("/api/liveview/start")
    async def liveview_start():
        await service.start_liveview()
        return {"active": True}

    @app.post("/api/liveview/stop")
    async def liveview_stop():
        await service.stop_liveview()
        return {"active": False}

    @app.post("/api/ai/frame")
    async def ai_frame():
        if not getattr(camera, "native", False) or service.bulb_active or service.interval_state["active"]:
            raise GPhotoError("A video reference is unavailable right now.")
        frame = service.liveview_frame if service.liveview_active else None
        if not frame:
            frame = await service._call(camera.reference_frame, during_movie=True)
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/liveview/frame")
    async def liveview_frame():
        if not service.liveview_frame:
            raise HTTPException(status_code=503, detail=service.liveview_error or "Live View frame is not ready yet.")
        return Response(
            service.liveview_frame,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.post("/api/awake")
    async def set_awake(minutes: int = Body(embed=True, ge=0, le=720)):
        return await service.set_awake(minutes)

    @app.post("/api/movie/start")
    async def movie_start():
        return await service.start_movie()

    @app.post("/api/movie/stop")
    async def movie_stop():
        return await service.stop_movie()

    @app.get("/api/movie/status")
    async def movie_status():
        return service.movie_status()

    @app.get("/api/bulb/capabilities")
    async def bulb_capabilities():
        return await service.bulb_capabilities()

    @app.post("/api/bulb/start")
    async def bulb_start(payload: BulbStartRequest):
        return await service.start_bulb(safety_seconds=payload.safety_seconds, strategy=payload.strategy)

    @app.post("/api/bulb/timed")
    async def bulb_timed(payload: TimedBulbRequest):
        return await service.start_bulb(seconds=payload.seconds, strategy=payload.strategy)

    @app.post("/api/bulb/stop")
    async def bulb_stop():
        return await service.stop_bulb()

    @app.get("/api/bulb/status")
    async def bulb_status():
        return service.bulb_status()

    @app.post("/api/intervalometer/start")
    async def interval_start(payload: IntervalometerRequest):
        return await service.start_intervalometer(
            payload.interval_seconds,
            payload.shots,
            payload.start_delay_seconds,
            payload.backup_to_pi,
        )

    @app.post("/api/intervalometer/stop")
    async def interval_stop():
        return await service.stop_intervalometer()

    @app.get("/api/intervalometer/status")
    async def interval_status():
        return service.interval_status()

    @app.post("/api/double-exposure/first")
    async def double_exposure_first():
        return await service.double_exposure_first()

    @app.post("/api/double-exposure/complete")
    async def double_exposure_complete(payload: DoubleExposureCompleteRequest):
        return await service.double_exposure_complete(payload.mode)

    @app.get("/api/double-exposure/overlay")
    async def double_exposure_overlay():
        name = service.double_exposure_status().get("overlay")
        if not name:
            raise HTTPException(status_code=404, detail="No double-exposure overlay is active.")
        try:
            path = service.local_capture_path(str(name))
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="The alignment overlay is no longer available.")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store, max-age=0"})

    @app.post("/api/double-exposure/cancel")
    async def double_exposure_cancel():
        return await service.double_exposure_cancel()

    @app.get("/api/double-exposure/status")
    async def double_exposure_status():
        return service.double_exposure_status()

    @app.get("/api/ai/prompt")
    async def ai_prompt():
        return await service.external_ai_prompt()

    @app.post("/api/ai/apply")
    async def ai_apply(payload: AIApplyRequest):
        return await service.apply_external_ai_response(payload.response)

    @app.get("/api/presets")
    async def list_presets():
        return {"presets": presets.list_all()}

    @app.post("/api/presets")
    async def create_preset(payload: PresetPayload):
        return presets.create(payload.model_dump())

    @app.delete("/api/presets/{preset_id}")
    async def delete_preset(preset_id: str):
        if not presets.delete(preset_id):
            raise HTTPException(status_code=404, detail="Custom preset not found or built-in preset cannot be deleted.")
        return {"deleted": True}

    @app.post("/api/presets/apply")
    async def apply_preset(payload: ApplyPresetRequest):
        preset = presets.get(payload.preset_id)
        if not preset:
            raise HTTPException(status_code=404, detail="Preset not found.")
        result = await service.apply_values(preset.get("values", {}))
        return {"preset": preset, **result}

    @app.get("/api/captures")
    async def list_captures():
        return {"captures": service.list_local_captures()}

    @app.get("/api/captures/{name}")
    async def get_capture(name: str):
        try:
            path = service.local_capture_path(name)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Local capture not found.")
        return FileResponse(path, filename=path.name)

    @app.post("/api/release-camera")
    async def release_camera():
        await service.release_camera()
        return {"released": True}

    @app.post("/api/system/recover-camera")
    async def recover_camera():
        """Release in-app jobs and terminate stale desktop/gphoto camera holders."""
        await service.release_camera()
        commands = [
            ["pkill", "-f", "gvfs.*gphoto"],
            ["pkill", "-x", "gphoto2"],
        ]
        results: list[dict[str, Any]] = []
        for command in commands:
            completed = await asyncio.to_thread(
                subprocess.run, command, capture_output=True, text=True, timeout=8, check=False
            )
            results.append({
                "command": " ".join(command),
                "returncode": completed.returncode,
                "message": completed.stderr.strip() or completed.stdout.strip(),
            })
        # Give the kernel/libusb a moment to release the interface before the UI refreshes.
        await asyncio.sleep(1.0)
        return {"recovered": True, "results": results}

    @app.post("/api/system/poweroff")
    async def poweroff_pi():
        """Schedule a clean OS shutdown after the HTTP response reaches the phone."""
        if not settings.pin or not Path("/usr/local/sbin/cameralink-poweroff").is_file():
            raise HTTPException(status_code=403, detail="Browser shutdown requires a configured PIN and the optional poweroff helper.")
        await service.release_camera()

        async def delayed_poweroff() -> None:
            await asyncio.sleep(1.5)
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ["sudo", "-n", "/usr/local/sbin/cameralink-poweroff"],
                    capture_output=True, text=True, timeout=10, check=True,
                )
            except Exception:
                logger.exception("CameraLink could not invoke the privileged poweroff helper")

        asyncio.create_task(delayed_poweroff())
        return {"powering_off": True, "message": "The Pi is shutting down. Wait 30 seconds before removing power."}

    static_dir = settings.project_root / "app" / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/")
    async def index():
        return FileResponse(static_dir / "index.html")

    @app.get("/manifest.webmanifest")
    async def manifest():
        return FileResponse(static_dir / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(static_dir / "sw.js", media_type="application/javascript")

    return app


app = create_app()
