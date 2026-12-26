from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_settings(tmp_path: Path, pin: str = "") -> Settings:
    return Settings(
        project_root=Path(__file__).resolve().parents[1],
        data_dir=tmp_path / "data",
        capture_dir=tmp_path / "captures",
        pin=pin,
        gphoto2_path="gphoto2",
        command_timeout=2,
        bulb_max_seconds=3,
        liveview_interval=.1,
        fake_camera=True,
    )


def test_unwrapped_movie_warnings(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as client:
        raw = '{ “mode_dial”: “Movie”, “settings”: { “iso”: “800” }, “warnings”: "Manual, please.", "Try 1/60." }'
        result = client.post("/api/ai/apply", json={"response": raw}).json()
        assert result["applied"]["iso"]["current"] == "800"
        assert result["recommendation"]["warnings"] == ["Manual, please.", "Try 1/60."]


def test_camera_controls_capture_and_presets(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        status = client.get("/api/status").json()
        assert status["camera"]["connected"] is True

        controls = client.get("/api/controls").json()
        assert controls["iso"]["current"] == "100"
        changed = client.post("/api/controls/iso", json={"value": "640"})
        assert changed.status_code == 200
        assert changed.json()["current"] == "640"

        capture = client.post("/api/capture", json={"backup_to_pi": True})
        assert capture.status_code == 200
        assert client.get("/api/captures").json()["captures"]

        presets = client.get("/api/presets").json()["presets"]
        assert any(item["id"] == "builtin-stars" for item in presets)
        applied = client.post("/api/presets/apply", json={"preset_id": "builtin-stars"})
        assert applied.status_code == 200
        assert applied.json()["applied"]["iso"]["current"] == "640"


def test_bulb_and_liveview(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        assert client.post("/api/liveview/start").status_code == 200
        import time
        time.sleep(.2)
        assert client.get("/api/liveview/frame").status_code == 200
        assert client.post("/api/liveview/stop").status_code == 200

        started = client.post("/api/bulb/timed", json={"seconds": .5})
        assert started.status_code == 200
        assert started.json()["active"] is True
        time.sleep(.7)
        assert client.get("/api/bulb/status").json()["active"] is False


def test_intervalometer_completes_and_keeps_backups(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        started = client.post(
            "/api/intervalometer/start",
            json={"interval_seconds": 1, "shots": 2, "start_delay_seconds": 0, "backup_to_pi": True},
        )
        assert started.status_code == 200
        import time
        time.sleep(1.25)
        status = client.get("/api/intervalometer/status").json()
        assert status["active"] is False
        assert status["completed_shots"] == 2
        assert len(client.get("/api/captures").json()["captures"]) >= 1


def test_movie_recording_owns_usb_session(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        assert client.post("/api/liveview/start").status_code == 200
        started = client.post("/api/movie/start")
        assert started.status_code == 200
        assert started.json()["active"] is True
        assert client.get("/api/status").json()["liveview"]["active"] is False
        assert client.post("/api/movie/start").json()["active"] is True
        assert client.post("/api/capture", json={"backup_to_pi": False}).status_code == 409
        assert client.post("/api/controls/iso", json={"value": "200"}).status_code == 409
        assert client.post("/api/liveview/start").status_code == 409
        assert client.post("/api/movie/stop").json()["active"] is False
        assert client.post("/api/movie/stop").json()["active"] is False
        assert client.post("/api/capture", json={"backup_to_pi": False}).status_code == 200
        assert client.post("/api/movie/start").status_code == 200
        assert client.post("/api/release-camera").status_code == 200
        assert client.get("/api/movie/status").json()["active"] is False


def test_pin_protection(tmp_path: Path):
    app = create_app(make_settings(tmp_path, pin="2468"))
    with TestClient(app) as client:
        assert client.get("/api/status").status_code == 401
        assert client.post("/api/auth/unlock", json={"pin": "0000"}).status_code == 401
        assert client.post("/api/auth/unlock", json={"pin": "2468"}).status_code == 200
        assert client.get("/api/status", headers={"X-CameraLink-PIN": "2468"}).status_code == 200


def test_advanced_config_blocks_bulb_action_bypass(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        response = client.post("/api/config", json={"path": "/main/actions/bulb", "value": 1})
        assert response.status_code == 409
        assert "dedicated" in response.json()["detail"]


def test_external_ai_bridge_validates_and_applies_supported_values(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        prompt = client.get("/api/ai/prompt")
        assert prompt.status_code == 200
        assert "SUPPORTED WRITABLE VALUES" in prompt.json()["prompt"]

        response = client.post(
            "/api/ai/apply",
            json={
                "response": '{"mode_dial":"M","settings":{"iso":"200","aperture":"8"},"reasoning_summary":"Protect highlights.","warnings":["Use a tripod."]}'
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["applied"]["iso"]["current"] == "200"
        assert payload["applied"]["aperture"]["current"] == "8"


def test_external_ai_bridge_rejects_non_json(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        response = client.post("/api/ai/apply", json={"response": "do something cool"})
        assert response.status_code == 409
        assert "Could not read" in response.json()["detail"]


def test_double_exposure_keeps_sources_and_creates_composite(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        first = client.post("/api/double-exposure/first")
        assert first.status_code == 200
        assert first.json()["active"] is True
        assert first.json()["overlay"].startswith(".CameraLink_DoubleOverlay_")
        overlay = client.get("/api/double-exposure/overlay")
        assert overlay.status_code == 200
        assert overlay.headers["content-type"].startswith("image/jpeg")
        second = client.post("/api/double-exposure/complete", json={"mode": "screen"})
        assert second.status_code == 200
        payload = second.json()
        assert payload["active"] is False
        assert payload["composite"].startswith("DoubleExposure_")
        captures = client.get("/api/captures").json()["captures"]
        names = {item["name"] for item in captures}
        assert payload["first"] in names
        assert payload["second"] in names
        assert payload["composite"] in names


def test_bulb_accepts_explicit_press_full_strategy(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        started = client.post("/api/bulb/start", json={"safety_seconds": 2, "strategy": "press_full"})
        assert started.status_code == 200
        assert started.json()["active"] is True
        assert "press" in started.json()["method"]
        stopped = client.post("/api/bulb/stop")
        assert stopped.status_code == 200
        assert stopped.json()["active"] is False


def test_external_ai_accepts_smart_quotes_and_single_item_array(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        smart = '[{“mode_dial”:“M”,“settings”:{“iso”:“400”,“aperture”:“8”},“reasoning_summary”:“Indoor scene.”,“warnings”:[]}]'
        response = client.post("/api/ai/apply", json={"response": smart})
        assert response.status_code == 200
        assert response.json()["applied"]["iso"]["current"] == "400"


def test_external_ai_accepts_python_style_dict(tmp_path: Path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        response = client.post(
            "/api/ai/apply",
            json={"response": "{'mode_dial':'M','settings':{'iso':'200'},'reasoning_summary':'ok','warnings':[]}"},
        )
        assert response.status_code == 200
        assert response.json()["applied"]["iso"]["current"] == "200"
