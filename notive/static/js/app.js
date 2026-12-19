/**
 * Notive — Main SPA Controller
 */

(() => {
  const FAMILY_ICONS = {
    woodwind: "🎵",
    brass: "🎺",
    percussion: "🥁",
  };

  const state = {
    config: null,
    step: 1,
    family: "woodwind",
    instrumentId: "clarinet",
    targetNote: "C5",
    affectedArea: "",
    symptoms: new Set(),
    notes: "",
    tests: {},       // testId -> DSP result object
    audioUrls: {},   // testId -> object URL for playback preview
    answers: {},     // questionId -> optionId
    diagnosis: null,
    setupComplete: false,
    recordingTestId: null,
    playingTestId: null,
    currentAudio: null,
    activeScenarioId: null,
    busyTestId: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  let toastTimer = null;
  function showToast(msg, isError = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast show" + (isError ? " error" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.classList.remove("show");
    }, 3200);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function currentFamily() {
    return state.config.families[state.family];
  }

  function currentInstrument() {
    const fam = currentFamily();
    return fam.instruments.find((i) => i.id === state.instrumentId) || fam.instruments[0];
  }

  async function init() {
    try {
      const res = await fetch("/api/config");
      state.config = await res.json();
    } catch (e) {
      showToast("Could not load backend config. Is Flask running?", true);
      return;
    }

    renderFamilyCards();
    renderInstrumentAndSymptoms();
    renderDemoButtons();
    bindGlobalEvents();
    await refreshDiagnosis();
    goToStep(1);
  }

  function bindGlobalEvents() {
    $("#brandHome").addEventListener("click", () => goToStep(1));
    $("#resetSessionBtn").addEventListener("click", resetSession);
    $("#startOverBtn").addEventListener("click", resetSession);

    $$(".step-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = Number(btn.dataset.step);
        if (!canAccessStep(target)) {
          if (target === 2) {
            showToast("Finish Setup first by clicking \"Continue to Sound Tests\".", true);
          } else if (target >= 3) {
            showToast(
              !state.setupComplete
                ? "Finish Setup and analyze the Problem Note test first."
                : "Record, upload, or simulate the Problem Note test first.",
              true
            );
          }
          return;
        }
        goToStep(target);
      });
    });

    $$("[data-goto]").forEach((btn) => {
      btn.addEventListener("click", () => goToStep(Number(btn.dataset.goto)));
    });

    $("#instrumentSelect").addEventListener("change", (e) => {
      state.instrumentId = e.target.value;
      const inst = currentInstrument();
      state.targetNote = inst.default_note;
      $("#targetNoteInput").value = state.targetNote;
      refreshDiagnosis();
    });

    $("#targetNoteInput").addEventListener("input", (e) => {
      state.targetNote = e.target.value.trim();
    });

    $("#affectedAreaInput").addEventListener("input", (e) => {
      state.affectedArea = e.target.value;
    });

    $("#playerNotesInput").addEventListener("input", (e) => {
      state.notes = e.target.value;
    });

    $("#droneBtn").addEventListener("click", () => {
      const note = $("#targetNoteInput").value.trim() || currentInstrument().default_note || "A4";
      const on = NotiveAudio.toggleDrone(note);
      $("#droneBtn").classList.toggle("playing", on);
      $("#droneBtn").textContent = on ? `■ ${note}` : "♪ Tone";
    });

    $("#toStep2Btn").addEventListener("click", async () => {
      NotiveAudio.stopDrone();
      $("#droneBtn").classList.remove("playing");
      $("#droneBtn").textContent = "♪ Tone";
      state.affectedArea = $("#affectedAreaInput").value.trim();
      state.notes = $("#playerNotesInput").value.trim();
      state.setupComplete = true;
      renderTestsList();
      await refreshDiagnosis();
      goToStep(2);
    });

    $("#toStep3Btn").addEventListener("click", async () => {
      if (!state.tests.long_tone) {
        showToast("Please record, upload, or simulate at least the Problem Note test first.", true);
        return;
      }
      await refreshDiagnosis();
      renderQuestionStep();
      goToStep(3);
    });

    $("#toStep4Btn").addEventListener("click", async () => {
      await refreshDiagnosis();
      renderReportStep();
      goToStep(4);
    });

    $("#clearAnswersBtn").addEventListener("click", async () => {
      state.answers = {};
      await refreshDiagnosis();
      renderQuestionStep();
    });

    $("#copySummaryBtn").addEventListener("click", async () => {
      if (!state.diagnosis) return;
      try {
        await navigator.clipboard.writeText(state.diagnosis.tech_summary);
        showToast("Diagnostic summary copied to clipboard.");
      } catch (_) {
        showToast("Select and copy the summary box manually.", true);
      }
    });

    $("#downloadSummaryBtn").addEventListener("click", () => {
      if (!state.diagnosis) return;
      const blob = new Blob([state.diagnosis.tech_summary], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `notive-diagnosis-${state.instrumentId}.txt`;
      a.click();
      URL.revokeObjectURL(url);
    });

    $("#printReportBtn").addEventListener("click", () => window.print());

    window.addEventListener("resize", () => {
      if (state.step === 4) NotiveCharts.renderAll(state.tests, state.family);
    });
  }

  function stopReplay() {
    if (state.currentAudio) {
      try {
        state.currentAudio.pause();
        state.currentAudio.currentTime = 0;
      } catch (_) {}
      state.currentAudio = null;
    }
    const prevId = state.playingTestId;
    state.playingTestId = null;
    if (prevId) {
      const prevBtn = document.querySelector(`[data-action='play'][data-id='${prevId}']`);
      if (prevBtn) {
        prevBtn.textContent = "▶ Replay";
        prevBtn.classList.remove("playing");
      }
    }
  }

  function toggleReplay(testId) {
    const url = state.audioUrls[testId];
    if (!url) return;
    if (state.playingTestId === testId) {
      stopReplay();
      return;
    }
    // Always stop any currently playing clip before starting another
    stopReplay();
    NotiveAudio.stopDrone();
    $("#droneBtn").classList.remove("playing");
    $("#droneBtn").textContent = "♪ Tone";

    const audio = new Audio(url);
    state.currentAudio = audio;
    state.playingTestId = testId;

    const btn = document.querySelector(`[data-action='play'][data-id='${testId}']`);
    if (btn) {
      btn.textContent = "■ Stop";
      btn.classList.add("playing");
    }

    const onDone = () => {
      if (state.currentAudio === audio) stopReplay();
    };
    audio.addEventListener("ended", onDone);
    audio.addEventListener("error", onDone);
    audio.play().catch(() => {
      onDone();
      showToast("Could not play back that recording.", true);
    });
  }

  function canAccessStep(stepNum) {
    if (stepNum === 1) return true;
    if (stepNum === 2) return state.setupComplete;
    return state.setupComplete && Boolean(state.tests.long_tone);
  }

  function updateStepperUi() {
    $$(".step-pill").forEach((btn) => {
      const s = Number(btn.dataset.step);
      const allowed = canAccessStep(s);
      btn.classList.toggle("active", s === state.step);
      btn.classList.toggle("done", s < state.step && allowed);
      btn.classList.toggle("locked", !allowed);
      btn.setAttribute("aria-disabled", String(!allowed));
      if (!allowed) {
        btn.title = s === 2
          ? "Finish Setup first"
          : "Complete the Problem Note sound test first";
      } else {
        btn.title = "";
      }
    });
  }

  function resetSession() {
    stopReplay();
    NotiveAudio.stopRecording(true);
    NotiveAudio.stopDrone();
    Object.values(state.audioUrls).forEach((u) => URL.revokeObjectURL(u));
    state.tests = {};
    state.audioUrls = {};
    state.answers = {};
    state.symptoms = new Set();
    state.notes = "";
    state.affectedArea = "";
    state.setupComplete = false;
    state.activeScenarioId = null;
    $("#affectedAreaInput").value = "";
    $("#playerNotesInput").value = "";
    renderInstrumentAndSymptoms();
    refreshDiagnosis();
    goToStep(1);
    showToast("Started a new diagnostic session.");
  }

  function goToStep(stepNum) {
    if (stepNum !== 2) stopReplay();
    state.step = stepNum;
    $$(".step-view").forEach((el, idx) => {
      el.classList.toggle("active", idx + 1 === stepNum);
    });
    updateStepperUi();
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (stepNum === 2) {
      renderTestsList();
      renderSidePanel();
    } else if (stepNum === 3) {
      renderQuestionStep();
    } else if (stepNum === 4) {
      renderReportStep();
    }
  }

  // ---------- STEP 1 ----------
  function renderFamilyCards() {
    const container = $("#familyCards");
    container.innerHTML = "";
    Object.values(state.config.families).forEach((fam) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "family-card" + (fam.id === state.family ? " selected" : "");
      btn.innerHTML = `
        <span class="family-check">Selected</span>
        <div class="family-icon">${FAMILY_ICONS[fam.id] || "🎶"}</div>
        <div class="family-title">${escapeHtml(fam.label)}</div>
        <div class="family-sub">${escapeHtml(fam.subtitle)}</div>
      `;
      btn.addEventListener("click", () => {
        if (state.family === fam.id) return;
        stopReplay();
        state.family = fam.id;
        state.instrumentId = fam.instruments[0].id;
        state.targetNote = fam.instruments[0].default_note;
        state.symptoms = new Set();
        state.tests = {};
        state.answers = {};
        state.setupComplete = false;
        state.activeScenarioId = null;
        renderFamilyCards();
        renderInstrumentAndSymptoms();
        updateStepperUi();
        refreshDiagnosis();
      });
      container.appendChild(btn);
    });
  }

  function renderInstrumentAndSymptoms() {
    const fam = currentFamily();
    const sel = $("#instrumentSelect");
    sel.innerHTML = fam.instruments
      .map((i) => `<option value="${i.id}" ${i.id === state.instrumentId ? "selected" : ""}>${escapeHtml(i.label)}</option>`)
      .join("");
    $("#targetNoteInput").value = state.targetNote || currentInstrument().default_note;

    const chips = $("#symptomChips");
    chips.innerHTML = "";
    fam.symptoms.forEach((sym) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip" + (state.symptoms.has(sym.id) ? " selected" : "");
      btn.textContent = sym.label;
      btn.addEventListener("click", () => {
        if (state.symptoms.has(sym.id)) state.symptoms.delete(sym.id);
        else state.symptoms.add(sym.id);
        btn.classList.toggle("selected");
        refreshDiagnosis();
      });
      chips.appendChild(btn);
    });
  }

  function renderDemoButtons() {
    const wrap = $("#demoScenarios");
    wrap.innerHTML = "";
    NotiveAudio.DEMO_SCENARIOS.forEach((sc) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "demo-btn";
      btn.textContent = sc.label;
      btn.addEventListener("click", () => loadDemoScenario(sc));
      wrap.appendChild(btn);
    });
  }

  async function loadDemoScenario(sc) {
    stopReplay();
    state.family = sc.family;
    state.instrumentId = sc.instrument_id;
    state.targetNote = sc.target_note;
    state.affectedArea = sc.affected_area;
    state.symptoms = new Set(sc.symptoms);
    state.notes = sc.notes;
    state.answers = {};
    state.tests = {};
    state.setupComplete = true;
    state.activeScenarioId = sc.id;

    renderFamilyCards();
    renderInstrumentAndSymptoms();
    $("#affectedAreaInput").value = sc.affected_area;
    $("#playerNotesInput").value = sc.notes;
    $("#targetNoteInput").value = sc.target_note;

    renderTestsList();
    goToStep(2);
    showToast(`Synthesizing & analyzing ${sc.label}...`);

    const fam = currentFamily();
    for (const tCfg of fam.tests) {
      const wavBlob = NotiveAudio.generateScenarioWav(sc.id, tCfg.id);
      if (wavBlob) {
        await uploadAndAnalyzeBlob(tCfg.id, wavBlob, tCfg.role === "reference" ? currentInstrument().ref_note : sc.target_note, true);
      }
    }
    await refreshDiagnosis();
    updateStepperUi();
    renderTestsList();
    renderSidePanel();
    showToast(`Loaded "${sc.label}" — click "Analyze & Answer Questions" to narrow it down!`);
  }

  // ---------- STEP 2 ----------
  function renderTestsList() {
    const fam = currentFamily();
    const inst = currentInstrument();
    $("#step2Eyebrow").textContent = `${fam.label} · ${inst.label}`;

    const container = $("#testsContainer");
    container.innerHTML = "";

    fam.tests.forEach((tCfg) => {
      const res = state.tests[tCfg.id];
      const isRec = state.recordingTestId === tCfg.id;
      const isBusy = state.busyTestId === tCfg.id;
      const audioUrl = state.audioUrls[tCfg.id];

      const card = document.createElement("div");
      card.className = "test-card" + (res ? " completed" : "") + (isRec ? " recording" : "");
      card.id = `testCard-${tCfg.id}`;

      const targetNoteForTest =
        tCfg.role === "reference"
          ? inst.ref_note
          : tCfg.role === "isolation"
          ? inst.iso_note
          : state.targetNote || inst.default_note;

      let statusBadge = `<span class="badge badge-indigo">Optional</span>`;
      if (res) statusBadge = `<span class="badge badge-teal">✓ Analyzed</span>`;
      else if (tCfg.role === "problem") statusBadge = `<span class="badge badge-coral">Required</span>`;
      else if (tCfg.role === "reference") statusBadge = `<span class="badge badge-gold">Recommended</span>`;

      card.innerHTML = `
        <div class="test-top">
          <div class="test-title-wrap">
            <span class="test-role-dot role-${tCfg.role}"></span>
            <h3 class="test-title">${escapeHtml(tCfg.title)}</h3>
          </div>
          ${statusBadge}
        </div>
        <p class="test-desc">${escapeHtml(tCfg.instructions)}</p>
        <div class="test-focus">Measures: ${escapeHtml(tCfg.metric_focus)} · Target ~${escapeHtml(targetNoteForTest)} · ${tCfg.duration_sec}s</div>

        <div class="test-controls">
          ${
            isRec
              ? `<button class="btn btn-danger btn-sm" data-action="stop" data-id="${tCfg.id}">■ Stop Recording</button>`
              : `<button class="btn btn-primary btn-sm" data-action="record" data-id="${tCfg.id}" ${state.recordingTestId || isBusy ? "disabled" : ""}>● Record (${tCfg.duration_sec}s)</button>`
          }
          <label class="btn btn-secondary btn-sm ${isBusy ? "disabled" : ""}" style="cursor:pointer;">
            ↑ Upload Audio
            <input type="file" accept="audio/*" hidden data-action="upload" data-id="${tCfg.id}" ${isBusy ? "disabled" : ""} />
          </label>
          <button class="btn btn-ghost btn-sm" data-action="synth" data-id="${tCfg.id}" ${state.recordingTestId || isBusy ? "disabled" : ""}>
            ⚡ Simulate
          </button>
          ${
            audioUrl
              ? `<button class="btn btn-secondary btn-sm ${state.playingTestId === tCfg.id ? "playing" : ""}" data-action="play" data-id="${tCfg.id}">${state.playingTestId === tCfg.id ? "■ Stop" : "▶ Replay"}</button>`
              : ""
          }
          ${isBusy ? `<span class="muted small mono">Analyzing DSP...</span>` : ""}
        </div>

        ${
          isRec
            ? `<div class="live-monitor">
                 <div class="live-monitor-top">
                   <span><span class="rec-dot"></span>Recording <span id="recTimer-${tCfg.id}">0.0</span>s / ${tCfg.duration_sec}s</span>
                   <span id="recPitch-${tCfg.id}">Listening...</span>
                 </div>
                 <canvas class="scope-canvas" id="scope-${tCfg.id}" width="640" height="58"></canvas>
               </div>`
            : ""
        }

        ${res ? renderTestMetricsHtml(res) : ""}
      `;

      container.appendChild(card);
    });

    // Wire events
    container.querySelectorAll("[data-action='record']").forEach((btn) => {
      btn.addEventListener("click", () => startTestRecording(btn.dataset.id));
    });
    container.querySelectorAll("[data-action='stop']").forEach((btn) => {
      btn.addEventListener("click", () => NotiveAudio.stopRecording(false));
    });
    container.querySelectorAll("[data-action='synth']").forEach((btn) => {
      btn.addEventListener("click", () => simulateSingleTest(btn.dataset.id));
    });
    container.querySelectorAll("[data-action='play']").forEach((btn) => {
      btn.addEventListener("click", () => toggleReplay(btn.dataset.id));
    });
    container.querySelectorAll("input[data-action='upload']").forEach((inp) => {
      inp.addEventListener("change", (ev) => {
        const file = ev.target.files?.[0];
        if (file) handleFileUpload(inp.dataset.id, file);
      });
    });
  }

  function renderTestMetricsHtml(r) {
    const isPerc = state.family === "percussion";
    const tiles = isPerc
      ? [
          { l: "Pitch / Fund.", v: `${r.detected_note} (${r.f0_hz} Hz)` },
          { l: "Decay (RT60)", v: `${r.decay_rt60_sec.toFixed(2)} s` },
          { l: "Lug Beating", v: `${r.beating_strength.toFixed(2)}` },
          { l: "Buzz Tail", v: `${Math.round(r.buzz_tail_ratio * 100)}%` },
        ]
      : [
          { l: "Pitch / Offset", v: `${r.detected_note} (${r.cents_offset >= 0 ? "+" : ""}${r.cents_offset}¢)` },
          { l: "Clarity (HNR)", v: `${r.hnr_db.toFixed(1)} dB` },
          { l: "Stability (±)", v: `±${r.pitch_stability_cents.toFixed(1)}¢` },
          { l: "Attack Time", v: `${Math.round(r.attack_ms)} ms` },
        ];

    const flagsHtml = (r.flags || [])
      .map((f) => {
        const cls = f.level === "alert" ? "badge-coral" : f.level === "warn" ? "badge-gold" : "badge-teal";
        return `<span class="badge ${cls}">${escapeHtml(f.label)}</span>`;
      })
      .join("");

    return `
      <div class="test-result">
        <div class="metrics-strip">
          ${tiles
            .map(
              (t) => `<div class="metric-tile">
                        <div class="metric-label">${t.l}</div>
                        <div class="metric-val">${escapeHtml(t.v)}</div>
                      </div>`
            )
            .join("")}
        </div>
        <div class="flags-row">${flagsHtml}</div>
      </div>
    `;
  }

  async function startTestRecording(testId) {
    const fam = currentFamily();
    const tCfg = fam.tests.find((t) => t.id === testId);
    const inst = currentInstrument();
    const targetNote =
      tCfg.role === "reference"
        ? inst.ref_note
        : tCfg.role === "isolation"
        ? inst.iso_note
        : state.targetNote || inst.default_note;

    stopReplay();
    state.recordingTestId = testId;
    renderTestsList();

    try {
      await NotiveAudio.startRecording(
        tCfg.duration_sec,
        (tick) => {
          const timerEl = $(`#recTimer-${testId}`);
          const pitchEl = $(`#recPitch-${testId}`);
          const canvas = $(`#scope-${testId}`);
          if (timerEl) timerEl.textContent = Math.min(tCfg.duration_sec, tick.elapsed).toFixed(1);
          if (pitchEl) {
            pitchEl.textContent =
              tick.freq > 0
                ? `${tick.note} · ${tick.freq.toFixed(1)} Hz (${tick.cents >= 0 ? "+" : ""}${tick.cents}¢)`
                : "Listening...";
          }
          if (canvas) NotiveCharts.drawScope(canvas, tick.samples, tick.rms);
        },
        async (wavBlob) => {
          state.recordingTestId = null;
          await uploadAndAnalyzeBlob(testId, wavBlob, targetNote);
        }
      );
    } catch (err) {
      state.recordingTestId = null;
      renderTestsList();
      showToast("Microphone access denied or unavailable. Try uploading a file or Simulate.", true);
    }
  }

  async function handleFileUpload(testId, file) {
    const fam = currentFamily();
    const tCfg = fam.tests.find((t) => t.id === testId);
    const inst = currentInstrument();
    const targetNote =
      tCfg.role === "reference" ? inst.ref_note : tCfg.role === "isolation" ? inst.iso_note : state.targetNote || inst.default_note;
    try {
      showToast(`Decoding ${file.name}...`);
      const wavBlob = await NotiveAudio.decodeFileToWav(file);
      await uploadAndAnalyzeBlob(testId, wavBlob, targetNote);
    } catch (err) {
      showToast("Could not decode that audio file. Try WAV, MP3, or M4A.", true);
    }
  }

  async function simulateSingleTest(testId) {
    const fam = currentFamily();
    const tCfg = fam.tests.find((t) => t.id === testId);
    const inst = currentInstrument();
    const targetNote =
      tCfg.role === "reference" ? inst.ref_note : tCfg.role === "isolation" ? inst.iso_note : state.targetNote || inst.default_note;
    const blob =
      (state.activeScenarioId && NotiveAudio.generateScenarioWav(state.activeScenarioId, testId)) ||
      NotiveAudio.generateSingleSynth(state.family, tCfg.role, targetNote);
    await uploadAndAnalyzeBlob(testId, blob, targetNote);
  }

  async function uploadAndAnalyzeBlob(testId, wavBlob, targetNote, silent = false) {
    state.busyTestId = testId;
    if (!silent) renderTestsList();

    if (state.playingTestId === testId) stopReplay();
    if (state.audioUrls[testId]) URL.revokeObjectURL(state.audioUrls[testId]);
    state.audioUrls[testId] = URL.createObjectURL(wavBlob);

    const form = new FormData();
    form.append("audio", wavBlob, `${testId}.wav`);
    form.append("family", state.family);
    form.append("test_id", testId);
    if (targetNote) form.append("target_note", targetNote);

    try {
      const res = await fetch("/api/analyze-audio", { method: "POST", body: form });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Analysis failed");
      state.tests[testId] = data;
      updateStepperUi();
      if (!silent) {
        await refreshDiagnosis();
        showToast("Audio analyzed and diagnostic ranking updated.");
      }
    } catch (err) {
      showToast(err.message || "Audio analysis error", true);
    } finally {
      state.busyTestId = null;
      if (!silent) {
        renderTestsList();
        renderSidePanel();
      }
    }
  }

  // ---------- DIAGNOSIS API ----------
  async function refreshDiagnosis() {
    try {
      const res = await fetch("/api/diagnose", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          family: state.family,
          instrument_id: state.instrumentId,
          affected_area: state.affectedArea,
          symptoms: Array.from(state.symptoms),
          tests: state.tests,
          answers: state.answers,
          notes: state.notes,
        }),
      });
      if (res.ok) {
        state.diagnosis = await res.json();
        renderSidePanel();
      }
    } catch (_) {}
  }

  function renderProbBars(container, causes, showDesc = false) {
    if (!container || !causes) return;
    container.innerHTML = causes
      .map(
        (c) => `
      <div class="prob-item">
        <div class="prob-label-row">
          <span class="prob-name">${escapeHtml(showDesc ? c.label : c.short)}</span>
          <span class="prob-pct">${c.probability_pct.toFixed(0)}%</span>
        </div>
        <div class="prob-track">
          <div class="prob-fill" style="width:${Math.max(2, c.probability_pct)}%; background:${c.color};"></div>
        </div>
        ${showDesc ? `<div class="prob-desc">${escapeHtml(c.summary)}</div>` : ""}
      </div>`
      )
      .join("");
  }

  function renderSidePanel() {
    const d = state.diagnosis;
    if (!d) return;

    renderProbBars($("#sideProbBars"), d.ranked_causes, false);
    const hasAudio = Object.keys(state.tests).length > 0;
    const badge = $("#sideConfidenceBadge");
    if (badge) {
      badge.textContent = hasAudio ? d.confidence_label : "Awaiting audio";
    }

    const deltasEl = $("#sideDeltas");
    if (deltasEl) {
      const dl = d.comparisons || {};
      if (!Object.keys(dl).length) {
        deltasEl.innerHTML = `<div class="empty-mini">Record both Problem Note &amp; Reference Note to unlock acoustic delta metrics.</div>`;
      } else if (state.family === "percussion") {
        deltasEl.innerHTML = `
          <div class="delta-tile"><div class="delta-k">Decay Δ</div><div class="delta-v">${dl.decay_delta_sec >= 0 ? "+" : ""}${dl.decay_delta_sec}s</div></div>
          <div class="delta-tile"><div class="delta-k">Beating Δ</div><div class="delta-v">${dl.beating_delta >= 0 ? "+" : ""}${dl.beating_delta}</div></div>
          <div class="delta-tile"><div class="delta-k">Buzz Tail Δ</div><div class="delta-v">${dl.buzz_delta >= 0 ? "+" : ""}${Math.round(dl.buzz_delta * 100)}%</div></div>
          <div class="delta-tile"><div class="delta-k">HF Noise Δ</div><div class="delta-v">${dl.hf_noise_delta >= 0 ? "+" : ""}${(dl.hf_noise_delta * 100).toFixed(1)}%</div></div>
        `;
      } else {
        deltasEl.innerHTML = `
          <div class="delta-tile"><div class="delta-k">HNR (Clarity) Δ</div><div class="delta-v">${dl.hnr_delta_db >= 0 ? "+" : ""}${dl.hnr_delta_db} dB</div></div>
          <div class="delta-tile"><div class="delta-k">Attack Time Δ</div><div class="delta-v">${dl.attack_delta_ms >= 0 ? "+" : ""}${Math.round(dl.attack_delta_ms)} ms</div></div>
          <div class="delta-tile"><div class="delta-k">Stability Δ</div><div class="delta-v">${dl.stability_delta_cents >= 0 ? "+" : ""}${dl.stability_delta_cents}¢</div></div>
          <div class="delta-tile"><div class="delta-k">Brightness Δ</div><div class="delta-v">${dl.centroid_ratio_delta >= 0 ? "+" : ""}${dl.centroid_ratio_delta}×</div></div>
        `;
      }
    }

    // Also update Step 3 sidebar if visible
    renderProbBars($("#step3ProbBars"), d.ranked_causes, false);
    const s3b = $("#step3ConfidenceBadge");
    if (s3b) s3b.textContent = d.confidence_label;

    const entVal = $("#entropyVal");
    const entBar = $("#entropyBar");
    if (entVal && entBar) {
      const maxEnt = Math.log2(Math.max(2, d.ranked_causes.length));
      const pct = Math.max(4, Math.min(100, (d.entropy_bits / maxEnt) * 100));
      entVal.textContent = `${d.entropy_bits.toFixed(2)} bits`;
      entBar.style.width = `${pct}%`;
    }
  }

  // ---------- STEP 3 ----------
  function renderQuestionStep() {
    const d = state.diagnosis;
    if (!d) return;
    renderSidePanel();

    const card = $("#questionCard");
    const q = d.next_question;

    if (!q) {
      card.innerHTML = `
        <div class="q-meta">
          <span class="badge badge-teal">✓ Interview complete</span>
          <span class="muted small">${d.answered_log.length} questions answered</span>
        </div>
        <h3 class="q-prompt">You have a strong lead: <span class="accent-gold">${escapeHtml(d.top_cause.label)}</span> (${d.top_cause.probability_pct.toFixed(0)}%)</h3>
        <p class="test-desc" style="margin:0;">
          We've narrowed uncertainty down to ${d.entropy_bits.toFixed(2)} bits. Open your full diagnostic report for side-by-side acoustic charts, evidence breakdown, and a step-by-step action checklist.
        </p>
        <div class="btn-row">
          <button class="btn btn-primary" id="inlineToReportBtn">Open Full Diagnostic Report →</button>
        </div>
      `;
      $("#inlineToReportBtn").addEventListener("click", () => {
        renderReportStep();
        goToStep(4);
      });
    } else {
      card.innerHTML = `
        <div class="q-meta">
          <span class="badge badge-indigo">Question ${d.answered_log.length + 1}</span>
          <span class="muted small mono">Est. gain: ${q.expected_gain_bits.toFixed(2)} bits</span>
        </div>
        <h3 class="q-prompt">${escapeHtml(q.prompt)}</h3>
        <div class="q-why"><strong>Why this matters:</strong> ${escapeHtml(q.why)}</div>
        <div class="q-options">
          ${q.options
            .map(
              (o) => `<button type="button" class="q-option" data-qid="${q.id}" data-oid="${o.id}">
                        <span>${escapeHtml(o.label)}</span>
                        <span class="q-arrow">→</span>
                      </button>`
            )
            .join("")}
        </div>
      `;
      card.querySelectorAll(".q-option").forEach((btn) => {
        btn.addEventListener("click", async () => {
          state.answers[btn.dataset.qid] = btn.dataset.oid;
          await refreshDiagnosis();
          renderQuestionStep();
        });
      });
    }

    const ansPanel = $("#answeredPanel");
    const ansList = $("#answeredList");
    if (d.answered_log.length > 0) {
      ansPanel.hidden = false;
      ansList.innerHTML = d.answered_log
        .map(
          (item) => `<li>
            <div class="answered-q">${escapeHtml(item.prompt)}</div>
            <div class="answered-a">→ ${escapeHtml(item.answer)}</div>
          </li>`
        )
        .join("");
    } else {
      ansPanel.hidden = true;
    }
  }

  // ---------- STEP 4 ----------
  function renderReportStep() {
    const d = state.diagnosis;
    if (!d || !d.top_cause) return;

    const top = d.top_cause;
    $("#reportMeta").textContent = `${currentFamily().label} · ${d.instrument.label}${state.affectedArea ? " · " + state.affectedArea : ""}`;
    $("#reportHeadline").textContent = `Most likely cause: ${top.label}`;
    $("#reportSummary").textContent = top.summary;
    $("#reportTopPct").textContent = `${top.probability_pct.toFixed(0)}%`;
    const confBadge = $("#reportConfidence");
    confBadge.textContent = d.confidence_label;
    confBadge.className = "badge " + (d.confidence_score >= 0.72 ? "badge-teal" : d.confidence_score >= 0.48 ? "badge-gold" : "badge-indigo");

    renderProbBars($("#reportProbBars"), d.ranked_causes, true);

    $("#evidenceCount").textContent = `${d.evidence.length} clue${d.evidence.length === 1 ? "" : "s"}`;
    const evList = $("#evidenceList");
    if (!d.evidence.length) {
      evList.innerHTML = `<li class="evidence-item"><div class="ev-title">Baseline prior only</div><div class="ev-detail">Add sound tests or symptom tags to generate evidence-backed reasoning.</div></li>`;
    } else {
      evList.innerHTML = d.evidence
        .map(
          (ev) => `<li class="evidence-item sev-${ev.severity || "info"}">
            <div class="ev-title">${escapeHtml(ev.title)}</div>
            <div class="ev-detail">${escapeHtml(ev.detail)}</div>
          </li>`
        )
        .join("");
    }

    // Checklist combines top cause + top item from runner-up if close
    const checklistItems = [...top.checklist];
    if (d.ranked_causes[1] && d.ranked_causes[1].probability_pct >= 20) {
      checklistItems.push({
        tier: `Also check (${d.ranked_causes[1].short})`,
        title: d.ranked_causes[1].checklist[0].title,
        detail: d.ranked_causes[1].checklist[0].detail,
      });
    }

    $("#actionChecklist").innerHTML = checklistItems
      .map(
        (item, idx) => `<label class="check-item" for="chk-${idx}">
          <input type="checkbox" id="chk-${idx}" />
          <div>
            <div class="check-tier">${escapeHtml(item.tier)}</div>
            <div class="check-title">${escapeHtml(item.title)}</div>
            <div class="check-detail">${escapeHtml(item.detail)}</div>
          </div>
        </label>`
      )
      .join("");

    $("#techSummaryBox").textContent = d.tech_summary;

    // Render high-DPI acoustic charts after layout paint
    requestAnimationFrame(() => NotiveCharts.renderAll(state.tests, state.family));
  }

  document.addEventListener("DOMContentLoaded", init);
})();
