/**
 * Notive Audio Engine
 * - Live microphone capture directly to 16-bit PCM WAV (zero ffmpeg required)
 * - Real-time oscilloscope + lightweight autocorrelation pitch monitor
 * - Browser audio file decoding (MP3/M4A/OGG/WebM/WAV) -> clean mono PCM WAV
 * - Reference pitch drone tone generator
 * - Physics-informed synthetic fault scenarios for instant end-to-end testing
 */

window.NotiveAudio = (() => {
  const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const NOTE_BASE_SEMITONE = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };
  const NOTE_RE = /^([A-Ga-g])([#bB♭♯]?)([0-8])$/;
  const NOTE_SPLIT_RE = /[,;/\s]+/;
  const MIN_MIDI = 12;  // C0 (~16.35 Hz)
  const MAX_MIDI = 119; // B8 (~7902.13 Hz)

  let activeCtx = null;
  let droneOsc = null;
  let droneGain = null;
  let droneSub = null;
  let activeDroneNote = null;
  let recState = null;

  function ensureContext() {
    if (!activeCtx || activeCtx.state === "closed") {
      const AC = window.AudioContext || window.webkitAudioContext;
      activeCtx = new AC();
    }
    if (activeCtx.state === "suspended") {
      activeCtx.resume();
    }
    return activeCtx;
  }

  /** Strictly parse scientific pitch notation (e.g., "C5", "Bb3", "F#4"). Returns null if invalid. */
  function parseNote(note) {
    if (!note) return null;
    const match = String(note).trim().match(NOTE_RE);
    if (!match) return null;
    const letter = match[1].toUpperCase();
    const accRaw = match[2];
    const oct = parseInt(match[3], 10);
    let accDisp = "";
    let accSemi = 0;
    if (accRaw === "#" || accRaw === "♯") {
      accDisp = "#";
      accSemi = 1;
    } else if (accRaw === "b" || accRaw === "B" || accRaw === "♭") {
      accDisp = "b";
      accSemi = -1;
    }
    const midi = (oct + 1) * 12 + NOTE_BASE_SEMITONE[letter] + accSemi;
    if (midi < MIN_MIDI || midi > MAX_MIDI) return null;
    return {
      note: `${letter}${accDisp}${oct}`,
      midi,
      freq: 440 * Math.pow(2, (midi - 69) / 12),
    };
  }

  /** Parse one or more comma/space-separated notes into { valid, invalid }. */
  function parseNoteList(raw) {
    const tokens = String(raw || "")
      .trim()
      .split(NOTE_SPLIT_RE)
      .filter(Boolean);
    const valid = [];
    const invalid = [];
    const seenValid = new Set();
    const seenInvalid = new Set();
    for (const tok of tokens) {
      const parsed = parseNote(tok);
      if (parsed) {
        if (!seenValid.has(parsed.note)) {
          seenValid.add(parsed.note);
          valid.push(parsed);
        }
      } else {
        const key = tok.toUpperCase();
        if (!seenInvalid.has(key)) {
          seenInvalid.add(key);
          invalid.push(tok);
        }
      }
    }
    return { valid, invalid };
  }

  function noteToFreq(note) {
    const parsed = parseNote(note);
    return parsed ? parsed.freq : null;
  }

  function freqToNote(freq) {
    if (!freq || freq <= 0) return { note: "—", cents: 0 };
    const midiF = 69 + 12 * Math.log2(freq / 440);
    const midi = Math.round(midiF);
    const cents = Math.round((midiF - midi) * 100);
    return {
      note: NOTE_NAMES[((midi % 12) + 12) % 12] + (Math.floor(midi / 12) - 1),
      cents,
    };
  }

  /** Encode mono Float32Array samples into a 16-bit PCM WAV Blob. */
  function encodeWav(samples, sampleRate) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);

    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
    };

    writeStr(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true); // PCM chunk size
    view.setUint16(20, 1, true);  // PCM format
    view.setUint16(22, 1, true);  // Mono
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, samples.length * 2, true);

    let offset = 44;
    for (let i = 0; i < samples.length; i++, offset += 2) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  /** Lightweight real-time autocorrelation pitch detector for live monitor display. */
  function quickPitch(buf, sr) {
    let rms = 0;
    for (let i = 0; i < buf.length; i++) rms += buf[i] * buf[i];
    rms = Math.sqrt(rms / buf.length);
    if (rms < 0.015) return { freq: 0, rms };

    const minLag = Math.floor(sr / 1800);
    const maxLag = Math.min(Math.floor(buf.length / 2), Math.floor(sr / 65));
    let bestLag = -1;
    let bestCorr = 0;
    for (let lag = minLag; lag < maxLag; lag++) {
      let c = 0;
      for (let i = 0; i < buf.length - lag; i += 2) {
        c += buf[i] * buf[i + lag];
      }
      if (c > bestCorr) {
        bestCorr = c;
        bestLag = lag;
      }
    }
    if (bestLag <= 0) return { freq: 0, rms };
    return { freq: sr / bestLag, rms };
  }

  function toggleDrone(note) {
    const parsed = parseNote(note);
    if (!parsed) {
      stopDrone();
      return { playing: false, note: null, invalid: true };
    }
    if (droneOsc && activeDroneNote === parsed.note) {
      stopDrone();
      return { playing: false, note: null, invalid: false };
    }
    // Switching to another note stops the previous drone cleanly first
    if (droneOsc) {
      stopDrone();
    }

    const ctx = ensureContext();
    const freq = parsed.freq;
    droneGain = ctx.createGain();
    droneGain.gain.setValueAtTime(0.001, ctx.currentTime);
    droneGain.gain.exponentialRampToValueAtTime(0.11, ctx.currentTime + 0.12);

    const filter = ctx.createBiquadFilter();
    filter.type = "lowpass";
    filter.frequency.value = Math.max(900, freq * 4.5);

    droneOsc = ctx.createOscillator();
    droneOsc.type = "triangle";
    droneOsc.frequency.value = freq;

    droneSub = ctx.createOscillator();
    droneSub.type = "sine";
    droneSub.frequency.value = freq;

    droneOsc.connect(filter);
    droneSub.connect(filter);
    filter.connect(droneGain);
    droneGain.connect(ctx.destination);

    droneOsc.start();
    droneSub.start();
    activeDroneNote = parsed.note;
    return { playing: true, note: parsed.note, invalid: false };
  }

  function getActiveDroneNote() {
    return droneOsc ? activeDroneNote : null;
  }

  function stopDrone() {
    if (droneOsc && droneGain && activeCtx) {
      const now = activeCtx.currentTime;
      try {
        droneGain.gain.cancelScheduledValues(now);
        droneGain.gain.setValueAtTime(Math.max(0.001, droneGain.gain.value), now);
        droneGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.08);
        const o1 = droneOsc;
        const o2 = droneSub;
        setTimeout(() => {
          try { o1.stop(); o2.stop(); } catch (_) {}
        }, 120);
      } catch (_) {}
    }
    droneOsc = null;
    droneSub = null;
    droneGain = null;
    activeDroneNote = null;
  }

  /** Start live mic recording into a PCM buffer, calling onTick with live waveform & pitch. */
  async function startRecording(durationSec, onTick, onFinish) {
    if (recState) stopRecording(true);
    stopDrone();

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });

    const ctx = ensureContext();
    const sr = ctx.sampleRate;
    const source = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(2048, 1, 1);
    const zeroGain = ctx.createGain();
    zeroGain.gain.value = 0;

    const chunks = [];
    let totalSamples = 0;
    const startTs = performance.now();

    processor.onaudioprocess = (ev) => {
      if (!recState) return;
      const input = ev.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);
      chunks.push(copy);
      totalSamples += copy.length;

      const elapsed = (performance.now() - startTs) / 1000;
      const { freq, rms } = quickPitch(copy, sr);
      const noteInfo = freqToNote(freq);
      if (onTick) {
        onTick({
          samples: copy,
          elapsed,
          durationSec,
          freq,
          rms,
          note: noteInfo.note,
          cents: noteInfo.cents,
        });
      }
      if (elapsed >= durationSec) {
        stopRecording(false);
      }
    };

    source.connect(processor);
    processor.connect(zeroGain);
    zeroGain.connect(ctx.destination);

    recState = { stream, source, processor, zeroGain, chunks, sr, onFinish, stopped: false };
    return { sampleRate: sr };
  }

  function stopRecording(cancel = false) {
    if (!recState || recState.stopped) return;
    const st = recState;
    st.stopped = true;
    recState = null;

    try {
      st.processor.disconnect();
      st.source.disconnect();
      st.zeroGain.disconnect();
      st.stream.getTracks().forEach((t) => t.stop());
    } catch (_) {}

    if (cancel) return;

    let length = 0;
    for (const c of st.chunks) length += c.length;
    const merged = new Float32Array(length);
    let offset = 0;
    for (const c of st.chunks) {
      merged.set(c, offset);
      offset += c.length;
    }

    const blob = encodeWav(merged, st.sr);
    if (st.onFinish) st.onFinish(blob, merged.length / st.sr);
  }

  /** Decode any browser-supported audio file into mono 16-bit PCM WAV. */
  async function decodeFileToWav(file) {
    const arrayBuf = await file.arrayBuffer();
    const ctx = ensureContext();
    const audioBuf = await ctx.decodeAudioData(arrayBuf.slice(0));
    const len = audioBuf.length;
    const ch = audioBuf.numberOfChannels;
    const mono = new Float32Array(len);
    for (let c = 0; c < ch; c++) {
      const data = audioBuf.getChannelData(c);
      for (let i = 0; i < len; i++) mono[i] += data[i] / ch;
    }
    // Downsample to 22050 Hz if very high rate to keep uploads snappy
    const targetSr = audioBuf.sampleRate > 32000 ? 22050 : audioBuf.sampleRate;
    if (targetSr !== audioBuf.sampleRate) {
      const ratio = audioBuf.sampleRate / targetSr;
      const outLen = Math.floor(len / ratio);
      const out = new Float32Array(outLen);
      for (let i = 0; i < outLen; i++) out[i] = mono[Math.floor(i * ratio)];
      return encodeWav(out, targetSr);
    }
    return encodeWav(mono, audioBuf.sampleRate);
  }

  // Deterministic pseudo-noise helper for realistic synthetic demo tones
  function synthTone({
    freq = 440,
    duration = 3.2,
    sr = 22050,
    oddBias = 1.0,
    evenBias = 0.55,
    noiseLevel = 0.02,
    jitterCents = 2.0,
    centsOffset = 0,
    attackSec = 0.035,
    warbleHz = 0,
    warbleDepth = 0,
    squeak = false,
    swell = false,
    percussive = false,
    decaySec = 1.4,
    buzzLevel = 0,
    droopCents = 0,
    beatingHz = 0,
    beatingDepth = 0,
  }) {
    const n = Math.floor(duration * sr);
    const out = new Float32Array(n);
    const fBase = freq * Math.pow(2, centsOffset / 1200);
    let phase = 0;
    let phase2 = 0;

    for (let i = 0; i < n; i++) {
      const t = i / sr;

      // Amplitude envelope
      let env = 1.0;
      if (percussive) {
        env = t < 0.008 ? t / 0.008 : Math.exp(-t / Math.max(0.12, decaySec * 0.35));
      } else if (swell) {
        env = 0.18 + 0.82 * Math.sin(Math.PI * (t / duration));
      } else {
        const rel = 0.12;
        if (t < attackSec) env = t / Math.max(0.005, attackSec);
        else if (t > duration - rel) env = Math.max(0, (duration - t) / rel);
      }

      if (warbleHz > 0) env *= 1 - warbleDepth * (0.5 + 0.5 * Math.sin(2 * Math.PI * warbleHz * t));
      if (beatingHz > 0) env *= 1 - beatingDepth * (0.5 + 0.5 * Math.sin(2 * Math.PI * beatingHz * t));

      // Pitch contour
      let cents = jitterCents * (Math.sin(2 * Math.PI * 3.1 * t) * 0.6 + Math.sin(2 * Math.PI * 7.4 * t) * 0.4);
      if (swell) cents += 14 * Math.sin(Math.PI * (t / duration));
      if (percussive && droopCents > 0) cents += droopCents * Math.exp(-t / 0.11);
      if (squeak && ((t > 0.9 && t < 1.12) || (t > 2.05 && t < 2.2))) {
        cents += 1200; // sudden harmonic squeak chirp
      }

      const fInst = fBase * Math.pow(2, cents / 1200);
      phase += (2 * Math.PI * fInst) / sr;
      phase2 += (2 * Math.PI * (fInst * 1.015)) / sr;

      let sig = 0;
      const nHarm = percussive ? 4 : 8;
      for (let k = 1; k <= nHarm; k++) {
        const harmWeight = k % 2 === 1 ? oddBias / Math.pow(k, 1.15) : evenBias / Math.pow(k, 1.35);
        sig += harmWeight * Math.sin(k * phase);
      }
      if (percussive && beatingHz > 0) {
        sig += 0.35 * Math.sin(phase2);
      }

      // Breath / air-leak noise
      const white = Math.random() * 2 - 1;
      sig += noiseLevel * white * (percussive ? 0.5 : 1.0);

      // Metallic snare / hardware buzz tail above 2.5 kHz
      if (buzzLevel > 0) {
        const buzzCarrier = Math.sin(2 * Math.PI * 3100 * t) * 0.5 + Math.sin(2 * Math.PI * 4400 * t) * 0.5;
        const tailEnv = percussive ? Math.exp(-t / Math.max(0.45, decaySec * 0.55)) : 1.0;
        sig += buzzLevel * (white * 0.65 + buzzCarrier * 0.35) * tailEnv;
      }

      out[i] = sig * env;
    }

    // Normalize peak to 0.85
    let peak = 0;
    for (let i = 0; i < n; i++) peak = Math.max(peak, Math.abs(out[i]));
    if (peak > 1e-6) {
      const g = 0.85 / peak;
      for (let i = 0; i < n; i++) out[i] *= g;
    }
    return encodeWav(out, sr);
  }

  /** Realistic multi-test diagnostic scenarios for instant tryout. */
  const DEMO_SCENARIOS = [
    {
      id: "clarinet_leak",
      label: "Clarinet · Pad Leak (C5)",
      family: "woodwind",
      instrument_id: "clarinet",
      target_note: "C5",
      affected_area: "Crossing the break (B4 / C5)",
      symptoms: ["airy_fuzzy", "slow_response", "wont_speak_soft", "specific_note"],
      notes: "Started after rehearsal travel last week; neighboring notes play easily.",
      tests: {
        long_tone: { freq: 523.25, oddBias: 1.0, evenBias: 0.14, noiseLevel: 0.36, jitterCents: 11, centsOffset: -14, attackSec: 0.14, warbleHz: 6.2, warbleDepth: 0.42 },
        reference_note: { freq: 392.0, oddBias: 1.0, evenBias: 0.14, noiseLevel: 0.03, jitterCents: 2.2, centsOffset: -2, attackSec: 0.035 },
        dynamic_swell: { freq: 523.25, oddBias: 1.0, evenBias: 0.14, noiseLevel: 0.32, jitterCents: 12, centsOffset: -12, swell: true, attackSec: 0.12 },
        isolation_test: { freq: 1480.0, oddBias: 1.0, evenBias: 0.3, noiseLevel: 0.03, jitterCents: 3.0, centsOffset: 0, attackSec: 0.03, duration: 2.5 },
      },
    },
    {
      id: "sax_reed",
      label: "Saxophone · Worn Reed",
      family: "woodwind",
      instrument_id: "saxophone",
      target_note: "A4",
      affected_area: "Middle & upper registers",
      symptoms: ["squeaks", "airy_fuzzy", "flat_sharp"],
      notes: "Been playing on this same reed for about 3 weeks, looks slightly wavy at the tip.",
      tests: {
        long_tone: { freq: 440.0, oddBias: 0.9, evenBias: 0.72, noiseLevel: 0.25, jitterCents: 14, centsOffset: -22, attackSec: 0.06, squeak: true },
        reference_note: { freq: 329.63, oddBias: 0.9, evenBias: 0.72, noiseLevel: 0.22, jitterCents: 10, centsOffset: -16, attackSec: 0.055 },
        dynamic_swell: { freq: 440.0, oddBias: 0.9, evenBias: 0.72, noiseLevel: 0.26, jitterCents: 15, centsOffset: -24, swell: true, squeak: true },
        isolation_test: { freq: 880.0, oddBias: 0.9, evenBias: 0.65, noiseLevel: 0.24, jitterCents: 13, centsOffset: -20, squeak: true, duration: 2.5 },
      },
    },
    {
      id: "trumpet_valve",
      label: "Trumpet · Valve Alignment",
      family: "brass",
      instrument_id: "trumpet",
      target_note: "E4",
      affected_area: "Notes using 1+2 valves",
      symptoms: ["stuffy", "slow_response", "specific_valves"],
      notes: "Open G and C feel effortless, but 1+2 feels choked right after I cleaned my valves.",
      tests: {
        long_tone: { freq: 329.63, oddBias: 0.55, evenBias: 0.2, noiseLevel: 0.24, jitterCents: 11, centsOffset: 10, attackSec: 0.11 },
        reference_note: { freq: 392.0, oddBias: 1.0, evenBias: 0.85, noiseLevel: 0.03, jitterCents: 2.5, centsOffset: -1, attackSec: 0.03 },
        dynamic_swell: { freq: 329.63, oddBias: 0.6, evenBias: 0.22, noiseLevel: 0.22, jitterCents: 12, centsOffset: 11, swell: true },
        isolation_test: { freq: 392.0, oddBias: 0.95, evenBias: 0.65, noiseLevel: 0.06, jitterCents: 5.0, centsOffset: 2, duration: 2.5 },
      },
    },
    {
      id: "timpani_lugs",
      label: "Timpani · Uneven Lug Tension",
      family: "percussion",
      instrument_id: "timpani",
      target_note: "F2",
      affected_area: "29-inch kettle, right side of head",
      symptoms: ["beating", "pitch_droop"],
      notes: "Moved from dry rehearsal room onto a humid stage.",
      tests: {
        long_tone: { freq: 87.31, percussive: true, decaySec: 2.1, beatingHz: 4.5, beatingDepth: 0.58, droopCents: 28, duration: 2.8, oddBias: 1.0, evenBias: 0.35 },
        reference_note: { freq: 116.54, percussive: true, decaySec: 2.2, beatingHz: 0, beatingDepth: 0, droopCents: 4, duration: 2.8, oddBias: 1.0, evenBias: 0.25 },
        dynamic_swell: { freq: 87.31, percussive: true, decaySec: 1.6, beatingHz: 4.2, beatingDepth: 0.45, droopCents: 14, duration: 2.4, oddBias: 1.0, evenBias: 0.3 },
        isolation_test: { freq: 87.31, percussive: true, decaySec: 2.0, beatingHz: 5.1, beatingDepth: 0.68, droopCents: 22, duration: 2.6, oddBias: 1.0, evenBias: 0.5 },
      },
    },
    {
      id: "cello_wolf",
      label: "Cello · Wolf Tone (F#3)",
      family: "strings",
      instrument_id: "cello",
      target_note: "F#3",
      affected_area: "G string, F#3 in 4th position",
      symptoms: ["wolf_beating", "one_string_note"],
      notes: "Stutters and pulses right on F#3 when bowed firmly; open strings ring cleanly.",
      tests: {
        long_tone: { freq: 185.0, oddBias: 1.0, evenBias: 0.65, noiseLevel: 0.14, jitterCents: 9, centsOffset: 2, warbleHz: 5.4, warbleDepth: 0.56, duration: 3.2 },
        reference_note: { freq: 146.83, oddBias: 1.0, evenBias: 0.65, noiseLevel: 0.03, jitterCents: 2.0, centsOffset: 0, duration: 3.2 },
        dynamic_swell: { freq: 185.0, oddBias: 1.0, evenBias: 0.65, noiseLevel: 0.16, jitterCents: 11, swell: true, warbleHz: 5.8, warbleDepth: 0.62, duration: 3.2 },
        isolation_test: { freq: 196.0, oddBias: 1.0, evenBias: 0.65, noiseLevel: 0.03, jitterCents: 2.0, centsOffset: 0, duration: 2.8 },
      },
    },
    {
      id: "guitar_fret_buzz",
      label: "Acoustic Guitar · Fret Buzz",
      family: "strings",
      instrument_id: "acoustic_guitar",
      target_note: "G3",
      affected_area: "5th–7th fret, D & G strings",
      symptoms: ["fret_buzz", "one_string_note"],
      notes: "Buzzes against the frets when plucked firmly after dry winter heating started.",
      tests: {
        long_tone: { freq: 196.0, percussive: true, decaySec: 2.0, buzzLevel: 0.44, oddBias: 1.0, evenBias: 0.55, duration: 3.0 },
        reference_note: { freq: 146.83, percussive: true, decaySec: 2.8, buzzLevel: 0.03, oddBias: 1.0, evenBias: 0.55, duration: 3.0 },
        dynamic_swell: { freq: 196.0, percussive: true, decaySec: 1.8, buzzLevel: 0.54, oddBias: 1.0, evenBias: 0.55, duration: 2.8 },
        isolation_test: { freq: 196.0, percussive: true, decaySec: 3.0, buzzLevel: 0.04, oddBias: 1.0, evenBias: 0.55, duration: 2.8 },
      },
    },
    {
      id: "piano_unison",
      label: "Grand Piano · Unison Out of Tune",
      family: "keyboard",
      instrument_id: "acoustic_piano",
      target_note: "A4",
      affected_area: "A4 key (middle treble)",
      symptoms: ["beating_honky", "one_key"],
      notes: "Hasn't been tuned in over a year; single key waves loudly compared to Ab4 and Bb4.",
      tests: {
        long_tone: { freq: 440.0, percussive: true, decaySec: 3.4, beatingHz: 3.8, beatingDepth: 0.62, oddBias: 1.0, evenBias: 0.48, duration: 3.4 },
        reference_note: { freq: 329.63, percussive: true, decaySec: 3.5, beatingHz: 0, beatingDepth: 0, oddBias: 1.0, evenBias: 0.48, duration: 3.4 },
        dynamic_swell: { freq: 440.0, percussive: true, decaySec: 3.2, beatingHz: 3.8, beatingDepth: 0.58, oddBias: 1.0, evenBias: 0.48, duration: 3.0 },
        isolation_test: { freq: 440.0, percussive: true, decaySec: 4.0, beatingHz: 3.8, beatingDepth: 0.56, oddBias: 1.0, evenBias: 0.48, duration: 3.2 },
      },
    },
    {
      id: "piano_sticky",
      label: "Upright Piano · Sluggish Key",
      family: "keyboard",
      instrument_id: "upright_piano",
      target_note: "C4",
      affected_area: "Middle C (C4)",
      symptoms: ["sticking_slow", "dead_loud_spike", "one_key"],
      notes: "Key feels slightly slow to return and sometimes skips on very soft pp playing.",
      tests: {
        long_tone: { freq: 261.63, percussive: false, attackSec: 0.13, decaySec: 2.0, noiseLevel: 0.05, jitterCents: 2.0, oddBias: 1.0, evenBias: 0.45, duration: 3.0 },
        reference_note: { freq: 392.0, percussive: true, attackSec: 0.015, decaySec: 3.2, noiseLevel: 0.02, oddBias: 1.0, evenBias: 0.45, duration: 3.0 },
        dynamic_swell: { freq: 261.63, percussive: false, attackSec: 0.14, noiseLevel: 0.06, jitterCents: 3.0, swell: true, duration: 2.8 },
        isolation_test: { freq: 261.63, percussive: true, decaySec: 2.9, oddBias: 1.0, evenBias: 0.45, duration: 2.8 },
      },
    },
    {
      id: "snare_buzz",
      label: "Snare · Loose Hardware Buzz",
      family: "percussion",
      instrument_id: "snare",
      target_note: "G3",
      affected_area: "After-ring on center strokes & soft taps",
      symptoms: ["buzz_rattle", "dead_choked"],
      notes: "Hear a metallic rattle ringing after the main hit, even when tapping softly.",
      tests: {
        long_tone: { freq: 196.0, percussive: true, decaySec: 1.0, buzzLevel: 0.52, duration: 2.2, oddBias: 1.0, evenBias: 0.45 },
        reference_note: { freq: 196.0, percussive: true, decaySec: 1.15, buzzLevel: 0.04, duration: 2.2, oddBias: 1.0, evenBias: 0.3 },
        dynamic_swell: { freq: 196.0, percussive: true, decaySec: 0.9, buzzLevel: 0.58, duration: 2.0, oddBias: 1.0, evenBias: 0.4 },
        isolation_test: { freq: 208.0, percussive: true, decaySec: 0.95, buzzLevel: 0.44, duration: 2.0, oddBias: 1.0, evenBias: 0.5 },
      },
    },
  ];

  function generateScenarioWav(scenarioId, testId) {
    const sc = DEMO_SCENARIOS.find((s) => s.id === scenarioId);
    if (!sc || !sc.tests[testId]) return null;
    return synthTone(sc.tests[testId]);
  }

  function generateSingleSynth(family, role, targetNote) {
    const parsedList = parseNoteList(targetNote);
    const firstValid = parsedList.valid[0]?.freq;
    const freq = firstValid || noteToFreq(family === "percussion" ? "F2" : "C5") || 523.25;
    if (family === "percussion") {
      if (role === "problem") return synthTone({ freq, percussive: true, decaySec: 1.8, beatingHz: 4.4, beatingDepth: 0.52, droopCents: 24, buzzLevel: 0.22, duration: 2.6 });
      if (role === "reference") return synthTone({ freq: freq * 1.25, percussive: true, decaySec: 2.1, beatingHz: 0, buzzLevel: 0.02, droopCents: 3, duration: 2.6 });
      if (role === "dynamic") return synthTone({ freq, percussive: true, decaySec: 1.4, buzzLevel: 0.28, duration: 2.2 });
      return synthTone({ freq, percussive: true, decaySec: 1.8, beatingHz: 5.0, beatingDepth: 0.62, droopCents: 18, duration: 2.5 });
    }
    if (family === "strings") {
      if (role === "problem") return synthTone({ freq, percussive: true, decaySec: 2.0, buzzLevel: 0.36, beatingHz: 4.0, beatingDepth: 0.38, oddBias: 1.0, evenBias: 0.55, duration: 2.8 });
      if (role === "reference") return synthTone({ freq: freq * 0.75, percussive: true, decaySec: 2.8, buzzLevel: 0.02, oddBias: 1.0, evenBias: 0.55, duration: 2.8 });
      if (role === "dynamic") return synthTone({ freq, percussive: true, decaySec: 1.8, buzzLevel: 0.44, oddBias: 1.0, evenBias: 0.55, duration: 2.6 });
      return synthTone({ freq, percussive: true, decaySec: 2.9, buzzLevel: 0.03, oddBias: 1.0, evenBias: 0.55, duration: 2.6 });
    }
    if (family === "keyboard") {
      if (role === "problem") return synthTone({ freq, percussive: true, decaySec: 3.2, beatingHz: 3.6, beatingDepth: 0.58, oddBias: 1.0, evenBias: 0.48, duration: 3.2 });
      if (role === "reference") return synthTone({ freq: freq * 0.75, percussive: true, decaySec: 3.4, beatingHz: 0, oddBias: 1.0, evenBias: 0.48, duration: 3.2 });
      if (role === "dynamic") return synthTone({ freq, percussive: true, decaySec: 2.8, beatingHz: 3.6, beatingDepth: 0.52, oddBias: 1.0, evenBias: 0.48, duration: 2.8 });
      return synthTone({ freq, percussive: true, decaySec: 3.9, beatingHz: 3.4, beatingDepth: 0.5, oddBias: 1.0, evenBias: 0.48, duration: 3.0 });
    }
    if (role === "problem") return synthTone({ freq, oddBias: 1.0, evenBias: 0.35, noiseLevel: 0.26, jitterCents: 12, centsOffset: -16, attackSec: 0.12, warbleHz: 5.5, warbleDepth: 0.32 });
    if (role === "reference") return synthTone({ freq: freq * 0.89, oddBias: 1.0, evenBias: 0.35, noiseLevel: 0.03, jitterCents: 2.2, centsOffset: -1, attackSec: 0.03 });
    if (role === "dynamic") return synthTone({ freq, oddBias: 1.0, evenBias: 0.35, noiseLevel: 0.24, jitterCents: 11, centsOffset: -14, swell: true });
    return synthTone({ freq: freq * 1.5, oddBias: 1.0, evenBias: 0.4, noiseLevel: 0.04, jitterCents: 3, duration: 2.4 });
  }

  return {
    DEMO_SCENARIOS,
    parseNote,
    parseNoteList,
    noteToFreq,
    freqToNote,
    toggleDrone,
    getActiveDroneNote,
    stopDrone,
    startRecording,
    stopRecording,
    decodeFileToWav,
    generateScenarioWav,
    generateSingleSynth,
  };
})();
