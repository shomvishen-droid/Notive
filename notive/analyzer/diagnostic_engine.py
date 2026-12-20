"""Bayesian acoustic diagnostic engine & adaptive question selector."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from analyzer.audio_dsp import compare_tests, parse_target_notes
from analyzer.knowledge_base import FAMILIES, FEEDBACK_CHANGES, TEXT_CLUES


def _entropy(probs: Dict[str, float]) -> float:
    h = 0.0
    for p in probs.values():
        if p > 1e-9:
            h -= p * math.log2(p)
    return h


def _normalize(weights: Dict[str, float]) -> Dict[str, float]:
    n = max(1, len(weights))
    total = sum(max(v, 1e-6) for v in weights.values())
    if total <= 0:
        return {k: 1.0 / n for k in weights}
    raw = {k: max(v, 1e-6) / total for k, v in weights.items()}
    # Mild calibration smoothing so diagnostic probabilities stay realistic & never claim 99.9% certainty
    alpha = 0.06
    return {k: (1.0 - alpha) * p + alpha / n for k, p in raw.items()}


def _apply_multipliers(
    scores: Dict[str, float],
    multipliers: Dict[str, float],
) -> None:
    for cause_id, mult in multipliers.items():
        if cause_id in scores:
            scores[cause_id] *= float(mult)


def _evaluate_acoustic_evidence(
    family: str,
    tests: Dict[str, Dict[str, Any]],
    scores: Dict[str, float],
    evidence: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Translate acoustic DSP metrics & cross-test comparisons into Bayesian evidence."""
    prob = tests.get("long_tone")
    ref = tests.get("reference_note")
    dyn = tests.get("dynamic_swell")
    iso = tests.get("isolation_test")

    deltas = compare_tests(prob, ref)
    if not prob:
        return deltas

    if family == "woodwind":
        hnr_p = prob.get("hnr_db", 20.0)
        att_p = prob.get("attack_ms", 40.0)
        stab_p = prob.get("pitch_stability_cents", 5.0)
        cents_p = prob.get("cents_offset", 0.0)
        squeak_p = prob.get("squeak_detected", False)
        beat_p = prob.get("beating_strength", 0.0)
        odd_even_p = prob.get("odd_even_ratio", 1.0)

        # Compare problem vs. reference to separate localized vs. global faults
        if ref:
            hnr_d = deltas.get("hnr_delta_db", 0.0)
            att_d = deltas.get("attack_delta_ms", 0.0)
            stab_d = deltas.get("stability_delta_cents", 0.0)
            ref_hnr = ref.get("hnr_db", 20.0)

            if hnr_d <= -4.5:
                _apply_multipliers(scores, {"mechanical": 2.4, "tuning_setup": 1.25, "reed": 0.8, "mouthpiece": 0.8})
                evidence.append({
                    "source": "acoustic",
                    "severity": "alert",
                    "title": f"Localized breathiness (+{abs(hnr_d):.1f} dB noise floor drop vs. reference)",
                    "detail": f"Problem note HNR is {hnr_p:.1f} dB while your clean reference sits at {ref_hnr:.1f} dB—strongly consistent with an air leak or pad gap specific to that note.",
                    "boosts": ["mechanical"],
                })
            elif hnr_p < 14.0 and ref_hnr < 15.0:
                _apply_multipliers(scores, {"reed": 2.0, "technique": 1.9, "mouthpiece": 1.5, "mechanical": 0.6})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Global airy / unfocused tone across both notes",
                    "detail": f"Both the problem note ({hnr_p:.1f} dB HNR) and reference ({ref_hnr:.1f} dB HNR) show elevated air noise, pointing away from a single key leak toward reed, mouthpiece, or embouchure.",
                    "boosts": ["reed", "technique", "mouthpiece"],
                })

            if att_d >= 35.0:
                _apply_multipliers(scores, {"mechanical": 2.2, "reed": 1.2})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Delayed response (+{att_d:.0f} ms slower attack than reference)",
                    "detail": f"Attack rose in {att_p:.0f} ms vs. {ref.get('attack_ms', 0):.0f} ms on the reference note, typical of a leaking pad, weak spring, or sticky key.",
                    "boosts": ["mechanical"],
                })

            if stab_d >= 6.0:
                _apply_multipliers(scores, {"mechanical": 1.8, "reed": 1.4, "technique": 1.2})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Localized pitch instability (+{stab_d:.1f}¢ jitter vs. reference)",
                    "detail": f"The problem note wanders ±{stab_p:.1f}¢ compared to ±{ref.get('pitch_stability_cents', 0):.1f}¢ on your reference note.",
                    "boosts": ["mechanical", "reed"],
                })
        else:
            if hnr_p < 13.5:
                _apply_multipliers(scores, {"mechanical": 1.6, "reed": 1.6, "technique": 1.4})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Low harmonic clarity (HNR {hnr_p:.1f} dB)",
                    "detail": "Substantial breath noise relative to harmonic peaks. Add a clean reference recording to tell if it's global or note-specific.",
                    "boosts": ["mechanical", "reed"],
                })

        if squeak_p or (dyn and dyn.get("squeak_detected")):
            _apply_multipliers(scores, {"reed": 2.4, "technique": 1.7, "mouthpiece": 1.5, "mechanical": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": "High-frequency squeak / chirp transient detected",
                "detail": "Detected sudden upper-partial jump(s) characteristic of asymmetric reed vibration, tip damage, biting, or an inadvertent slight leak.",
                "boosts": ["reed", "technique", "mouthpiece"],
            })

        if beat_p > 0.40:
            _apply_multipliers(scores, {"mechanical": 2.1, "reed": 1.5})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Amplitude warble / motorboating ({prob.get('beating_freq_hz', 0):.1f} Hz)",
                "detail": f"Modulation strength of {beat_p:.2f} indicates competing acoustic modes—classic for a tiny pad leak, trapped moisture, or warped reed rail.",
                "boosts": ["mechanical", "reed"],
            })

        if abs(cents_p) >= 20.0:
            direction = "sharp" if cents_p > 0 else "flat"
            _apply_multipliers(scores, {"tuning_setup": 2.0, "technique": 1.4, "mechanical": 1.15})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Substantial intonation offset ({abs(cents_p):.1f}¢ {direction})",
                "detail": f"Measured {prob.get('detected_note')} at {prob.get('f0_hz'):.1f} Hz ({cents_p:+.1f}¢ vs. target {prob.get('target_note')}).",
                "boosts": ["tuning_setup", "technique"],
            })

        if odd_even_p > 4.2 and hnr_p > 15.0:
            evidence.append({
                "source": "acoustic",
                "severity": "info",
                "title": f"Strong odd-harmonic profile ({odd_even_p:.1f}× odd/even)",
                "detail": "Consistent with a stopped cylindrical bore response (or a stiff reed dominating fundamental energy).",
                "boosts": ["reed"],
            })

        if dyn and abs(dyn.get("dynamic_pitch_range_cents", 0.0)) >= 18.0:
            dpr = dyn["dynamic_pitch_range_cents"]
            _apply_multipliers(scores, {"technique": 1.8, "reed": 1.7})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Large pitch swing across dynamics ({dpr:+.1f}¢ pp→f)",
                "detail": "Pitch shifted steeply between soft and loud playing, typical of embouchure/voicing changes or a reed strength mismatch.",
                "boosts": ["technique", "reed"],
            })

        if iso:
            iso_hnr = iso.get("hnr_db", 18.0)
            iso_stab = iso.get("pitch_stability_cents", 5.0)
            iso_squeak = iso.get("squeak_detected", False)
            if iso_hnr >= 16.5 and iso_stab <= 10.0 and not iso_squeak:
                _apply_multipliers(scores, {"mechanical": 2.4, "tuning_setup": 1.35, "reed": 0.55, "mouthpiece": 0.55})
                evidence.append({
                    "source": "acoustic",
                    "severity": "good",
                    "title": "Isolation test sounded clean & focused",
                    "detail": f"Mouthpiece/barrel (or headjoint) alone achieved {iso_hnr:.1f} dB HNR and ±{iso_stab:.1f}¢ stability—clearing the upper end and pointing toward the instrument body.",
                    "boosts": ["mechanical"],
                })
            else:
                _apply_multipliers(scores, {"reed": 2.2, "mouthpiece": 2.0, "technique": 1.9, "mechanical": 0.45})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Instability persisted on isolated mouthpiece / headjoint",
                    "detail": f"Even detached from the body, the test measured {iso_hnr:.1f} dB HNR / ±{iso_stab:.1f}¢ jitter—pointing straight to reed, mouthpiece seal, or embouchure.",
                    "boosts": ["reed", "mouthpiece", "technique"],
                })

    elif family == "brass":
        hnr_p = prob.get("hnr_db", 18.0)
        att_p = prob.get("attack_ms", 45.0)
        stab_p = prob.get("pitch_stability_cents", 6.0)
        cents_p = prob.get("cents_offset", 0.0)
        cent_ratio = prob.get("spectral_centroid_ratio", 3.0)

        if ref:
            hnr_d = deltas.get("hnr_delta_db", 0.0)
            att_d = deltas.get("attack_delta_ms", 0.0)
            stab_d = deltas.get("stability_delta_cents", 0.0)
            cent_d = deltas.get("centroid_ratio_delta", 0.0)

            if hnr_d <= -4.0 or att_d >= 30.0:
                _apply_multipliers(scores, {"mechanical": 2.3, "leak_obstruction": 2.1, "technique": 0.75})
                evidence.append({
                    "source": "acoustic",
                    "severity": "alert",
                    "title": "Problem note underperforms open reference",
                    "detail": f"Compared to your reference note: HNR shifted {hnr_d:+.1f} dB and attack latency shifted {att_d:+.0f} ms—pointing to a valve alignment, slide obstruction, or branch leak.",
                    "boosts": ["mechanical", "leak_obstruction"],
                })

            if cent_d <= -0.9:
                _apply_multipliers(scores, {"mechanical": 1.9, "leak_obstruction": 1.8})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Darker / muffled overtone spectrum vs. reference",
                    "detail": f"Normalized brightness dropped by {abs(cent_d):.2f}× f0, consistent with stuffy valve tubing, dent restriction, or buildup inside the branch.",
                    "boosts": ["mechanical", "leak_obstruction"],
                })

            if stab_d >= 6.5:
                _apply_multipliers(scores, {"leak_obstruction": 1.7, "technique": 1.6, "mechanical": 1.4})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Slotting instability (+{stab_d:.1f}¢ jitter vs. open reference)",
                    "detail": f"Pitch variance rose to ±{stab_p:.1f}¢ on the problem note.",
                    "boosts": ["leak_obstruction", "technique"],
                })

        if abs(cents_p) >= 18.0:
            direction = "sharp" if cents_p > 0 else "flat"
            _apply_multipliers(scores, {"tuning_setup": 2.1, "technique": 1.3, "mechanical": 1.2})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Pitch offset of {abs(cents_p):.1f}¢ {direction}",
                "detail": f"Measured {prob.get('detected_note')} at {prob.get('f0_hz'):.1f} Hz ({cents_p:+.1f}¢ from target).",
                "boosts": ["tuning_setup"],
            })

        if cent_ratio < 2.1:
            _apply_multipliers(scores, {"leak_obstruction": 1.5, "mechanical": 1.4, "mouthpiece": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Low harmonic brilliance ({cent_ratio:.2f}× f0 centroid)",
                "detail": "Upper brass partials are unusually damped—check for internal buildup, misaligned ports, or weak air speed.",
                "boosts": ["leak_obstruction", "mechanical"],
            })

        if hnr_p < 12.5 and (not ref or ref.get("hnr_db", 18.0) < 16.0):
            _apply_multipliers(scores, {"technique": 1.9, "leak_obstruction": 1.7, "mouthpiece": 1.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Airy / double-buzz floor (HNR {hnr_p:.1f} dB)",
                "detail": "Elevated non-harmonic energy across playing signals unfocused aperture buzz, a leaking water key, or poor shank seal.",
                "boosts": ["technique", "leak_obstruction"],
            })

        if iso:
            iso_hnr = iso.get("hnr_db", 15.0)
            iso_stab = iso.get("pitch_stability_cents", 8.0)
            if iso_hnr >= 14.0 and iso_stab <= 13.0:
                _apply_multipliers(scores, {"mechanical": 2.4, "leak_obstruction": 2.2, "technique": 0.55})
                evidence.append({
                    "source": "acoustic",
                    "severity": "good",
                    "title": "Mouthpiece buzz test was centered & steady",
                    "detail": f"Isolated buzz held {iso_hnr:.1f} dB HNR and ±{iso_stab:.1f}¢ stability, pointing past your embouchure to the horn tubing/valves/water keys.",
                    "boosts": ["mechanical", "leak_obstruction"],
                })
            else:
                _apply_multipliers(scores, {"technique": 2.5, "mouthpiece": 1.8, "mechanical": 0.45})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Unsteady or airy mouthpiece buzz",
                    "detail": f"Buzz test alone showed {iso_hnr:.1f} dB HNR and ±{iso_stab:.1f}¢ wobble—focus on lip-buzz centering and mouthpiece rim/shank condition first.",
                    "boosts": ["technique", "mouthpiece"],
                })

    elif family == "strings":
        hnr_p = prob.get("hnr_db", 18.0)
        stab_p = prob.get("pitch_stability_cents", 5.0)
        cents_p = prob.get("cents_offset", 0.0)
        beat_p = prob.get("beating_strength", 0.0)
        buzz_p = prob.get("buzz_tail_ratio", 0.0)
        hf_p = prob.get("hf_noise_ratio", 0.0)
        decay_p = prob.get("decay_rt60_sec", 0.0)
        cent_ratio = prob.get("spectral_centroid_ratio", 3.0)

        if buzz_p > 0.24 or hf_p > 0.26:
            _apply_multipliers(scores, {"mechanical_buzz": 2.6, "setup_action": 1.8})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"High-frequency fret / hardware buzz ({max(buzz_p, hf_p) * 100:.0f}% upper energy)",
                "detail": "Rattle energy above 2 kHz points to fret buzz, low string action, loose tuners/chinrest, or an open glue seam.",
                "boosts": ["mechanical_buzz", "setup_action"],
            })

        if beat_p > 0.35:
            _apply_multipliers(scores, {"mechanical_buzz": 2.4, "strings_wear": 1.5, "setup_action": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"Wolf tone / warble beating ({prob.get('beating_freq_hz', 0):.1f} Hz)",
                "detail": f"Modulation strength of {beat_p:.2f} indicates a fighting body resonance (wolf note), false string overtone, or unstable bow contact.",
                "boosts": ["mechanical_buzz", "strings_wear"],
            })

        if hnr_p < 13.0:
            _apply_multipliers(scores, {"technique": 2.0, "setup_action": 1.7, "strings_wear": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Scratchy / noisy tone floor (HNR {hnr_p:.1f} dB)",
                "detail": "Elevated broadband noise relative to harmonics suggests bow pressure/rosin imbalance, uneven contact point, or string buzz.",
                "boosts": ["technique", "setup_action"],
            })

        if abs(cents_p) >= 16.0:
            direction = "sharp" if cents_p > 0 else "flat"
            _apply_multipliers(scores, {"tuning_intonation": 2.2, "strings_wear": 1.4, "setup_action": 1.2})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Intonation drift ({abs(cents_p):.1f}¢ {direction})",
                "detail": f"Measured {prob.get('detected_note')} at {prob.get('f0_hz'):.1f} Hz ({cents_p:+.1f}¢ vs. target {prob.get('target_note')}).",
                "boosts": ["tuning_intonation"],
            })

        if ref:
            decay_d = deltas.get("decay_delta_sec", 0.0)
            buzz_d = deltas.get("buzz_delta", 0.0)
            hnr_d = deltas.get("hnr_delta_db", 0.0)
            cent_d = deltas.get("centroid_ratio_delta", 0.0)
            if hnr_d <= -4.5:
                _apply_multipliers(scores, {"mechanical_buzz": 2.0, "strings_wear": 1.7, "setup_action": 1.3})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Localized tone loss ({hnr_d:+.1f} dB HNR vs. reference)",
                    "detail": "Problem note has noticeably more noise/buzz than your healthy reference string/note.",
                    "boosts": ["mechanical_buzz", "strings_wear"],
                })
            if decay_d <= -0.35 or (decay_p > 0 and ref.get("decay_rt60_sec", 0) > 0 and decay_p < ref["decay_rt60_sec"] * 0.62):
                _apply_multipliers(scores, {"strings_wear": 2.3, "setup_action": 1.6, "mechanical_buzz": 1.4})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Choked sustain ({decay_p:.2f}s vs. {ref.get('decay_rt60_sec', 0):.2f}s reference)",
                    "detail": "Shortened ring compared to your healthy string often indicates a dead string, choking fret/nut slot, or high damping.",
                    "boosts": ["strings_wear", "setup_action"],
                })
            if buzz_d >= 0.12:
                _apply_multipliers(scores, {"mechanical_buzz": 2.3, "setup_action": 1.6})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Higher buzz floor vs. reference (+{buzz_d * 100:.0f}%)",
                    "detail": "Buzz is localized to this string or fret rather than affecting the entire instrument.",
                    "boosts": ["mechanical_buzz"],
                })
            if cent_d <= -0.8 and cent_ratio < 2.2:
                _apply_multipliers(scores, {"strings_wear": 2.0, "technique": 1.3})
                evidence.append({
                    "source": "acoustic",
                    "severity": "info",
                    "title": "Duller overtone sheen than reference string",
                    "detail": "Upper harmonics dropped off faster than your healthy string—typical of worn or oxidized windings.",
                    "boosts": ["strings_wear"],
                })

        if iso:
            iso_buzz = iso.get("buzz_tail_ratio", 0.0)
            iso_hnr = iso.get("hnr_db", 16.0)
            if iso_buzz < 0.16 and iso_hnr >= 15.0:
                _apply_multipliers(scores, {"mechanical_buzz": 2.1, "technique": 1.9, "tuning_intonation": 1.3, "strings_wear": 0.6})
                evidence.append({
                    "source": "acoustic",
                    "severity": "good",
                    "title": "Open string rang cleanly",
                    "detail": f"Open string measured {iso_hnr:.1f} dB HNR with low buzz—clearing the bare string and pointing toward fret height, finger placement, or action.",
                    "boosts": ["mechanical_buzz", "technique"],
                })
            else:
                _apply_multipliers(scores, {"strings_wear": 2.2, "setup_action": 2.0, "mechanical_buzz": 1.4, "technique": 0.55})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Issue persisted on the open string",
                    "detail": "Even unfretted, the string showed noise/buzz or instability—pointing to string wear, nut slot height, bridge, or hardware rattle.",
                    "boosts": ["strings_wear", "setup_action"],
                })

        if stab_p > 12.0:
            _apply_multipliers(scores, {"tuning_intonation": 1.6, "technique": 1.6, "strings_wear": 1.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Pitch wander (±{stab_p:.1f}¢ jitter)",
                "detail": "Sustained pitch fluctuated—check for false string harmonics, slipping pegs, or uneven finger/bow pressure.",
                "boosts": ["tuning_intonation", "strings_wear"],
            })

    elif family == "keyboard":
        hnr_p = prob.get("hnr_db", 18.0)
        att_p = prob.get("attack_ms", 25.0)
        cents_p = prob.get("cents_offset", 0.0)
        beat_p = prob.get("beating_strength", 0.0)
        buzz_p = prob.get("buzz_tail_ratio", 0.0)
        decay_p = prob.get("decay_rt60_sec", 1.8)
        cent_ratio = prob.get("spectral_centroid_ratio", 3.0)

        if beat_p > 0.32:
            _apply_multipliers(scores, {"tuning_unison": 3.0, "voicing_hammers": 1.2})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"Unison string beating detected ({prob.get('beating_freq_hz', 0):.1f} Hz)",
                "detail": f"Rhythmic amplitude pulsing ({beat_p:.2f}) is the classic acoustic fingerprint of one string in a unison slipping out of tune.",
                "boosts": ["tuning_unison"],
            })

        if buzz_p > 0.26:
            _apply_multipliers(scores, {"mechanical_pedal": 2.7, "action_regulation": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"Buzz / sympathetic rattle tail ({buzz_p * 100:.0f}% upper energy)",
                "detail": "Lingering energy above 2 kHz suggests a vibrating lid/rack object, loose soundboard/hardware, pedal trapwork buzz, or speaker grille resonance.",
                "boosts": ["mechanical_pedal"],
            })

        if att_p > 75.0:
            _apply_multipliers(scores, {"action_regulation": 2.4, "technique": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Sluggish key attack ({att_p:.0f} ms rise)",
                "detail": "Slower-than-normal transient onset can reflect sticking key bushings, delayed escapement, or a dusty digital velocity sensor.",
                "boosts": ["action_regulation"],
            })

        if abs(cents_p) >= 14.0:
            direction = "sharp" if cents_p > 0 else "flat"
            _apply_multipliers(scores, {"tuning_unison": 2.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Key pitch drift ({abs(cents_p):.1f}¢ {direction})",
                "detail": f"Measured {prob.get('detected_note')} at {prob.get('f0_hz'):.1f} Hz ({cents_p:+.1f}¢ vs. target {prob.get('target_note')}).",
                "boosts": ["tuning_unison"],
            })

        if ref:
            beat_d = deltas.get("beating_delta", 0.0)
            cent_d = deltas.get("centroid_ratio_delta", 0.0)
            decay_d = deltas.get("decay_delta_sec", 0.0)
            buzz_d = deltas.get("buzz_delta", 0.0)
            att_d = deltas.get("attack_delta_ms", 0.0)

            if beat_d >= 0.14:
                _apply_multipliers(scores, {"tuning_unison": 2.6})
                evidence.append({
                    "source": "acoustic",
                    "severity": "alert",
                    "title": f"Stronger beating than neighbor key (+{beat_d:.2f})",
                    "detail": "Pulsing stands out specifically on this key compared to your healthy neighboring key.",
                    "boosts": ["tuning_unison"],
                })
            if abs(cent_d) >= 0.85:
                tone_dir = "brighter / harsher" if cent_d > 0 else "duller / muffled"
                _apply_multipliers(scores, {"voicing_hammers": 2.6})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Key sounds noticeably {tone_dir} than neighbor",
                    "detail": f"Normalized spectral brightness shifted {cent_d:+.2f}× f0 vs. the adjacent key—consistent with uneven hammer felt wear, voicing, or speaker/zone EQ.",
                    "boosts": ["voicing_hammers"],
                })
            if decay_d <= -0.45 or (decay_p > 0 and ref.get("decay_rt60_sec", 0) > 0 and decay_p < ref["decay_rt60_sec"] * 0.62):
                _apply_multipliers(scores, {"mechanical_pedal": 2.2, "action_regulation": 1.6, "technique": 1.2})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Choked sustain ({decay_p:.2f}s vs. {ref.get('decay_rt60_sec', 0):.2f}s neighbor)",
                    "detail": "This key dies out much faster than its neighbor—check damper clearance, key return, or a muted/blocked string.",
                    "boosts": ["mechanical_pedal", "action_regulation"],
                })
            if buzz_d >= 0.12:
                _apply_multipliers(scores, {"mechanical_pedal": 2.3})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Elevated buzz tail vs. neighbor (+{buzz_d * 100:.0f}%)",
                    "detail": "Buzz is concentrated on this pitch, typical of a sympathetic resonance or loose part tuned near this note.",
                    "boosts": ["mechanical_pedal"],
                })
            if att_d >= 28.0:
                _apply_multipliers(scores, {"action_regulation": 2.4})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": f"Slower response than neighbor (+{att_d:.0f} ms)",
                    "detail": "Attack lags behind the neighboring key—consistent with action friction, regulation, or dirty sensor contacts.",
                    "boosts": ["action_regulation"],
                })
        elif 0 < decay_p < 0.65:
            _apply_multipliers(scores, {"mechanical_pedal": 1.8, "action_regulation": 1.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Short sustain ({decay_p:.2f}s RT60)",
                "detail": "Key decayed abruptly—check damper lift and touch release.",
                "boosts": ["mechanical_pedal"],
            })

        if iso:
            if iso.get("decay_rt60_sec", 0) > max(1.0, decay_p * 1.45):
                _apply_multipliers(scores, {"mechanical_pedal": 2.2, "technique": 1.5})
                evidence.append({
                    "source": "acoustic",
                    "severity": "info",
                    "title": "Sustain opened up noticeably with pedal held",
                    "detail": "Key-only sustain was shorter than pedal-down sustain—check damper alignment or finger release timing.",
                    "boosts": ["mechanical_pedal", "technique"],
                })
            if iso.get("buzz_tail_ratio", 0) > 0.30:
                _apply_multipliers(scores, {"mechanical_pedal": 2.3})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Pedal test amplified sympathetic buzz",
                    "detail": "Lifting all dampers let adjacent strings or case hardware buzz loudly.",
                    "boosts": ["mechanical_pedal"],
                })

        if hnr_p < 12.0 and not ref:
            _apply_multipliers(scores, {"mechanical_pedal": 1.6, "voicing_hammers": 1.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Noisy sustain spectrum (HNR {hnr_p:.1f} dB)",
                "detail": "Add a neighboring key recording to isolate single-key mechanical buzz from room noise.",
                "boosts": ["mechanical_pedal"],
            })

    elif family == "percussion":
        beat_p = prob.get("beating_strength", 0.0)
        buzz_p = prob.get("buzz_tail_ratio", 0.0)
        decay_p = prob.get("decay_rt60_sec", 1.2)
        droop_p = prob.get("pitch_droop_cents", 0.0)
        hf_p = prob.get("hf_noise_ratio", 0.0)

        if beat_p > 0.34:
            _apply_multipliers(scores, {"tuning_tension": 2.8, "damage_wear": 1.2})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"Strong lug / overtone beating ({prob.get('beating_freq_hz', 0):.1f} Hz)",
                "detail": f"Amplitude wobble of {beat_p:.2f} indicates closely competing modal pitches—classic sign of uneven head tension around the rim.",
                "boosts": ["tuning_tension"],
            })

        if buzz_p > 0.25 or hf_p > 0.28:
            _apply_multipliers(scores, {"hardware_buzz": 2.7, "sympathetic": 1.7})
            evidence.append({
                "source": "acoustic",
                "severity": "alert",
                "title": f"Persistent high-frequency buzz tail ({buzz_p * 100:.0f}% upper energy)",
                "detail": "Excess energy above 2 kHz lingers after the initial strike—typical of loose lugs/washers, twisted snare wires, or sympathetic stand buzz.",
                "boosts": ["hardware_buzz", "sympathetic"],
            })

        if droop_p > 16.0:
            _apply_multipliers(scores, {"tuning_tension": 2.2, "damage_wear": 1.4})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Post-attack pitch droop (+{droop_p:.1f}¢ initial sharp bend)",
                "detail": "Tension dips quickly after impact—check head seating, worn film stretch, or striking too hard/low-tensioned.",
                "boosts": ["tuning_tension"],
            })

        if ref:
            decay_d = deltas.get("decay_delta_sec", 0.0)
            buzz_d = deltas.get("buzz_delta", 0.0)
            beat_d = deltas.get("beating_delta", 0.0)
            if decay_d <= -0.35 or (decay_p > 0 and ref.get("decay_rt60_sec", 0) > 0 and decay_p < ref["decay_rt60_sec"] * 0.6):
                _apply_multipliers(scores, {"damage_wear": 2.4, "hardware_buzz": 1.5, "technique": 1.25})
                evidence.append({
                    "source": "acoustic",
                    "severity": "alert",
                    "title": f"Choked sustain ({decay_p:.2f}s vs. {ref.get('decay_rt60_sec', 0):.2f}s reference)",
                    "detail": "Decay ends dramatically faster than your healthy reference—check for a cracked bar, worn/pitted head, over-tight mount, or choking snares.",
                    "boosts": ["damage_wear", "hardware_buzz"],
                })
            if buzz_d >= 0.14:
                _apply_multipliers(scores, {"hardware_buzz": 2.3, "sympathetic": 1.5})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Elevated rattle tail compared to reference",
                    "detail": f"Tail noise ratio jumped {buzz_d * 100:+.0f}% above your reference strike.",
                    "boosts": ["hardware_buzz"],
                })
            if beat_d >= 0.16:
                _apply_multipliers(scores, {"tuning_tension": 2.2})
                evidence.append({
                    "source": "acoustic",
                    "severity": "warn",
                    "title": "Stronger beating than healthy reference",
                    "detail": f"Wobble intensity is +{beat_d:.2f} higher than your reference strike.",
                    "boosts": ["tuning_tension"],
                })
        elif 0 < decay_p < 0.42:
            _apply_multipliers(scores, {"damage_wear": 1.9, "hardware_buzz": 1.4, "technique": 1.3})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": f"Short / dead decay ({decay_p:.2f}s extrapolated RT60)",
                "detail": "Sustain drops off rapidly—check head age, bar hairline cracks, or choked mounting.",
                "boosts": ["damage_wear"],
            })

        if dyn and dyn.get("buzz_tail_ratio", 0.0) > 0.30:
            _apply_multipliers(scores, {"hardware_buzz": 2.0, "sympathetic": 1.6})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": "Buzz triggered even on soft tap (pp)",
                "detail": "Rattle persists at low strike velocity, pointing toward loose snare strands, washers, or an adjacent resonant surface.",
                "boosts": ["hardware_buzz"],
            })

        if iso and iso.get("beating_strength", 0.0) > 0.38:
            _apply_multipliers(scores, {"tuning_tension": 2.3})
            evidence.append({
                "source": "acoustic",
                "severity": "warn",
                "title": "Edge strike amplifies lug beating",
                "detail": f"Striking near the rim increased wobble to {iso['beating_strength']:.2f} ({iso.get('beating_freq_hz', 0):.1f} Hz), confirming uneven perimeter tension.",
                "boosts": ["tuning_tension"],
            })

    return deltas


