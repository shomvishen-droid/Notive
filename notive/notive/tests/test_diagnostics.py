"""End-to-end verification tests for Notive DSP, Bayesian engine & Flask API."""

from __future__ import annotations

import io
import os
import sys
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import app
from analyzer.audio_dsp import analyze_audio_bytes, note_name_to_freq, parse_note, parse_target_notes


def make_wav_bytes(samples: np.ndarray, sr: int = 22050) -> bytes:
    peak = float(np.max(np.abs(samples)))
    if peak > 1e-6:
        samples = samples / peak * 0.85
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def synth_wind(
    freq: float,
    dur: float = 2.6,
    sr: int = 22050,
    noise: float = 0.02,
    attack_sec: float = 0.03,
    jitter_cents: float = 1.5,
    cents_offset: float = 0.0,
    warble_hz: float = 0.0,
    warble_depth: float = 0.0,
    squeak: bool = False,
    odd_bias: float = 1.0,
    even_bias: float = 0.2,
) -> bytes:
    rng = np.random.default_rng(42)
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    f0 = freq * (2.0 ** (cents_offset / 1200.0))
    cents = jitter_cents * np.sin(2 * np.pi * 3.2 * t)
    if squeak:
        cents = cents + np.where((t > 0.7) & (t < 0.88), 1200.0, 0.0)
    f_inst = f0 * (2.0 ** (cents / 1200.0))
    phase = 2 * np.pi * np.cumsum(f_inst) / sr
    y = np.zeros_like(t)
    for k in range(1, 8):
        w = odd_bias / (k ** 1.15) if k % 2 == 1 else even_bias / (k ** 1.3)
        y += w * np.sin(k * phase)
    y += noise * rng.normal(0, 1, size=len(t))
    env = np.minimum(1.0, t / max(0.005, attack_sec))
    env = np.minimum(env, np.maximum(0.0, (dur - t) / 0.1))
    if warble_hz > 0:
        env *= 1.0 - warble_depth * (0.5 + 0.5 * np.sin(2 * np.pi * warble_hz * t))
    return make_wav_bytes(y * env, sr)


def synth_perc(
    freq: float,
    dur: float = 2.4,
    sr: int = 22050,
    decay_tau: float = 0.75,
    beating_hz: float = 0.0,
    beating_depth: float = 0.0,
    buzz_level: float = 0.0,
    droop_cents: float = 0.0,
) -> bytes:
    rng = np.random.default_rng(7)
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    cents = droop_cents * np.exp(-t / 0.1)
    f_inst = freq * (2.0 ** (cents / 1200.0))
    phase = 2 * np.pi * np.cumsum(f_inst) / sr
    y = np.sin(phase) + 0.35 * np.sin(2 * phase)
    env = np.where(t < 0.008, t / 0.008, np.exp(-t / decay_tau))
    if beating_hz > 0:
        env *= 1.0 - beating_depth * (0.5 + 0.5 * np.sin(2 * np.pi * beating_hz * t))
    if buzz_level > 0:
        buzz = 0.65 * rng.normal(0, 1, size=len(t)) + 0.35 * np.sin(2 * np.pi * 3600 * t)
        y = y * env + buzz_level * buzz * np.exp(-t / (decay_tau * 1.1))
    else:
        y = y * env
    return make_wav_bytes(y, sr)


