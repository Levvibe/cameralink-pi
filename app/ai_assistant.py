from __future__ import annotations

import ast
import json
import re
from typing import Any

from .gphoto import GPhotoError

ALLOWED_TOP_LEVEL = {"mode_dial", "settings", "reasoning_summary", "warnings"}


def build_external_ai_prompt(controls: dict[str, Any]) -> str:
    supported: dict[str, Any] = {}
    current: dict[str, Any] = {}
    for name, config in controls.items():
        if not config:
            continue
        value = config.get("current")
        if value not in (None, ""):
            current[name] = value
        if not config.get("readonly"):
            choices = config.get("choices")
            supported[name] = choices if choices else {
                "type": config.get("type", "TEXT"),
                "bottom": config.get("bottom"),
                "top": config.get("top"),
                "step": config.get("step"),
            }

    if not current or not supported:
        raise GPhotoError("CameraLink could not build an AI prompt because live camera settings are unavailable.")

    example_settings = {
        name: current[name]
        for name in ("iso", "aperture", "shutterspeed", "whitebalance")
        if name in supported and name in current
    }
    if not example_settings:
        first = next((name for name in supported if name in current), None)
        if first:
            example_settings[first] = current[first]

    schema = {
        "mode_dial": "M",
        "settings": example_settings,
        "reasoning_summary": "One short sentence explaining the exposure choices.",
        "warnings": ["Optional practical warning, such as use a tripod."],
    }
    return (
        "You are choosing camera settings for a Canon EOS 60D connected to CameraLink. Analyze the attached photo "
        "or scene description and recommend settings that improve the next shot. Use ONLY the exact supported values "
        "listed below. Do not invent values, do not include markdown, and output one valid JSON object only. The "
        "physical mode dial cannot be changed by software, so recommend it in mode_dial. Prefer conservative exposure "
        "that protects highlights. The settings object MUST be non-empty and should include iso, aperture, shutterspeed, "
        "and whitebalance whenever those keys are writable. If the image is completely black, nearly black, corrupted, "
        "or impossible to judge, do not invent scene details; recommend a safe recovery/test exposure using only current "
        "and supported values, and state that the image was not judgeable. Never return empty braces for settings. "
        "IMPORTANT: Return a bare JSON object, not an array. Use ordinary straight ASCII double quotes around every key and string. "
        "Never use curly/smart quotes, single quotes, comments, or trailing commas.\n\n"
        f"CURRENT SETTINGS (live values read from the camera):\n{json.dumps(current, indent=2)}\n\n"
        f"SUPPORTED WRITABLE VALUES (choose exact values only):\n{json.dumps(supported, indent=2)}\n\n"
        f"REQUIRED JSON SHAPE (example values are current camera values):\n{json.dumps(schema, indent=2)}"
    )


def _extract_json_candidate(text: str) -> str:
    fenced = re.search(r"```(?:json|javascript|js|python)?\s*(.*?)\s*```", text, flags=re.IGNORECASE | re.DOTALL)
    candidate = fenced.group(1).strip() if fenced else text.strip()

    # Chat apps and iOS occasionally turn ordinary JSON quotes into typographic
    # quotes. Normalize only quote-like characters; do not alter apostrophes.
    candidate = candidate.translate(str.maketrans({
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
        "\u00ab": '"', "\u00bb": '"', "\uff02": '"',
        "\u00a0": " ",
    }))

    # Pull out the first complete-looking object/array when the AI added prose.
    starts = [position for position in (candidate.find("{"), candidate.find("[")) if position >= 0]
    if starts:
        start = min(starts)
        object_end = candidate.rfind("}")
        array_end = candidate.rfind("]")
        end = max(object_end, array_end)
        if end > start:
            candidate = candidate[start : end + 1]
    return candidate.strip()


def parse_external_ai_response(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text:
        raise GPhotoError("Paste the external AI's JSON response first.")

    candidate = _extract_json_candidate(text)
    payload: Any
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as json_exc:
        # Some replies omit the brackets around a final list of warning strings.
        string = r'"(?:[^"\\]|\\.)*"'
        candidate = re.sub(
            rf'("warnings"\s*:\s*)({string}(?:\s*,\s*{string})+)(?=\s*,?\s*}}\s*\]?\s*$)',
            r'\1[\2]',
            candidate,
        )
        # Be forgiving of Python-style dictionaries produced by some models
        # (single quotes, True/False/None), while literal_eval remains safe.
        try:
            payload = ast.literal_eval(candidate)
        except (ValueError, SyntaxError):
            # A very common near-JSON mistake is a trailing comma. Repair only
            # that narrow syntax error, then retry strict JSON.
            repaired = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                payload = json.loads(repaired)
            except json.JSONDecodeError:
                raise GPhotoError(
                    f"Could not read the AI response as JSON: {json_exc.msg} at line {json_exc.lineno}, "
                    f"column {json_exc.colno}. CameraLink accepts straight or smart quotes, a single-item array, "
                    "and fenced JSON. Tap Show Prompt and resend it if the response is incomplete."
                ) from json_exc

    # Accept a single-object array because some ChatGPT responses wrap the
    # requested object despite being told not to.
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict):
        payload = payload[0]

    if not isinstance(payload, dict):
        raise GPhotoError("The AI response must contain one JSON object (a single-item array is also accepted).")
    unknown = set(payload) - ALLOWED_TOP_LEVEL
    if unknown:
        raise GPhotoError(f"Unknown top-level AI fields were rejected: {', '.join(sorted(unknown))}.")
    settings = payload.get("settings")
    if not isinstance(settings, dict) or not settings:
        raise GPhotoError("The AI response must include a non-empty settings object.")
    if len(settings) > 20:
        raise GPhotoError("The AI response contains too many settings.")

    cleaned_settings: dict[str, str | int | float | bool] = {}
    for key, value in settings.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", key):
            raise GPhotoError("The AI response contains an invalid setting name.")
        if not isinstance(value, (str, int, float, bool)):
            raise GPhotoError(f"AI setting {key!r} must be a simple string, number, or boolean.")
        cleaned_settings[key] = value

    warnings = payload.get("warnings", [])
    if isinstance(warnings, str):
        warnings = [warnings]
    if not isinstance(warnings, list) or any(not isinstance(item, str) for item in warnings):
        raise GPhotoError("AI warnings must be a list of strings.")

    return {
        "mode_dial": str(payload.get("mode_dial", "M"))[:20],
        "settings": cleaned_settings,
        "reasoning_summary": str(payload.get("reasoning_summary", ""))[:500],
        "warnings": [item[:300] for item in warnings[:10]],
    }