def _extract_text_clues(
    family: str,
    notes: str,
    scores: Dict[str, float],
    evidence: List[Dict[str, Any]],
) -> None:
    if not notes or not notes.strip():
        return
    lower = notes.lower()
    matched = 0
    for clue in TEXT_CLUES.get(family, []):
        if any(p in lower for p in clue["patterns"]):
            _apply_multipliers(scores, clue["weights"])
            evidence.append({
                "source": "note",
                "severity": "info",
                "title": clue["label"],
                "detail": "Extracted from your player notes and folded into the diagnostic model.",
                "boosts": list(clue["weights"].keys()),
            })
            matched += 1
            if matched >= 3:
                break


def _select_next_question(
    family_cfg: Dict[str, Any],
    instrument_id: str,
    posterior: Dict[str, float],
    answers: Dict[str, str],
    max_questions: int = 5,
) -> Optional[Dict[str, Any]]:
    """Select the unanswered question with highest expected Shannon information gain."""
    if len(answers) >= max_questions:
        return None

    # Stop early if already very confident after at least 2 questions
    top_prob = max(posterior.values()) if posterior else 0.0
    if len(answers) >= 2 and top_prob >= 0.78:
        return None

    inst_meta = next((i for i in family_cfg["instruments"] if i["id"] == instrument_id), None)
    uses_reed = bool(inst_meta.get("uses_reed", False)) if inst_meta else False
    uses_bow = bool(inst_meta.get("uses_bow", False)) if inst_meta else False
    is_acoustic = bool(inst_meta.get("is_acoustic", True)) if inst_meta else True
    has_strings = bool(inst_meta.get("has_strings", False)) if inst_meta else False

    cur_h = _entropy(posterior)
    best_q = None
    best_gain = -1.0

    for q in family_cfg["questions"]:
        if q["id"] in answers:
            continue
        if q.get("requires_reed") and not uses_reed:
            continue
        if q.get("requires_bow") and not uses_bow:
            continue
        if q.get("is_acoustic") and not is_acoustic:
            continue
        if q.get("has_strings") and not has_strings:
            continue

        # Estimate expected entropy reduction across non-skip options
        informative_opts = [o for o in q["options"] if o.get("weights")]
        if not informative_opts:
            continue

        exp_h = 0.0
        for opt in informative_opts:
            sim = dict(posterior)
            _apply_multipliers(sim, opt["weights"])
            sim_p = _normalize(sim)
            exp_h += _entropy(sim_p) / len(informative_opts)

        gain = cur_h - exp_h
        if gain > best_gain:
            best_gain = gain
            best_q = q

    if best_q is None:
        return None

    return {
        "id": best_q["id"],
        "prompt": best_q["prompt"],
        "why": best_q["why"],
        "expected_gain_bits": round(max(0.0, best_gain), 2),
        "options": [{"id": o["id"], "label": o["label"]} for o in best_q["options"]],
    }


