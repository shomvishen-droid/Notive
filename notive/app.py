"""Notive — Flask API & static server for AI acoustic instrument diagnostics."""

from __future__ import annotations

import os
from typing import Any, Dict

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

from analyzer.audio_dsp import analyze_audio_bytes
from analyzer.diagnostic_engine import run_diagnosis
from analyzer.knowledge_base import FAMILIES, FEEDBACK_CHANGES

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit
CORS(app)


@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "service": "notive"})


@app.route("/api/config", methods=["GET"])
def get_config():
    """Return instrument families, standardized test protocols, and symptom tags."""
    payload: Dict[str, Any] = {}
    for fid, cfg in FAMILIES.items():
        payload[fid] = {
            "id": cfg["id"],
            "label": cfg["label"],
            "subtitle": cfg["subtitle"],
            "instruments": cfg["instruments"],
            "tests": cfg["tests"],
            "symptoms": [
                {"id": s["id"], "label": s["label"]} for s in cfg["symptoms"]
            ],
            "feedback_changes": [
                {"id": c["id"], "label": c["label"]} for c in FEEDBACK_CHANGES.get(fid, [])
            ],
            "causes": [
                {
                    "id": c["id"],
                    "label": c["label"],
                    "short": c["short"],
                    "color": c["color"],
                }
                for c in cfg["causes"].values()
            ],
        }
    return jsonify({"families": payload})


@app.route("/api/analyze-audio", methods=["POST"])
def analyze_audio():
    """Accept a PCM WAV file upload and return acoustic DSP features & chart data."""
    if "audio" not in request.files:
        return jsonify({"error": "Missing 'audio' file field."}), 400

    audio_file = request.files["audio"]
    wav_bytes = audio_file.read()
    if not wav_bytes:
        return jsonify({"error": "Uploaded audio file is empty."}), 400

    family = request.form.get("family", "woodwind").strip().lower()
    target_note = request.form.get("target_note", "").strip() or None
    test_id = request.form.get("test_id", "").strip() or None

    try:
        result = analyze_audio_bytes(
            wav_bytes=wav_bytes,
            family=family,
            target_note=target_note,
            test_id=test_id,
        )
        return jsonify(result)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/diagnose", methods=["POST"])
def diagnose():
    """Run Bayesian inference across acoustic test results, symptoms, notes & Q&A."""
    data = request.get_json(silent=True) or {}
    family = str(data.get("family", "woodwind")).strip().lower()
    instrument_id = str(data.get("instrument_id", "")).strip().lower()
    affected_area = str(data.get("affected_area", "")).strip()
    symptoms = data.get("symptoms") or []
    tests = data.get("tests") or {}
    answers = data.get("answers") or {}
    notes = str(data.get("notes", "")).strip()
    feedback_log = data.get("feedback_log") or []
    target_notes = data.get("target_notes") or None

    try:
        result = run_diagnosis(
            family=family,
            instrument_id=instrument_id,
            affected_area=affected_area,
            symptoms=symptoms,
            tests=tests,
            answers=answers,
            notes=notes,
            feedback_log=feedback_log,
            target_notes=target_notes,
        )
        return jsonify(result)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug)
