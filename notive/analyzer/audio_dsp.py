"""Acoustic DSP feature extraction for woodwind, brass, and percussion tests.

Uses NumPy and SciPy to extract musically meaningful diagnostic metrics directly
from PCM WAV audio without requiring external binaries such as ffmpeg.
"""

from __future__ import annotations

import io
import math
import re
import wave
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy import signal

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
NOTE_BASE_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NOTE_ALIASES = {
    "DB": "C#",
    "EB": "D#",
    "GB": "F#",
    "AB": "G#",
    "BB": "A#",
}
_NOTE_RE = re.compile(r"^([A-Ga-g])([#bB♭♯]?)([0-8])$")
_NOTE_SPLIT_RE = re.compile(r"[,;/\s]+")
MIN_MIDI = 12   # C0 (~16.35 Hz)
MAX_MIDI = 119  # B8 (~7902.13 Hz)


def parse_note(note: Optional[str], a4: float = 440.0) -> Optional[Tuple[str, float, int]]:
    """Strictly parse scientific pitch notation (e.g., 'Bb3', 'C#5', 'A4').

    Returns (canonical_note, freq_hz, midi) or None if invalid/out of range.
    """
    if not note:
        return None
    raw = str(note).strip()
    m = _NOTE_RE.match(raw)
    if not m:
        return None

    letter = m.group(1).upper()
    acc_raw = m.group(2)
    octave = int(m.group(3))

    if acc_raw in ("#", "♯"):
        acc_disp = "#"
        acc_semi = 1
    elif acc_raw in ("b", "B", "♭"):
        acc_disp = "b"
        acc_semi = -1
    else:
        acc_disp = ""
        acc_semi = 0

    midi = (octave + 1) * 12 + NOTE_BASE_SEMITONE[letter] + acc_semi
    if midi < MIN_MIDI or midi > MAX_MIDI:
        return None

    freq = float(a4 * (2.0 ** ((midi - 69) / 12.0)))
    return f"{letter}{acc_disp}{octave}", freq, midi


def parse_target_notes(raw: Any) -> Tuple[List[str], List[str]]:
    """Parse single/multiple target notes from a string or list.

    Returns (valid_canonical_notes, invalid_tokens), preserving order and deduping.
    """
    if raw is None:
        return [], []
    if isinstance(raw, (list, tuple)):
        tokens: List[str] = []
        for item in raw:
            if item is not None:
                tokens.extend(t for t in _NOTE_SPLIT_RE.split(str(item).strip()) if t)
    else:
        tokens = [t for t in _NOTE_SPLIT_RE.split(str(raw).strip()) if t]

    valid: List[str] = []
    invalid: List[str] = []
    seen_valid = set()
    seen_invalid = set()
    for tok in tokens:
        parsed = parse_note(tok)
        if parsed:
            canon = parsed[0]
            if canon not in seen_valid:
                seen_valid.add(canon)
                valid.append(canon)
        else:
            key = tok.upper()
            if key not in seen_invalid:
                seen_invalid.add(key)
                invalid.append(tok)
    return valid, invalid


def note_name_to_freq(note: Optional[str], a4: float = 440.0) -> Optional[float]:
    """Convert scientific pitch notation (e.g., 'Bb3', 'C#5', 'A4') to Hz."""
    parsed = parse_note(note, a4=a4)
    return parsed[1] if parsed else None