def _apply_feedback_log(
    family: str,
    family_cfg: Dict[str, Any],
    feedback_log: List[Dict[str, Any]],
    scores: Dict[str, float],
    evidence: List[Dict[str, Any]],
) -> Tuple[bool, List[Dict[str, Any]], Optional[str]]:
    """Fold real-world post-diagnosis fix attempts back into Bayesian inference."""
    change_lookup = {c["id"]: c for c in FEEDBACK_CHANGES.get(family, [])}
    resolved = False
    confirmed_cause: Optional[str] = None
    normalized_log: List[Dict[str, Any]] = []

    for entry in feedback_log or []:
        cause_id = str(entry.get("cause_id", "")).strip()
        outcome = str(entry.get("outcome", "")).strip().lower()
        action_title = str(entry.get("action_title", "")).strip()
        change_ids = entry.get("changes") or []
        note = str(entry.get("note", "")).strip()
        cause_meta = family_cfg["causes"].get(cause_id)
        cause_label = cause_meta["label"] if cause_meta else cause_id

        change_labels: List[str] = []
        for cid in change_ids:
            meta = change_lookup.get(cid)
            if meta:
                change_labels.append(meta["label"])
                _apply_multipliers(scores, meta["weights"])

        if note:
            _extract_text_clues(family, note, scores, evidence)

        if outcome == "fixed":
            resolved = True
            confirmed_cause = cause_id if cause_id in scores else confirmed_cause
            if cause_id in scores:
                _apply_multipliers(scores, {cause_id: 8.0})
            evidence.append({
                "source": "feedback",
                "severity": "good",
                "title": f"Resolved by addressing {cause_label}",
                "detail": (
                    (f"Tried: {action_title}. " if action_title else "")
                    + (f"Outcome note: {note}" if note else "Confirmed that this fix solved the issue!")
                ),
                "boosts": [cause_id] if cause_id else [],
            })
        elif outcome == "no_change":
            if cause_id in scores:
                # Strongly penalize the ruled-out cause so the engine pivots to the next best lead
                mults = {k: (0.14 if k == cause_id else 1.25) for k in scores}
                _apply_multipliers(scores, mults)
            detail_parts = []
            if action_title:
                detail_parts.append(f"Tried: {action_title}.")
            if change_labels:
                detail_parts.append(f"Observed: {', '.join(change_labels)}.")
            if note:
                detail_parts.append(f"Note: {note}")
            if not detail_parts:
                detail_parts.append("Ruled down this cause and re-ranked remaining hypotheses.")
            evidence.append({
                "source": "feedback",
                "severity": "alert",
                "title": f"Fix didn't work — shifted away from {cause_label}",
                "detail": " ".join(detail_parts),
                "boosts": [k for k in scores if k != cause_id][:2],
            })
        elif outcome == "changed":
            if cause_id in scores:
                _apply_multipliers(scores, {cause_id: 0.72})
            detail_parts = []
            if action_title:
                detail_parts.append(f"Tried: {action_title}.")
            if change_labels:
                detail_parts.append(f"What changed: {', '.join(change_labels)}.")
            if note:
                detail_parts.append(f"Note: {note}")
            evidence.append({
                "source": "feedback",
                "severity": "warn",
                "title": f"Partial change after trying {cause_label} check",
                "detail": " ".join(detail_parts) or "Refined ranking using your follow-up observation.",
                "boosts": [cause_id] if cause_id in scores else [],
            })

        normalized_log.append({
            "cause_id": cause_id,
            "cause_label": cause_label,
            "action_title": action_title,
            "outcome": outcome,
            "change_ids": list(change_ids),
            "change_labels": change_labels,
            "note": note,
        })

    return resolved, normalized_log, confirmed_cause


