from pathlib import Path


def test_mobile_layout_keeps_scrolling_enabled():
    css = (Path(__file__).resolve().parents[1] / "app/static/styles.css").read_text()
    assert "overflow: hidden" not in css.split("body", 1)[1].split("}", 1)[0]
    html = (Path(__file__).resolve().parents[1] / "app/static/index.html").read_text()
    assert "viewport-fit=cover" in html
    assert "bottom-nav" in html


def test_ui_has_visible_action_feedback_ai_and_double_exposure():
    root = Path(__file__).resolve().parents[1]
    html = (root / "app/static/index.html").read_text()
    js = (root / "app/static/app.js").read_text()
    css = (root / "app/static/styles.css").read_text()
    assert 'id="action-banner"' in html
    assert 'id="ai-apply"' in html
    assert 'id="double-first"' in html
    assert 'id="double-preview-shell"' in html
    assert 'id="bulb-strategy"' in html
    assert "buildAIPromptFromState" in js
    assert "legacyCopyText" in js
    assert "/api/double-exposure/overlay" in js
    assert "state.activeActions" in js
    assert ".button.is-working" in css
    assert ".preset-card.applied" in css
    assert ".double-preview-frame" in css


def test_ui_has_camera_recovery_and_poweroff_controls():
    root = Path(__file__).resolve().parents[1]
    html = (root / "app/static/index.html").read_text()
    js = (root / "app/static/app.js").read_text()
    assert 'id="recover-camera"' in html
    assert 'id="poweroff-pi"' in html
    assert '/api/system/recover-camera' in js
    assert '/api/system/poweroff' in js