def freq_to_note_info(freq: float, a4: float = 440.0) -> Tuple[str, float, float]:
    """Return (note_name, exact_note_freq, cents_offset) for a frequency in Hz."""
    if freq <= 0 or not np.isfinite(freq):
        return "—", 0.0, 0.0
    midi_float = 69.0 + 12.0 * math.log2(freq / a4)
    midi_round = int(round(midi_float))
    cents = (midi_float - midi_round) * 100.0
    name = NOTE_NAMES[midi_round % 12]
    octave = (midi_round // 12) - 1
    ref_freq = a4 * (2.0 ** ((midi_round - 69) / 12.0))
    return f"{name}{octave}", float(ref_freq), float(cents)


def decode_wav_bytes(wav_bytes: bytes) -> Tuple[np.ndarray, int]:
    """Decode PCM WAV bytes (8/16/24/32-bit int) into mono float32 in [-1, 1]."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if n_frames == 0:
        return np.zeros(0, dtype=np.float32), sample_rate

    if sample_width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sample_width == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sample_width == 3:
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        signed = (
            arr[:, 0].astype(np.int32)
            | (arr[:, 1].astype(np.int32) << 8)
            | (arr[:, 2].astype(np.int32) << 16)
        )
        signed = np.where(signed & 0x800000, signed - 0x1000000, signed)
        data = signed.astype(np.float32) / 8388608.0
    elif sample_width == 4:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sample_width * 8}-bit")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    return data.astype(np.float32), int(sample_rate)


def _trim_silence(y: np.ndarray, sr: int, threshold_db: float = -42.0) -> Tuple[np.ndarray, int]:
    """Trim leading and trailing silence while retaining a small onset buffer."""
    if len(y) == 0:
        return y, 0
    peak = float(np.max(np.abs(y)))
    if peak < 1e-5:
        return y, 0

    norm = y / peak
    win = max(64, int(0.01 * sr))
    env = np.sqrt(np.convolve(norm ** 2, np.ones(win) / win, mode="same"))
    thresh = 10.0 ** (threshold_db / 20.0)
    active = np.where(env > thresh)[0]
    if len(active) == 0:
        return y, 0

    pad_pre = int(0.03 * sr)
    pad_post = int(0.05 * sr)
    start = max(0, int(active[0]) - pad_pre)
    end = min(len(y), int(active[-1]) + pad_post)
    return y[start:end], start


def _yin_frame_pitch(frame: np.ndarray, sr: int, fmin: float = 55.0, fmax: float = 2100.0) -> Tuple[float, float]:
    """Estimate (f0_hz, confidence) for one frame using a simplified YIN CMND."""
    n = len(frame)
    frame = frame - np.mean(frame)
    energy = float(np.dot(frame, frame))
    if energy < 1e-7:
        return 0.0, 0.0

    min_lag = max(2, int(sr / fmax))
    max_lag = min(n // 2, int(sr / fmin))
    if max_lag <= min_lag + 2:
        return 0.0, 0.0

    # Fast FFT autocorrelation to compute YIN difference function d(tau)
    size = 1 << (n * 2 - 1).bit_length()
    spec = np.fft.rfft(frame, n=size)
    ac = np.fft.irfft(spec * np.conj(spec), n=size)[:max_lag + 2]

    sq = frame ** 2
    cs = np.concatenate(([0.0], np.cumsum(sq)))
    win_len = n - max_lag - 1
    if win_len <= 8:
        return 0.0, 0.0

    # d(tau) using prefix energies for stability across lags
    tau_arr = np.arange(max_lag + 1)
    # Approximate stationary energy term cleanly via windowing
    energy_0 = cs[win_len]
    energy_tau = cs[tau_arr + win_len] - cs[tau_arr]
    # Recompute exact dot product for truncated window length
    ac_trunc = ac[:max_lag + 1] * (win_len / float(n))
    d = np.maximum(0.0, energy_0 + energy_tau - 2.0 * ac_trunc)
    d[0] = 0.0

    cmnd = np.ones_like(d)
    running = np.cumsum(d[1:])
    nonzero = running > 1e-12
    cmnd[1:][nonzero] = d[1:][nonzero] * np.arange(1, max_lag + 1)[nonzero] / running[nonzero]

    search = cmnd[min_lag:max_lag]
    if len(search) == 0:
        return 0.0, 0.0

    # Pick first local minimum below threshold (prevents octave-down errors)
    threshold = 0.16
    below = np.where(search < threshold)[0]
    if len(below) > 0:
        idx = int(below[0])
        while idx + 1 < len(search) and search[idx + 1] < search[idx]:
            idx += 1
    else:
        idx = int(np.argmin(search))

    lag = min_lag + idx
    val = float(cmnd[lag])
    conf = max(0.0, min(1.0, 1.0 - val))

    # Parabolic interpolation around minimum for sub-sample precision
    if 0 < lag < len(cmnd) - 1:
        y0, y1, y2 = float(cmnd[lag - 1]), float(cmnd[lag]), float(cmnd[lag + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-9:
            delta = 0.5 * (y0 - y2) / denom
            delta = max(-0.5, min(0.5, delta))
            lag_refined = lag + delta
        else:
            lag_refined = float(lag)
    else:
        lag_refined = float(lag)

    freq = float(sr) / max(lag_refined, 1e-6)
    if freq < fmin or freq > fmax:
        return 0.0, 0.0
    return freq, conf


def _downsample_array(arr: np.ndarray, target_len: int) -> List[float]:
    if len(arr) == 0:
        return [0.0] * target_len
    if len(arr) <= target_len:
        x_old = np.linspace(0, 1, len(arr))
        x_new = np.linspace(0, 1, target_len)
        return [round(float(v), 4) for v in np.interp(x_new, x_old, arr)]
    bins = np.array_split(arr, target_len)
    return [round(float(np.mean(b)), 4) for b in bins]


def _downsample_abs_peak(arr: np.ndarray, target_len: int) -> List[float]:
    if len(arr) == 0:
        return [0.0] * target_len
    bins = np.array_split(arr, target_len)
    return [round(float(np.max(np.abs(b))), 4) for b in bins]


def analyze_audio_bytes(
    wav_bytes: bytes,
    family: str = "woodwind",
    target_note: Optional[str] = None,
    test_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run full acoustic analysis on a WAV recording."""
    y_raw, sr = decode_wav_bytes(wav_bytes)
    if len(y_raw) == 0:
        raise ValueError("Audio file is empty.")

    # High-pass filter at 35 Hz to remove DC offset & mic rumble
    sos = signal.butter(2, 35.0 / (sr / 2.0), btype="highpass", output="sos")
    y_hp = signal.sosfiltfilt(sos, y_raw).astype(np.float32) if len(y_raw) > 32 else y_raw

    raw_peak = float(np.max(np.abs(y_hp)))
    raw_rms = float(np.sqrt(np.mean(y_hp ** 2)))
    if raw_peak < 1e-4:
        raise ValueError("Recording appears silent. Check your microphone input level and try again.")

    y, _ = _trim_silence(y_hp, sr)
    duration_sec = float(len(y) / sr)
    if duration_sec < 0.08:
        raise ValueError("Recording is too short (< 80 ms of audible sound).")

    peak = float(np.max(np.abs(y)))
    y_norm = y / peak
    rms = float(np.sqrt(np.mean(y_norm ** 2)))
    peak_db = float(20.0 * math.log10(max(raw_peak, 1e-6)))
    rms_db = float(20.0 * math.log10(max(raw_rms, 1e-6)))
    crest_db = float(20.0 * math.log10(max(1.0 / max(rms, 1e-6), 1e-6)))

    # Amplitude envelope (10 ms hop)
    hop_env = max(32, int(0.01 * sr))
    win_env = max(64, int(0.025 * sr))
    n_env_frames = max(1, (len(y_norm) - win_env) // hop_env + 1)
    env_rms = np.array([
        float(np.sqrt(np.mean(y_norm[i * hop_env : i * hop_env + win_env] ** 2)))
        for i in range(n_env_frames)
    ], dtype=np.float32)
    env_peak = float(np.max(env_rms)) if len(env_rms) else 1.0
    env_norm = env_rms / max(env_peak, 1e-6)

    # Attack transient time (10% -> 90% of peak envelope before peak)
    peak_idx = int(np.argmax(env_norm))
    pre = env_norm[: peak_idx + 1]
    idx_10 = int(np.where(pre >= 0.12)[0][0]) if np.any(pre >= 0.12) else 0
    idx_90 = int(np.where(pre >= 0.88)[0][0]) if np.any(pre >= 0.88) else peak_idx
    attack_ms = float(max(0, idx_90 - idx_10) * (hop_env / sr) * 1000.0)

    # Sustain region selection (different for wind/bowed vs. percussive/decaying)
    is_perc = family == "percussion"
    is_decay_family = family in ("percussion", "strings", "keyboard")
    if is_perc:
        sustain_start = int(min(len(y_norm) * 0.25, max(0, peak_idx * hop_env + int(0.02 * sr))))
        sustain_end = min(len(y_norm), sustain_start + int(min(1.6, duration_sec * 0.7) * sr))
    else:
        sustain_start = int(len(y_norm) * 0.12)
        sustain_end = int(len(y_norm) * 0.90)
    y_sus = y_norm[sustain_start:sustain_end]
    if len(y_sus) < min(len(y_norm), 1024):
        y_sus = y_norm

    # Pitch tracking across frames
    if family in ("strings", "keyboard"):
        fmin, fmax = 32.0, 2600.0
        frame_len = min(len(y_norm), max(1600, int(0.072 * sr)))
    elif family in ("brass", "percussion"):
        fmin, fmax = 50.0, 1400.0
        frame_len = min(len(y_norm), max(1024, int(0.046 * sr)))
    else:
        fmin, fmax = 110.0, 2200.0
        frame_len = min(len(y_norm), max(1024, int(0.046 * sr)))
    hop = max(256, int(0.015 * sr))

    freqs: List[float] = []
    confs: List[float] = []
    frame_times: List[float] = []
    frame_rms_list: List[float] = []

    for start in range(0, max(1, len(y_norm) - frame_len + 1), hop):
        fr = y_norm[start : start + frame_len]
        fr_rms = float(np.sqrt(np.mean(fr ** 2)))
        if fr_rms < 0.08 * env_peak:
            continue
        f0, conf = _yin_frame_pitch(fr, sr, fmin=fmin, fmax=fmax)
        freqs.append(f0)
        confs.append(conf)
        frame_times.append(float((start + frame_len * 0.5) / sr))
        frame_rms_list.append(fr_rms)

    freqs_arr = np.array(freqs, dtype=np.float32)
    confs_arr = np.array(confs, dtype=np.float32)
    voiced_mask = (freqs_arr > 0) & (confs_arr >= 0.45)
    voiced_freqs = freqs_arr[voiced_mask]

    if len(voiced_freqs) >= 3:
        median_f0 = float(np.median(voiced_freqs))
        voicing_ratio = float(np.mean(voiced_mask))
        mean_conf = float(np.mean(confs_arr[voiced_mask]))
    elif len(freqs_arr[freqs_arr > 0]) > 0:
        pos = freqs_arr[freqs_arr > 0]
        median_f0 = float(np.median(pos))
        voicing_ratio = float(len(pos) / max(1, len(freqs_arr)))
        mean_conf = float(np.mean(confs_arr[freqs_arr > 0]))
    else:
        median_f0 = 0.0
        voicing_ratio = 0.0
        mean_conf = 0.0

    # Nearest note & target cents deviation (supports multiple comma/space-separated targets)
    detected_note, nearest_freq, nearest_cents = freq_to_note_info(median_f0)
    valid_targets, _ = parse_target_notes(target_note)
    resolved_target_note: Optional[str] = None
    target_freq: Optional[float] = None

    if valid_targets and median_f0 > 0:
        candidates = []
        for tn in valid_targets:
            tf = note_name_to_freq(tn)
            if tf:
                cents_diff = 1200.0 * math.log2(median_f0 / tf)
                candidates.append((abs(cents_diff), cents_diff, tn, tf))
        if candidates:
            candidates.sort(key=lambda c: c[0])
            _, best_cents, best_note, best_freq = candidates[0]
            resolved_target_note = best_note
            target_freq = best_freq
            # Handle octave mismatch gracefully if user played an octave off
            if abs(best_cents) > 650:
                cents_offset = nearest_cents
            else:
                cents_offset = best_cents
        else:
            cents_offset = nearest_cents
    else:
        if len(valid_targets) == 1:
            resolved_target_note = valid_targets[0]
        cents_offset = nearest_cents

    # Pitch track in cents relative to median_f0
    if median_f0 > 0 and len(voiced_freqs) >= 3:
        cents_track_voiced = 1200.0 * np.log2(np.maximum(voiced_freqs, 1.0) / median_f0)
        # Clip extreme squeak outliers for jitter metric, count them separately
        squeak_frames = np.sum(cents_track_voiced > 450.0)
        squeak_detected = bool(squeak_frames >= 2)
        squeak_ratio = float(squeak_frames / max(1, len(cents_track_voiced)))

        stable_cents = cents_track_voiced[np.abs(cents_track_voiced) < 220.0]
        if len(stable_cents) >= 3:
            pitch_stability_cents = float(np.std(stable_cents))
            third = max(1, len(stable_cents) // 3)
            pitch_drift_cents = float(np.median(stable_cents[-third:]) - np.median(stable_cents[:third]))
            # Pitch droop during initial attack (useful for timpani / brass)
            head_n = max(1, len(stable_cents) // 5)
            pitch_droop_cents = float(np.median(stable_cents[:head_n]) - np.median(stable_cents[head_n:]))
        else:
            pitch_stability_cents = float(np.std(cents_track_voiced))
            pitch_drift_cents = 0.0
            pitch_droop_cents = 0.0

        pitch_track_all = []
        for f0, conf in zip(freqs_arr, confs_arr):
            if f0 > 0 and conf >= 0.35:
                c = 1200.0 * math.log2(f0 / median_f0)
                pitch_track_all.append(float(max(-120.0, min(120.0, c))))
            else:
                pitch_track_all.append(0.0)
    else:
        squeak_detected = False
        squeak_ratio = 0.0
        pitch_stability_cents = 0.0
        pitch_drift_cents = 0.0
        pitch_droop_cents = 0.0
        pitch_track_all = [0.0] * 32

    # High-resolution FFT spectrum over sustain section
    n_fft = 1
    target_fft = min(16384, max(2048, len(y_sus)))
    while n_fft < target_fft:
        n_fft <<= 1
    n_fft = min(n_fft, 16384)
    if len(y_sus) < n_fft:
        win = np.hanning(len(y_sus))
        mag = np.abs(np.fft.rfft(y_sus * win, n=n_fft))
    else:
        win = np.hanning(n_fft)
        # Welch-like averaged magnitude across overlapping chunks
        step = n_fft // 2
        chunks = [
            np.abs(np.fft.rfft(y_sus[i : i + n_fft] * win, n=n_fft))
            for i in range(0, len(y_sus) - n_fft + 1, step)
        ]
        mag = np.mean(chunks, axis=0)

    mag_freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    power = np.maximum(mag ** 2, 1e-18)

    # Spectral centroid, rolloff, and flatness
    nyq_mask = (mag_freqs >= 40.0) & (mag_freqs <= 8000.0)
    f_band = mag_freqs[nyq_mask]
    m_band = mag[nyq_mask]
    p_band = power[nyq_mask]

    mag_sum = float(np.sum(m_band)) + 1e-12
    spectral_centroid_hz = float(np.sum(f_band * m_band) / mag_sum)
    spectral_centroid_ratio = float(spectral_centroid_hz / median_f0) if median_f0 > 0 else 0.0

    cumsum_p = np.cumsum(p_band)
    rolloff_idx = int(np.searchsorted(cumsum_p, 0.85 * cumsum_p[-1])) if len(cumsum_p) else 0
    spectral_rolloff_hz = float(f_band[min(rolloff_idx, len(f_band) - 1)]) if len(f_band) else 0.0

    geo_mean = float(np.exp(np.mean(np.log(p_band))))
    arith_mean = float(np.mean(p_band)) + 1e-18
    spectral_flatness = float(min(1.0, geo_mean / arith_mean))

    # Harmonic-to-Noise Ratio (HNR) & Odd/Even harmonic balance
    odd_even_ratio = 1.0
    harmonic_energies: List[float] = []
    if median_f0 >= 50.0 and not (is_perc and voicing_ratio < 0.25):
        max_harm = min(14, int(min(7000.0, sr * 0.45) / median_f0))
        bw_hz = max(12.0, median_f0 * 0.045)
        harmonic_mask = np.zeros_like(mag_freqs, dtype=bool)
        for k in range(1, max_harm + 1):
            center = k * median_f0
            in_bin = np.abs(mag_freqs - center) <= bw_hz
            harmonic_mask |= in_bin
            if np.any(in_bin):
                harmonic_energies.append(float(np.sum(power[in_bin])))
            else:
                harmonic_energies.append(0.0)

        eval_mask = (mag_freqs >= max(50.0, median_f0 * 0.6)) & (mag_freqs <= min(6500.0, sr * 0.45))
        h_energy = float(np.sum(power[eval_mask & harmonic_mask]))
        n_energy = float(np.sum(power[eval_mask & (~harmonic_mask)]))
        hnr_db = float(10.0 * math.log10(max(h_energy, 1e-15) / max(n_energy, 1e-15)))
        hnr_db = max(-15.0, min(42.0, hnr_db))

        odd_e = sum(harmonic_energies[i] for i in range(len(harmonic_energies)) if (i + 1) % 2 == 1)
        even_e = sum(harmonic_energies[i] for i in range(len(harmonic_energies)) if (i + 1) % 2 == 0)
        odd_even_ratio = float(odd_e / max(even_e, 1e-12)) if even_e > 0 else 10.0
    else:
        hnr_db = 0.0

    # High-frequency buzz / rattle / air hiss ratio (above 2200 Hz)
    hf_mask = (mag_freqs >= 2200.0) & (mag_freqs <= 8000.0)
    tot_mask = (mag_freqs >= 50.0) & (mag_freqs <= 8000.0)
    hf_noise_ratio = float(np.sum(power[hf_mask]) / max(np.sum(power[tot_mask]), 1e-15))

    # High-frequency chirp / squeak spikes in upper band (> 2400 Hz)
    if len(y_norm) > 2048:
        f_stft, t_stft, Zxx = signal.stft(y_norm, fs=sr, nperseg=1024, noverlap=768)
        mag_stft = np.abs(Zxx)
        hi_band = (f_stft >= 2200.0) & (f_stft <= 6500.0)
        lo_band = (f_stft >= 120.0) & (f_stft <= 1800.0)
        hi_e = np.sum(mag_stft[hi_band, :] ** 2, axis=0)
        lo_e = np.sum(mag_stft[lo_band, :] ** 2, axis=0) + 1e-12
        hi_ratio = hi_e / lo_e
        med_hi = float(np.median(hi_ratio))
        spike_frames = int(np.sum(hi_ratio > max(0.35, med_hi * 6.0)))
        if spike_frames >= 2 and not is_perc:
            squeak_detected = True
            squeak_ratio = max(squeak_ratio, float(spike_frames / max(1, len(hi_ratio))))

    # Amplitude modulation / beating / warble (2 Hz – 22 Hz envelope spectrum)
    env_rate = float(sr / hop_env)
    env_centered = env_norm - np.mean(env_norm)
    beating_strength = 0.0
    beating_freq_hz = 0.0
    if len(env_centered) >= 16:
        # Analyze active region only
        active_env = env_norm[env_norm > 0.15]
        if len(active_env) >= 16:
            detrended = signal.detrend(active_env)
            e_win = np.hanning(len(detrended))
            e_spec = np.abs(np.fft.rfft(detrended * e_win, n=max(256, len(detrended))))
            e_freqs = np.fft.rfftfreq(max(256, len(detrended)), 1.0 / env_rate)
            mod_mask = (e_freqs >= 1.8) & (e_freqs <= 22.0)
            if np.any(mod_mask):
                sub_spec = e_spec[mod_mask]
                sub_freqs = e_freqs[mod_mask]
                peak_mod_idx = int(np.argmax(sub_spec))
                beating_freq_hz = float(sub_freqs[peak_mod_idx])
                denom = float(np.mean(active_env) * len(active_env) * 0.25) + 1e-6
                beating_strength = float(min(1.0, sub_spec[peak_mod_idx] / denom))

    # Decay time (RT60 extrapolated from post-peak slope, ideal for percussion)
    decay_rt60_sec = 0.0
    buzz_tail_ratio = 0.0
    post_env = env_norm[peak_idx:]
    if len(post_env) >= 10:
        t_post = np.arange(len(post_env)) * (hop_env / sr)
        db_post = 20.0 * np.log10(np.maximum(post_env, 1e-4))
        fit_mask = (db_post <= -3.0) & (db_post >= -32.0)
        if np.sum(fit_mask) >= 6:
            slope, _ = np.polyfit(t_post[fit_mask], db_post[fit_mask], 1)
            if slope < -0.5:
                decay_rt60_sec = float(min(12.0, -60.0 / slope))
        elif is_decay_family and len(post_env) >= 6:
            slope, _ = np.polyfit(t_post, db_post, 1)
            if slope < -0.5:
                decay_rt60_sec = float(min(12.0, -60.0 / slope))

    if is_decay_family and len(y_norm) > int(0.25 * sr):
        tail_start = min(len(y_norm) - 512, peak_idx * hop_env + int(0.18 * sr))
        tail = y_norm[max(0, tail_start):]
        if len(tail) > 512:
            t_mag = np.abs(np.fft.rfft(tail * np.hanning(len(tail))))
            t_freq = np.fft.rfftfreq(len(tail), 1.0 / sr)
            t_pow = t_mag ** 2
            hi_t = np.sum(t_pow[(t_freq >= 2000.0) & (t_freq <= 8000.0)])
            lo_t = np.sum(t_pow[(t_freq >= 60.0) & (t_freq < 2000.0)]) + 1e-12
            buzz_tail_ratio = float(hi_t / lo_t)

    # Dynamic swell pitch stability (useful for soft-to-loud test)
    dynamic_pitch_range_cents = 0.0
    if len(voiced_freqs) >= 6:
        rms_v = np.array(frame_rms_list)[voiced_mask]
        c_v = 1200.0 * np.log2(voiced_freqs / max(median_f0, 1.0))
        c_clean = np.abs(c_v) < 180.0
        if np.sum(c_clean) >= 6:
            rms_c = rms_v[c_clean]
            c_c = c_v[c_clean]
            lo_q = np.percentile(rms_c, 25)
            hi_q = np.percentile(rms_c, 75)
            if hi_q > lo_q * 1.15:
                dynamic_pitch_range_cents = float(
                    np.median(c_c[rms_c >= hi_q]) - np.median(c_c[rms_c <= lo_q])
                )

    # Build compact log-scaled spectrum (96 bins, 60 Hz – 6000 Hz) in dB relative to peak
    f_edges = np.geomspace(60.0, 6000.0, 97)
    spec_db: List[float] = []
    spec_freqs: List[float] = []
    max_p = float(np.max(power)) + 1e-18
    for i in range(96):
        mask = (mag_freqs >= f_edges[i]) & (mag_freqs < f_edges[i + 1])
        val = float(np.max(power[mask])) if np.any(mask) else float(np.interp(f_edges[i], mag_freqs, power))
        db = 10.0 * math.log10(max(val / max_p, 1e-7))
        spec_db.append(round(max(-68.0, db), 2))
        spec_freqs.append(round(float(math.sqrt(f_edges[i] * f_edges[i + 1])), 1))

    # Build concise acoustic summary flags for the UI
    flags: List[Dict[str, str]] = []
    if family == "strings":
        if abs(cents_offset) >= 16:
            direction = "sharp" if cents_offset > 0 else "flat"
            flags.append({"label": f"{abs(cents_offset):.0f}¢ {direction}", "level": "warn"})
        if beating_strength > 0.36:
            flags.append({"label": f"Wolf / warble {beating_freq_hz:.1f} Hz", "level": "alert"})
        if buzz_tail_ratio > 0.26 or hf_noise_ratio > 0.28:
            flags.append({"label": "Fret / hardware buzz", "level": "alert"})
        if hnr_db < 13.0 and voicing_ratio > 0.35:
            flags.append({"label": "Scratchy / noisy tone", "level": "warn"})
        if pitch_stability_cents > 12.0:
            flags.append({"label": "Unstable pitch", "level": "warn"})
        if not flags:
            flags.append({"label": "Clean & resonant", "level": "good"})
    elif family == "keyboard":
        if abs(cents_offset) >= 15:
            direction = "sharp" if cents_offset > 0 else "flat"
            flags.append({"label": f"{abs(cents_offset):.0f}¢ {direction}", "level": "warn"})
        if beating_strength > 0.34:
            flags.append({"label": f"Unison beating {beating_freq_hz:.1f} Hz", "level": "alert"})
        if buzz_tail_ratio > 0.28:
            flags.append({"label": "Buzz / rattle tail", "level": "alert"})
        if attack_ms > 75.0:
            flags.append({"label": "Sluggish key attack", "level": "warn"})
        if 0 < decay_rt60_sec < 0.65:
            flags.append({"label": "Short / choked sustain", "level": "warn"})
        if not flags:
            flags.append({"label": "Clear & balanced key", "level": "good"})
    elif not is_perc:
        if abs(cents_offset) >= 18:
            direction = "sharp" if cents_offset > 0 else "flat"
            flags.append({"label": f"{abs(cents_offset):.0f}¢ {direction}", "level": "warn"})
        if hnr_db < 14.0 and voicing_ratio > 0.35:
            flags.append({"label": "Airy / noisy tone", "level": "warn"})
        if pitch_stability_cents > 12.0:
            flags.append({"label": "Unstable pitch", "level": "warn"})
        if squeak_detected:
            flags.append({"label": "Squeak / chirp detected", "level": "alert"})
        if attack_ms > 85.0:
            flags.append({"label": "Slow response", "level": "warn"})
        if beating_strength > 0.42:
            flags.append({"label": f"Warble {beating_freq_hz:.1f} Hz", "level": "warn"})
        if not flags:
            flags.append({"label": "Clean & stable", "level": "good"})
    else:
        if beating_strength > 0.36:
            flags.append({"label": f"Head beating {beating_freq_hz:.1f} Hz", "level": "warn"})
        if buzz_tail_ratio > 0.30:
            flags.append({"label": "Buzz / rattle tail", "level": "alert"})
        if 0 < decay_rt60_sec < 0.45:
            flags.append({"label": "Short / choked decay", "level": "warn"})
        if pitch_droop_cents > 16.0:
            flags.append({"label": f"Pitch droop +{pitch_droop_cents:.0f}¢", "level": "warn"})
        if not flags:
            flags.append({"label": "Balanced strike", "level": "good"})

    return {
        "test_id": test_id,
        "duration_sec": round(duration_sec, 2),
        "sample_rate": sr,
        "detected_note": detected_note,
        "target_note": resolved_target_note or detected_note,
        "target_notes": valid_targets,
        "f0_hz": round(median_f0, 2),
        "cents_offset": round(cents_offset, 1),
        "pitch_stability_cents": round(pitch_stability_cents, 1),
        "pitch_drift_cents": round(pitch_drift_cents, 1),
        "pitch_droop_cents": round(pitch_droop_cents, 1),
        "dynamic_pitch_range_cents": round(dynamic_pitch_range_cents, 1),
        "voicing_ratio": round(voicing_ratio, 3),
        "pitch_confidence": round(mean_conf, 3),
        "hnr_db": round(hnr_db, 1),
        "spectral_centroid_hz": round(spectral_centroid_hz, 1),
        "spectral_centroid_ratio": round(spectral_centroid_ratio, 2),
        "spectral_rolloff_hz": round(spectral_rolloff_hz, 1),
        "spectral_flatness": round(spectral_flatness, 4),
        "odd_even_ratio": round(min(odd_even_ratio, 25.0), 2),
        "hf_noise_ratio": round(hf_noise_ratio, 4),
        "attack_ms": round(attack_ms, 1),
        "beating_strength": round(beating_strength, 3),
        "beating_freq_hz": round(beating_freq_hz, 2),
        "decay_rt60_sec": round(decay_rt60_sec, 2),
        "buzz_tail_ratio": round(buzz_tail_ratio, 3),
        "squeak_detected": squeak_detected,
        "squeak_ratio": round(squeak_ratio, 3),
        "peak_db": round(peak_db, 1),
        "rms_db": round(rms_db, 1),
        "crest_db": round(crest_db, 1),
        "flags": flags,
        "charts": {
            "waveform": _downsample_abs_peak(y_norm, 120),
            "envelope": _downsample_array(env_norm, 48),
            "pitch_track_cents": _downsample_array(np.array(pitch_track_all), 48),
            "spectrum_db": spec_db,
            "spectrum_freqs": spec_freqs,
            "harmonics_db": [
                round(max(-60.0, 10.0 * math.log10(max(h / max(harmonic_energies[0] if harmonic_energies else 1e-12, 1e-12), 1e-6))), 1)
                for h in harmonic_energies[:10]
            ],
        },
    }


def compare_tests(problem: Optional[Dict[str, Any]], reference: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute acoustic deltas comparing problem note vs. healthy reference."""
    if not problem or not reference:
        return {}
    return {
        "hnr_delta_db": round(problem["hnr_db"] - reference["hnr_db"], 1),
        "cents_delta": round(abs(problem["cents_offset"]) - abs(reference["cents_offset"]), 1),
        "stability_delta_cents": round(problem["pitch_stability_cents"] - reference["pitch_stability_cents"], 1),
        "attack_delta_ms": round(problem["attack_ms"] - reference["attack_ms"], 1),
        "centroid_ratio_delta": round(problem["spectral_centroid_ratio"] - reference["spectral_centroid_ratio"], 2),
        "flatness_delta": round(problem["spectral_flatness"] - reference["spectral_flatness"], 4),
        "beating_delta": round(problem["beating_strength"] - reference["beating_strength"], 3),
        "decay_delta_sec": round(problem["decay_rt60_sec"] - reference["decay_rt60_sec"], 2),
        "buzz_delta": round(problem["buzz_tail_ratio"] - reference["buzz_tail_ratio"], 3),
        "hf_noise_delta": round(problem["hf_noise_ratio"] - reference["hf_noise_ratio"], 4),
    }
