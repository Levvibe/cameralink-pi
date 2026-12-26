from pathlib import Path

from app.gphoto import ConfigValue, GPhotoError, _match_choice, parse_get_config


def test_parse_radio_config():
    text = """Label: ISO Speed
Readonly: 0
Type: RADIO
Current: 100
Choice: 0 Auto
Choice: 1 100
Choice: 2 200
END
"""
    config = parse_get_config("/main/imgsettings/iso", text)
    assert config.label == "ISO Speed"
    assert config.readonly is False
    assert config.current == "100"
    assert config.choices == ["Auto", "100", "200"]


def test_choice_matching_is_case_and_format_tolerant():
    config = ConfigValue("/x", "Aperture", False, "RADIO", "5.6", ["f/2.8", "f/4.0", "f/5.6"])
    assert _match_choice(config, "4") == "f/4.0"


def test_choice_matching_rejects_unsupported_values():
    config = ConfigValue("/x", "ISO", False, "RADIO", "100", ["100", "200"])
    try:
        _match_choice(config, "640")
    except GPhotoError as exc:
        assert "Supported values" in str(exc)
    else:
        raise AssertionError("Unsupported camera values must not be guessed.")


def test_source_contains_no_camera_delete_commands():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "app/gphoto.py").read_text()
    forbidden = ["--delete-file", "--delete-all-files", "--no-keep"]
    assert not any(command in source for command in forbidden)


def test_choice_matching_never_fuzzily_maps_iso_640_to_6400():
    config = ConfigValue("/x", "ISO", False, "RADIO", "100", ["100", "6400"])
    try:
        _match_choice(config, "640")
    except GPhotoError:
        pass
    else:
        raise AssertionError("Unsupported ISO must be rejected, not fuzzily matched.")



def test_remote_release_auto_prefers_literal_full_press_pair():
    from app.gphoto import GPhoto2

    config = ConfigValue(
        "/main/actions/eosremoterelease",
        "EOS Remote Release",
        False,
        "RADIO",
        "None",
        ["None", "Press Half", "Press Full", "Release Half", "Release Full", "Immediate"],
    )
    method, press, release = GPhoto2._remote_release_pair(config, "auto")
    assert method == "press-full"
    assert press == "Press Full"
    assert release == "Release Full"


def test_remote_release_immediate_compatibility_is_explicit():
    from app.gphoto import GPhoto2

    config = ConfigValue(
        "/main/actions/eosremoterelease",
        "EOS Remote Release",
        False,
        "RADIO",
        "None",
        ["None", "Press Full", "Immediate", "Release Full"],
    )
    method, press, release = GPhoto2._remote_release_pair(config, "immediate")
    assert method == "immediate"
    assert press == "Immediate"
    assert release == "None"


def test_bulb_process_queues_release_after_wait_in_same_process():
    source = (Path(__file__).resolve().parents[1] / "app/gphoto.py").read_text()
    assert 'f"{path}={press}"' in source
    assert 'f"--wait-event={safe_wait_ms}ms"' in source
    assert 'f"{path}={release}"' in source
    assert "signal.SIGUSR2" in source
