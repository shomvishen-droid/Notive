# Notive — AI Acoustic Diagnostic Lab

An interactive web tool that helps **woodwind, brass, strings, piano/keyboard, and percussion** players isolate why certain notes sound wrong, respond sluggishly, squeak, buzz, or play inconsistently—separating **playing technique**, **reed/string/mallet**, **mouthpiece/voicing**, **tuning/setup**, and **mechanical problems**.

## What It Does

1. **Instrument & Symptom Setup** — Pick your instrument family (*Woodwind*, *Brass*, *Strings*, *Piano & Keyboard*, or *Percussion*), choose from **80+ real grouped instruments**, enter your target problem note (with a built-in reference pitch drone), select symptom tags, and add optional free-text notes (scanned for impact, moisture, wear, and fatigue clues).
2. **Standardized Sound Tests** — Record directly from your microphone (with a live oscilloscope and pitch monitor), upload an audio file (`.wav`, `.mp3`, `.m4a`, `.ogg`, `.webm`), or run one of 9 built-in **realistic simulated fault scenarios**.
   - **Woodwind**: Problem Note Long Tone · Clean Reference Note · Dynamic Swell (`pp → f → pp`) · Mouthpiece/Barrel (or Headjoint) Isolation Test
   - **Brass**: Problem Note Long Tone · Open Reference Note · Lip Slur / Dynamic Swell · Mouthpiece Buzz Only
   - **Strings**: Problem Note / String · Clean Reference String · Soft-to-Loud (`pp → f`) Test · Open String Ring Test
   - **Piano & Keyboard**: Single Problem Key · Healthy Neighboring Key · Soft (`pp`) vs. Loud (`ff`) Touch Test · Sustain Pedal Test
   - **Percussion**: Center Strike · Healthy Reference Drum/Bar · Soft Tap (`pp`) · Edge / Off-Center Strike
3. **Adaptive Follow-Up Questions** — A Bayesian diagnostic engine selects the next most informative question using **Shannon entropy / expected information gain**, live-updating likelihood bars as you answer.
4. **Diagnostic Report & Action Plan** — Ranked likely causes, full evidence trail linking DSP metrics and answers, 4 side-by-side acoustic comparison charts (spectrum, amplitude/decay envelope, pitch stability track, harmonic balance), prioritized remediation checklist, and a **copyable / downloadable / printable Repair Tech & Teacher Summary**.

## Quick Start

```powershell
python app.py
```

Then open **http://127.0.0.1:5000** in your browser.

No `ffmpeg` or external API keys are required—audio decoding and acoustic DSP (YIN-style pitch tracking, HNR/breathiness, spectral centroid, odd/even harmonic balance, attack latency, beating/warble, squeak detection, RT60 decay, and buzz-tail ratio) run locally in Python with NumPy and SciPy.

## Project Structure

- `app.py` — Flask API & static server
- `analyzer/audio_dsp.py` — Acoustic feature extraction & problem-vs-reference comparison
- `analyzer/knowledge_base.py` — Domain protocols, hypotheses, questions, clues & checklists
- `analyzer/diagnostic_engine.py` — Bayesian inference, entropy-based question selector & summary builder
- `static/` — Studio-dark web UI (`index.html`, `styles.css`, `js/audio_engine.js`, `js/charts.js`, `js/app.js`)
- `tests/test_diagnostics.py` — End-to-end synthetic audio & API verification suite

## Running Tests

```powershell
python tests/test_diagnostics.py
```