def _build_tech_summary(
    family_cfg: Dict[str, Any],
    instrument_label: str,
    affected_area: str,
    ranked: List[Dict[str, Any]],
    tests: Dict[str, Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    symptoms: List[str],
    answers: Dict[str, str],
    notes: str,
    feedback_log: List[Dict[str, Any]],
    target_notes: Optional[List[str]] = None,
) -> str:
    top = ranked[0] if ranked else None
    lines = [
        f"NOTIVE ACOUSTIC DIAGNOSTIC SUMMARY",
        f"Instrument: {instrument_label} ({family_cfg['label']})",
        f"Affected note / area: {affected_area or 'Not specified'}",
    ]
    if target_notes:
        lines.append(f"Target problem note(s): {', '.join(target_notes)}")
    lines.extend([
        "",
        "TOP SUSPECTED CAUSES:",
    ])
    for idx, c in enumerate(ranked[:3], 1):
        lines.append(f"  {idx}. {c['label']} — {c['probability_pct']:.0f}%")

    if tests:
        lines.append("")
        lines.append("KEY ACOUSTIC MEASUREMENTS:")
        for t_cfg in family_cfg["tests"]:
            res = tests.get(t_cfg["id"])
            if not res:
                continue
            if family_cfg["id"] == "percussion":
                lines.append(
                    f"  - {t_cfg['short']}: f0={res['f0_hz']}Hz ({res['detected_note']}), "
                    f"RT60={res['decay_rt60_sec']}s, beating={res['beating_strength']}, "
                    f"buzz_tail={res['buzz_tail_ratio']}"
                )
            elif family_cfg["id"] in ("strings", "keyboard"):
                lines.append(
                    f"  - {t_cfg['short']}: {res['detected_note']} ({res['cents_offset']:+.1f}¢), "
                    f"HNR={res['hnr_db']}dB, RT60={res['decay_rt60_sec']}s, "
                    f"beating={res['beating_strength']}, buzz={res['buzz_tail_ratio']}"
                )
            else:
                lines.append(
                    f"  - {t_cfg['short']}: {res['detected_note']} ({res['cents_offset']:+.1f}¢), "
                    f"jitter=±{res['pitch_stability_cents']}¢, HNR={res['hnr_db']}dB, "
                    f"attack={res['attack_ms']}ms"
                )

    if symptoms:
        sym_map = {s["id"]: s["label"] for s in family_cfg["symptoms"]}
        labels = [sym_map.get(s, s) for s in symptoms]
        lines.append("")
        lines.append(f"REPORTED SYMPTOMS: {', '.join(labels)}")

    if answers:
        lines.append("")
        lines.append("FOLLOW-UP OBSERVATIONS:")
        for q in family_cfg["questions"]:
            if q["id"] in answers:
                opt = next((o for o in q["options"] if o["id"] == answers[q["id"]]), None)
                if opt:
                    lines.append(f"  - {q['prompt']} -> {opt['label']}")

    if notes and notes.strip():
        lines.append("")
        lines.append(f"PLAYER NOTES: {notes.strip()}")

    if feedback_log:
        lines.append("")
        lines.append("WHAT WAS TRIED & HOW IT WENT:")
        outcome_map = {"fixed": "FIXED IT", "changed": "PARTIAL CHANGE", "no_change": "NO CHANGE"}
        for fb in feedback_log:
            tag = outcome_map.get(fb["outcome"], fb["outcome"].upper())
            line = f"  - [{tag}] {fb['action_title'] or fb['cause_label']}"
            if fb["change_labels"]:
                line += f" | Changed: {', '.join(fb['change_labels'])}"
            if fb["note"]:
                line += f" | Note: {fb['note']}"
            lines.append(line)

    if top:
        lines.append("")
        lines.append(f"RECOMMENDED FIRST CHECK: {top['checklist'][0]['title']} — {top['checklist'][0]['detail']}")

    return "\n".join(lines)


def run_diagnosis(
    family: str,
    instrument_id: str,
    affected_area: str,
    symptoms: List[str],
    tests: Dict[str, Dict[str, Any]],
    answers: Dict[str, str],
    notes: str = "",
    feedback_log: Optional[List[Dict[str, Any]]] = None,
    target_notes: Optional[Any] = None,
) -> Dict[str, Any]:
    """Compute Bayesian posterior ranking, evidence trail, next question & action plan."""
    if family not in FAMILIES:
        raise ValueError(f"Unknown instrument family: {family}")

    cfg = FAMILIES[family]
    inst_meta = next((i for i in cfg["instruments"] if i["id"] == instrument_id), cfg["instruments"][0])
    parsed_target_notes, _ = parse_target_notes(target_notes)

    # Initialize scores with domain priors
    scores: Dict[str, float] = {cid: c["prior"] for cid, c in cfg["causes"].items()}
    # Disable reed hypothesis slightly for non-reed woodwinds (e.g., flute)
    if family == "woodwind" and not inst_meta.get("uses_reed", False) and "reed" in scores:
        scores["reed"] = 0.005

    evidence: List[Dict[str, Any]] = []

    # 1. Symptom tags
    sym_lookup = {s["id"]: s for s in cfg["symptoms"]}
    for sid in symptoms or []:
        s = sym_lookup.get(sid)
        if s:
            _apply_multipliers(scores, s["weights"])
            top_b = sorted(s["weights"].items(), key=lambda kv: -kv[1])[:2]
            evidence.append({
                "source": "symptom",
                "severity": "info",
                "title": f"Symptom: {s['label']}",
                "detail": "Weighted against acoustic & mechanical failure profiles.",
                "boosts": [k for k, v in top_b if v > 1.2],
            })

    # 2. Acoustic DSP findings
    deltas = _evaluate_acoustic_evidence(family, tests or {}, scores, evidence)

    # 3. Free-text clues
    _extract_text_clues(family, notes, scores, evidence)

    # 4. Adaptive follow-up question answers
    q_lookup = {q["id"]: q for q in cfg["questions"]}
    answered_log: List[Dict[str, str]] = []
    for qid, oid in (answers or {}).items():
        q = q_lookup.get(qid)
        if not q:
            continue
        opt = next((o for o in q["options"] if o["id"] == oid), None)
        if not opt:
            continue
        answered_log.append({"question_id": qid, "prompt": q["prompt"], "answer": opt["label"]})
        if opt.get("weights"):
            _apply_multipliers(scores, opt["weights"])
            top_b = [k for k, v in sorted(opt["weights"].items(), key=lambda kv: -kv[1]) if v >= 1.8][:2]
            if top_b:
                evidence.append({
                    "source": "interview",
                    "severity": "info",
                    "title": f"Interview: {opt['label']}",
                    "detail": q["why"],
                    "boosts": top_b,
                })

    # 5. Post-diagnosis real-world outcome feedback loop
    resolved, normalized_feedback, confirmed_cause = _apply_feedback_log(
        family, cfg, feedback_log or [], scores, evidence
    )

    # Drop irrelevant reed hypothesis from display on flute
    if family == "woodwind" and not inst_meta.get("uses_reed", False) and "reed" in scores:
        del scores["reed"]

    posterior = _normalize(scores)
    ranked: List[Dict[str, Any]] = []
    for cid, prob in sorted(posterior.items(), key=lambda kv: -kv[1]):
        meta = cfg["causes"][cid]
        ranked.append({
            "id": cid,
            "label": meta["label"],
            "short": meta["short"],
            "color": meta["color"],
            "probability": round(prob, 4),
            "probability_pct": round(prob * 100.0, 1),
            "summary": meta["summary"],
            "checklist": meta["checklist"],
        })

    # Confidence indicator based on normalized entropy & evidence count
    max_ent = math.log2(max(2, len(posterior)))
    norm_certainty = 1.0 - (_entropy(posterior) / max_ent)
    n_tests = len(tests or {})
    confidence_score = min(
        0.98,
        max(0.18, norm_certainty * 0.72 + min(n_tests, 4) * 0.055 + min(len(answers or {}), 4) * 0.03 + min(len(normalized_feedback), 3) * 0.04),
    )
    if resolved:
        confidence_score = 0.99
        confidence_label = "Confirmed by outcome"
    elif confidence_score >= 0.72:
        confidence_label = "High confidence"
    elif confidence_score >= 0.48:
        confidence_label = "Moderate confidence"
    else:
        confidence_label = "Needs more clues"

    next_question = None if resolved else _select_next_question(cfg, inst_meta["id"], posterior, answers or {})
    tech_summary = _build_tech_summary(
        cfg,
        inst_meta["label"],
        affected_area,
        ranked,
        tests or {},
        evidence,
        symptoms or [],
        answers or {},
        notes,
        normalized_feedback,
        target_notes=parsed_target_notes,
    )

    return {
        "family": family,
        "instrument": inst_meta,
        "target_notes": parsed_target_notes,
        "ranked_causes": ranked,
        "top_cause": ranked[0] if ranked else None,
        "confidence_score": round(confidence_score, 2),
        "confidence_label": confidence_label,
        "resolved": resolved,
        "confirmed_cause": confirmed_cause,
        "feedback_log": normalized_feedback,
        "entropy_bits": round(_entropy(posterior), 2),
        "comparisons": deltas,
        "evidence": evidence,
        "answered_log": answered_log,
        "next_question": next_question,
        "interview_complete": next_question is None,
        "tech_summary": tech_summary,
    }