def run_tests() -> None:
    client = app.test_client()

    # 1. Health & config
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
    cfg = client.get("/api/config").get_json()
    assert set(cfg["families"].keys()) == {"woodwind", "brass", "strings", "keyboard", "percussion"}
    total_inst = sum(len(f["instruments"]) for f in cfg["families"].values())
    assert total_inst >= 75, f"Expected broad instrument catalog, got {total_inst}"
    all_labels = " ".join(i["label"].lower() for f in cfg["families"].values() for i in f["instruments"])
    for parody in ("kazoo", "vuvuzela", "slide whistle", "otamatone", "rubber chicken"):
        assert parody not in all_labels, f"Unexpected parody instrument: {parody}"
    print(f"[PASS] Health, index HTML, and config endpoints ({total_inst} real instruments across 5 families)")

    # 2. DSP pitch & HNR accuracy on clean A4 tone
    clean_a4 = synth_wind(440.0, noise=0.01, jitter_cents=0.8)
    r_clean = analyze_audio_bytes(clean_a4, family="woodwind", target_note="A4", test_id="reference_note")
    assert r_clean["detected_note"] == "A4", f"Expected A4, got {r_clean['detected_note']}"
    assert abs(r_clean["cents_offset"]) < 5.0, f"Unexpected cents offset: {r_clean['cents_offset']}"
    assert r_clean["hnr_db"] > 18.0, f"Expected high HNR, got {r_clean['hnr_db']}"
    print(f"[PASS] Clean A4 DSP: note={r_clean['detected_note']} offset={r_clean['cents_offset']}c HNR={r_clean['hnr_db']}dB")

    # 3. Clarinet pad leak scenario via Flask API
    leak_wav = synth_wind(523.25, noise=0.45, attack_sec=0.14, jitter_cents=12, warble_hz=6.0, warble_depth=0.4)
    ref_wav = synth_wind(392.0, noise=0.02, attack_sec=0.03)
    iso_wav = synth_wind(1480.0, noise=0.02, attack_sec=0.03, dur=1.8)

    resp_p = client.post("/api/analyze-audio", data={"audio": (io.BytesIO(leak_wav), "p.wav"), "family": "woodwind", "target_note": "C5", "test_id": "long_tone"}).get_json()
    resp_r = client.post("/api/analyze-audio", data={"audio": (io.BytesIO(ref_wav), "r.wav"), "family": "woodwind", "target_note": "G4", "test_id": "reference_note"}).get_json()
    resp_i = client.post("/api/analyze-audio", data={"audio": (io.BytesIO(iso_wav), "i.wav"), "family": "woodwind", "target_note": "F#6", "test_id": "isolation_test"}).get_json()

    diag_ww = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "clarinet",
        "affected_area": "Crossing the break",
        "symptoms": ["airy_fuzzy", "slow_response", "wont_speak_soft", "specific_note"],
        "tests": {"long_tone": resp_p, "reference_note": resp_r, "isolation_test": resp_i},
        "answers": {"ww_firm_press": "yes_cleaner"},
        "notes": "Started after dropping my case last week",
    }).get_json()
    assert diag_ww["top_cause"]["id"] == "mechanical", f"Expected mechanical, got {diag_ww['top_cause']}"
    print(f"[PASS] Clarinet leak diagnosis: {diag_ww['top_cause']['label']} ({diag_ww['top_cause']['probability_pct']}%)")

    # 4. Flute hides reed cause & doesn't ask reed question
    diag_fl = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "flute",
        "symptoms": ["airy_fuzzy"],
        "tests": {"long_tone": resp_p},
        "answers": {},
    }).get_json()
    assert all(c["id"] != "reed" for c in diag_fl["ranked_causes"]), "Flute should not list reed cause"
    assert diag_fl["next_question"]["id"] != "ww_reed_swap", "Flute should not ask reed swap question"
    print("[PASS] Flute excludes reed cause and reed interview questions")

    # 5. Saxophone worn reed diagnosis
    reed_p = analyze_audio_bytes(synth_wind(440.0, noise=0.32, squeak=True, jitter_cents=14), "woodwind", "A4", "long_tone")
    assert reed_p["squeak_detected"], "Expected squeak detection"
    reed_r = analyze_audio_bytes(synth_wind(329.6, noise=0.28, jitter_cents=10), "woodwind", "E4", "reference_note")
    diag_reed = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "saxophone",
        "symptoms": ["squeaks", "airy_fuzzy"],
        "tests": {"long_tone": reed_p, "reference_note": reed_r},
        "answers": {"ww_reed_swap": "fixes"},
    }).get_json()
    assert diag_reed["top_cause"]["id"] == "reed", f"Expected reed, got {diag_reed['top_cause']}"
    print(f"[PASS] Saxophone reed diagnosis: {diag_reed['top_cause']['label']} ({diag_reed['top_cause']['probability_pct']}%)")

    # 6. Timpani lug beating diagnosis
    timp_p = analyze_audio_bytes(synth_perc(87.3, beating_hz=4.5, beating_depth=0.62, droop_cents=28), "percussion", "F2", "long_tone")
    timp_r = analyze_audio_bytes(synth_perc(116.5, beating_hz=0.0, droop_cents=3), "percussion", "Bb2", "reference_note")
    assert timp_p["beating_strength"] > 0.34, f"Expected beating > 0.34, got {timp_p['beating_strength']}"
    diag_timp = client.post("/api/diagnose", json={
        "family": "percussion",
        "instrument_id": "timpani",
        "symptoms": ["beating", "pitch_droop"],
        "tests": {"long_tone": timp_p, "reference_note": timp_r},
        "answers": {"pc_lug_balance": "uneven"},
    }).get_json()
    assert diag_timp["top_cause"]["id"] == "tuning_tension", f"Expected tuning_tension, got {diag_timp['top_cause']}"
    print(f"[PASS] Timpani beating diagnosis: {diag_timp['top_cause']['label']} ({diag_timp['top_cause']['probability_pct']}%)")

    # 7. Snare buzz diagnosis
    snare_p = analyze_audio_bytes(synth_perc(196.0, decay_tau=0.45, buzz_level=0.55), "percussion", "G3", "long_tone")
    snare_r = analyze_audio_bytes(synth_perc(196.0, decay_tau=0.55, buzz_level=0.03), "percussion", "G3", "reference_note")
    assert snare_p["buzz_tail_ratio"] > snare_r["buzz_tail_ratio"]
    diag_snare = client.post("/api/diagnose", json={
        "family": "percussion",
        "instrument_id": "snare",
        "symptoms": ["buzz_rattle"],
        "tests": {"long_tone": snare_p, "reference_note": snare_r},
        "answers": {"pc_touch_test": "stops"},
    }).get_json()
    assert diag_snare["top_cause"]["id"] == "hardware_buzz", f"Expected hardware_buzz, got {diag_snare['top_cause']}"
    print(f"[PASS] Snare buzz diagnosis: {diag_snare['top_cause']['label']} ({diag_snare['top_cause']['probability_pct']}%)")

    # 8. Trumpet valve alignment diagnosis
    trp_p = analyze_audio_bytes(synth_wind(329.6, noise=0.28, attack_sec=0.11, odd_bias=0.6, even_bias=0.15), "brass", "E4", "long_tone")
    trp_r = analyze_audio_bytes(synth_wind(392.0, noise=0.02, attack_sec=0.03, odd_bias=1.0, even_bias=0.85), "brass", "G4", "reference_note")
    trp_i = analyze_audio_bytes(synth_wind(392.0, noise=0.04, attack_sec=0.03, odd_bias=1.0, even_bias=0.6), "brass", "G4", "isolation_test")
    diag_trp = client.post("/api/diagnose", json={
        "family": "brass",
        "instrument_id": "trumpet",
        "symptoms": ["stuffy", "specific_valves"],
        "tests": {"long_tone": trp_p, "reference_note": trp_r, "isolation_test": trp_i},
        "answers": {"br_alt_fingering": "alt_better"},
    }).get_json()
    assert diag_trp["top_cause"]["id"] == "mechanical", f"Expected mechanical, got {diag_trp['top_cause']}"
    print(f"[PASS] Trumpet valve diagnosis: {diag_trp['top_cause']['label']} ({diag_trp['top_cause']['probability_pct']}%)")

    # 9. Verify tech summary is populated
    assert "NOTIVE ACOUSTIC DIAGNOSTIC SUMMARY" in diag_ww["tech_summary"]

    # 10. Post-diagnosis feedback loop: ruling out reed shifts to mechanical, and "fixed" resolves
    fb_no_change = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "saxophone",
        "symptoms": ["squeaks", "airy_fuzzy"],
        "tests": {"long_tone": reed_p, "reference_note": reed_r},
        "answers": {},
        "feedback_log": [{
            "cause_id": "reed",
            "action_title": "Rotate & A/B test a fresh broken-in reed",
            "outcome": "no_change",
            "changes": ["still_one_note"],
            "note": "Swapped to a brand new reed and C5 still leaks.",
        }],
    }).get_json()
    assert fb_no_change["top_cause"]["id"] != "reed", f"Expected shift away from reed, got {fb_no_change['top_cause']}"
    assert "WHAT WAS TRIED & HOW IT WENT:" in fb_no_change["tech_summary"]
    assert not fb_no_change["resolved"]
    print(f"[PASS] Feedback 'no_change' shifted away from reed -> {fb_no_change['top_cause']['label']} ({fb_no_change['top_cause']['probability_pct']}%)")

    fb_fixed = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "clarinet",
        "symptoms": ["airy_fuzzy", "specific_note"],
        "tests": {"long_tone": resp_p, "reference_note": resp_r},
        "answers": {},
        "feedback_log": [{
            "cause_id": "mechanical",
            "action_title": "Leak-light & feeler-gauge service",
            "outcome": "fixed",
            "changes": [],
            "note": "Bridge key cork replaced; speaks cleanly now.",
        }],
    }).get_json()
    assert fb_fixed["resolved"] is True
    assert fb_fixed["confidence_label"] == "Confirmed by outcome"
    assert "[FIXED IT]" in fb_fixed["tech_summary"]
    print("[PASS] Feedback 'fixed' marks diagnosis resolved & updates tech summary")

    # 11. Strings: Acoustic guitar fret buzz & bow-question filtering
    gtr_p = analyze_audio_bytes(synth_perc(196.0, decay_tau=0.75, buzz_level=0.45), "strings", "G3", "long_tone")
    gtr_r = analyze_audio_bytes(synth_perc(146.83, decay_tau=1.0, buzz_level=0.02), "strings", "D3", "reference_note")
    gtr_i = analyze_audio_bytes(synth_perc(196.0, decay_tau=1.0, buzz_level=0.03), "strings", "G3", "isolation_test")
    diag_gtr = client.post("/api/diagnose", json={
        "family": "strings",
        "instrument_id": "acoustic_guitar",
        "affected_area": "5th fret G string",
        "symptoms": ["fret_buzz", "one_string_note"],
        "tests": {"long_tone": gtr_p, "reference_note": gtr_r, "isolation_test": gtr_i},
        "answers": {},
        "notes": "Buzzes on frets after dry winter heat started.",
    }).get_json()
    assert diag_gtr["top_cause"]["id"] in ("mechanical_buzz", "setup_action"), f"Unexpected guitar cause: {diag_gtr['top_cause']}"
    assert diag_gtr["next_question"] is None or diag_gtr["next_question"]["id"] != "st_bow_rosin", "Guitar should not ask bow/rosin question"
    print(f"[PASS] Acoustic guitar buzz diagnosis: {diag_gtr['top_cause']['label']} ({diag_gtr['top_cause']['probability_pct']}%)")

    # 12. Strings: Cello wolf tone & bowed question active
    cello_p = analyze_audio_bytes(synth_wind(185.0, noise=0.14, jitter_cents=9, warble_hz=5.4, warble_depth=0.58), "strings", "F#3", "long_tone")
    cello_r = analyze_audio_bytes(synth_wind(146.83, noise=0.02, jitter_cents=1.8), "strings", "D3", "reference_note")
    diag_cello = client.post("/api/diagnose", json={
        "family": "strings",
        "instrument_id": "cello",
        "symptoms": ["wolf_beating", "one_string_note"],
        "tests": {"long_tone": cello_p, "reference_note": cello_r},
        "answers": {"st_bow_rosin": "still_stutters"},
    }).get_json()
    assert diag_cello["top_cause"]["id"] == "mechanical_buzz", f"Expected mechanical_buzz (wolf tone), got {diag_cello['top_cause']}"
    print(f"[PASS] Cello wolf tone diagnosis: {diag_cello['top_cause']['label']} ({diag_cello['top_cause']['probability_pct']}%)")

    # 13. Keyboard: Grand piano unison beating diagnosis
    pno_p = analyze_audio_bytes(synth_perc(440.0, decay_tau=1.1, beating_hz=3.8, beating_depth=0.62), "keyboard", "A4", "long_tone")
    pno_r = analyze_audio_bytes(synth_perc(329.63, decay_tau=1.2, beating_hz=0.0), "keyboard", "E4", "reference_note")
    diag_pno = client.post("/api/diagnose", json={
        "family": "keyboard",
        "instrument_id": "acoustic_piano",
        "symptoms": ["beating_honky", "one_key"],
        "tests": {"long_tone": pno_p, "reference_note": pno_r},
        "answers": {"kb_unison_wave": "yes_wave"},
        "notes": "Has not been tuned in over a year.",
    }).get_json()
    assert diag_pno["top_cause"]["id"] == "tuning_unison", f"Expected tuning_unison, got {diag_pno['top_cause']}"
    print(f"[PASS] Grand piano unison diagnosis: {diag_pno['top_cause']['label']} ({diag_pno['top_cause']['probability_pct']}%)")

    # 14. Keyboard: Digital piano skips acoustic-only unison/humidity questions
    diag_dig = client.post("/api/diagnose", json={
        "family": "keyboard",
        "instrument_id": "digital_piano",
        "symptoms": ["sticking_slow", "dead_loud_spike"],
        "tests": {"long_tone": pno_r},
        "answers": {},
    }).get_json()
    assert diag_dig["next_question"] is None or diag_dig["next_question"]["id"] not in ("kb_unison_wave", "kb_humidity_last_tune"), (
        f"Digital piano asked acoustic-only question: {diag_dig['next_question']}"
    )
    print(f"[PASS] Digital piano skips acoustic-only questions (top={diag_dig['top_cause']['id']})")

    # 15. Verify bass E1 (~41.2 Hz) low-frequency pitch tracking works for strings/keyboard
    low_e1 = synth_perc(41.2, dur=2.2, decay_tau=1.2)
    r_e1 = analyze_audio_bytes(low_e1, family="strings", target_note="E1", test_id="long_tone")
    assert r_e1["detected_note"] == "E1" and abs(r_e1["f0_hz"] - 41.2) < 1.5, f"Expected E1 (~41.2 Hz), got {r_e1['detected_note']} ({r_e1['f0_hz']})"
    print(f"[PASS] Low E1 pitch tracking: {r_e1['detected_note']} ({r_e1['f0_hz']} Hz)")

    # 16. Strict note validation rejects invalid notes like Z10, C10, H4, C5abc, Bb
    for bad in ("Z10", "C10", "C9", "C-1", "H4", "C5abc", "Bb", "", "Cb0", "440", "C#"):
        assert parse_note(bad) is None, f"Expected invalid note rejected: {bad!r}"
        assert note_name_to_freq(bad) is None, f"Expected None freq for invalid note: {bad!r}"
    assert parse_note("bb3")[0] == "Bb3"
    assert parse_note("BB3")[0] == "Bb3"
    assert parse_note("B♭3")[0] == "Bb3"
    assert parse_note("f♯4")[0] == "F#4"
    assert abs(note_name_to_freq("Cb4") - note_name_to_freq("B3")) < 1e-6
    assert abs(note_name_to_freq("E#4") - note_name_to_freq("F4")) < 1e-6
    valid_list, invalid_list = parse_target_notes("C5, Z10, bb3; f#4 C5 badnote")
    assert valid_list == ["C5", "Bb3", "F#4"], f"Unexpected valid list: {valid_list}"
    assert invalid_list == ["Z10", "badnote"], f"Unexpected invalid list: {invalid_list}"
    print("[PASS] Strict note parsing & multi-note validation (rejects Z10, C10, etc.)")

    # 17. Multi-target DSP analysis selects closest target note and ignores invalid tokens
    tone_g4 = synth_wind(392.0, noise=0.01, jitter_cents=0.8)
    r_multi = analyze_audio_bytes(tone_g4, family="woodwind", target_note="C5, Z10, G4, E4", test_id="long_tone")
    assert r_multi["target_note"] == "G4", f"Expected closest target G4, got {r_multi['target_note']}"
    assert r_multi["target_notes"] == ["C5", "G4", "E4"], f"Unexpected target_notes: {r_multi['target_notes']}"
    assert abs(r_multi["cents_offset"]) < 5.0, f"Unexpected offset vs G4: {r_multi['cents_offset']}"

    r_only_bad = analyze_audio_bytes(tone_g4, family="woodwind", target_note="Z10", test_id="long_tone")
    assert r_only_bad["target_note"] == "G4", f"Invalid target should fall back to detected note, got {r_only_bad['target_note']}"
    assert r_only_bad["target_notes"] == []

    diag_multi = client.post("/api/diagnose", json={
        "family": "woodwind",
        "instrument_id": "clarinet",
        "target_notes": ["C5", "Bb3", "Z10"],
        "symptoms": ["airy_fuzzy"],
        "tests": {"long_tone": r_multi},
        "answers": {},
    }).get_json()
    assert diag_multi["target_notes"] == ["C5", "Bb3"]
    assert "Target problem note(s): C5, Bb3" in diag_multi["tech_summary"]
    print("[PASS] Multi-target DSP closest-note matching & diagnostic summary inclusion")

    print("\nALL TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    run_tests()
