/**
 * Notive High-DPI Canvas Acoustic Charts
 */

window.NotiveCharts = (() => {
  const COLORS = {
    problem: "#fb7185",
    reference: "#2dd4bf",
    isolation: "#eab308",
    grid: "rgba(148, 160, 184, 0.14)",
    axis: "rgba(148, 160, 184, 0.65)",
    bg: "#0c1119",
  };

  function prepCanvas(canvas) {
    if (!canvas) return null;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(260, Math.round(rect.width || canvas.width));
    const h = Math.max(140, Math.round(rect.height || canvas.height));
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawEmpty(ctx, w, h, msg) {
    ctx.fillStyle = "rgba(148, 160, 184, 0.55)";
    ctx.font = "12px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(msg, w / 2, h / 2 + 4);
  }

  function drawGrid(ctx, pad, plotW, plotH, hLines = 4) {
    ctx.strokeStyle = COLORS.grid;
    ctx.lineWidth = 1;
    for (let i = 0; i <= hLines; i++) {
      const y = pad.t + (plotH * i) / hLines;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + plotW, y);
      ctx.stroke();
    }
  }

  function drawSpectrum(canvas, tests) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const prob = tests.long_tone;
    const ref = tests.reference_note;
    if (!prob && !ref) {
      drawEmpty(ctx, w, h, "Record a test to view frequency spectrum");
      return;
    }

    const pad = { l: 38, r: 12, t: 12, b: 24 };
    const plotW = w - pad.l - pad.r;
    const plotH = h - pad.t - pad.b;
    drawGrid(ctx, pad, plotW, plotH, 4);

    // Y axis dB labels
    ctx.fillStyle = COLORS.axis;
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";
    [0, -17, -34, -51, -68].forEach((db, i) => {
      const y = pad.t + (plotH * i) / 4;
      ctx.fillText(`${db}`, pad.l - 6, y + 3);
    });

    // X axis log frequency ticks
    const freqs = (prob || ref).charts.spectrum_freqs;
    const ticks = [100, 250, 500, 1000, 2000, 4000];
    ctx.textAlign = "center";
    ticks.forEach((ft) => {
      const idx = freqs.findIndex((f) => f >= ft);
      if (idx >= 0) {
        const x = pad.l + (idx / (freqs.length - 1)) * plotW;
        ctx.fillText(ft >= 1000 ? `${ft / 1000}k` : `${ft}`, x, h - 7);
      }
    });

    const plotCurve = (arr, color, fillAlpha) => {
      if (!arr || !arr.length) return;
      ctx.beginPath();
      arr.forEach((db, i) => {
        const x = pad.l + (i / (arr.length - 1)) * plotW;
        const norm = Math.max(0, Math.min(1, (db + 68) / 68));
        const y = pad.t + plotH * (1 - norm);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.stroke();

      if (fillAlpha > 0) {
        ctx.lineTo(pad.l + plotW, pad.t + plotH);
        ctx.lineTo(pad.l, pad.t + plotH);
        ctx.closePath();
        ctx.fillStyle = color.replace(")", `, ${fillAlpha})`).replace("rgb", "rgba");
        ctx.fill();
      }
    };

    if (ref) plotCurve(ref.charts.spectrum_db, "#2dd4bf", 0);
    if (prob) plotCurve(prob.charts.spectrum_db, "#fb7185", 0);
  }

  function drawEnvelope(canvas, tests) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const prob = tests.long_tone;
    const ref = tests.reference_note;
    const iso = tests.isolation_test;
    if (!prob && !ref) {
      drawEmpty(ctx, w, h, "Record a test to view amplitude envelope");
      return;
    }

    const pad = { l: 34, r: 12, t: 12, b: 22 };
    const plotW = w - pad.l - pad.r;
    const plotH = h - pad.t - pad.b;
    drawGrid(ctx, pad, plotW, plotH, 4);

    ctx.fillStyle = COLORS.axis;
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";
    ["1.0", "0.75", "0.5", "0.25", "0"].forEach((lbl, i) => {
      ctx.fillText(lbl, pad.l - 6, pad.t + (plotH * i) / 4 + 3);
    });
    ctx.textAlign = "center";
    ctx.fillText("Start (attack)", pad.l + 40, h - 6);
    ctx.fillText("Sustain / Decay", pad.l + plotW - 44, h - 6);

    const drawLine = (env, color, dashed = false) => {
      if (!env || !env.length) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      if (dashed) ctx.setLineDash([4, 4]);
      ctx.beginPath();
      env.forEach((v, i) => {
        const x = pad.l + (i / (env.length - 1)) * plotW;
        const y = pad.t + plotH * (1 - Math.max(0, Math.min(1, v)));
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    };

    if (iso) drawLine(iso.charts.envelope, COLORS.isolation, true);
    if (ref) drawLine(ref.charts.envelope, COLORS.reference, false);
    if (prob) drawLine(prob.charts.envelope, COLORS.problem, false);
  }

  function drawPitchTrack(canvas, tests) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const prob = tests.long_tone;
    const ref = tests.reference_note;
    const iso = tests.isolation_test;
    if (!prob && !ref) {
      drawEmpty(ctx, w, h, "Record a test to view pitch stability");
      return;
    }

    const pad = { l: 38, r: 12, t: 12, b: 22 };
    const plotW = w - pad.l - pad.r;
    const plotH = h - pad.t - pad.b;
    drawGrid(ctx, pad, plotW, plotH, 4);

    // Center 0-cents line
    const zeroY = pad.t + plotH / 2;
    ctx.strokeStyle = "rgba(255,255,255,0.22)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, zeroY);
    ctx.lineTo(pad.l + plotW, zeroY);
    ctx.stroke();

    const range = 50; // ±50 cents
    ctx.fillStyle = COLORS.axis;
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";
    ["+50¢", "+25¢", "0¢", "-25¢", "-50¢"].forEach((lbl, i) => {
      ctx.fillText(lbl, pad.l - 5, pad.t + (plotH * i) / 4 + 3);
    });

    const drawLine = (track, color, dashed = false) => {
      if (!track || !track.length) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      if (dashed) ctx.setLineDash([4, 3]);
      ctx.beginPath();
      track.forEach((c, i) => {
        const clamped = Math.max(-range, Math.min(range, c));
        const x = pad.l + (i / (track.length - 1)) * plotW;
        const y = zeroY - (clamped / range) * (plotH / 2);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    };

    if (iso) drawLine(iso.charts.pitch_track_cents, COLORS.isolation, true);
    if (ref) drawLine(ref.charts.pitch_track_cents, COLORS.reference, false);
    if (prob) drawLine(prob.charts.pitch_track_cents, COLORS.problem, false);
  }

  function drawHarmonics(canvas, tests) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const prob = tests.long_tone;
    const ref = tests.reference_note;
    const hProb = prob?.charts?.harmonics_db || [];
    const hRef = ref?.charts?.harmonics_db || [];
    const count = Math.max(hProb.length, hRef.length);
    if (count === 0) {
      drawEmpty(ctx, w, h, "Harmonics display for pitched notes");
      return;
    }

    const pad = { l: 38, r: 12, t: 12, b: 24 };
    const plotW = w - pad.l - pad.r;
    const plotH = h - pad.t - pad.b;
    drawGrid(ctx, pad, plotW, plotH, 4);

    ctx.fillStyle = COLORS.axis;
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";
    ["0", "-15", "-30", "-45", "-60"].forEach((lbl, i) => {
      ctx.fillText(lbl, pad.l - 6, pad.t + (plotH * i) / 4 + 3);
    });

    const n = Math.min(10, count);
    const groupW = plotW / n;
    const barW = Math.max(5, Math.min(16, groupW * 0.34));

    for (let i = 0; i < n; i++) {
      const cx = pad.l + groupW * i + groupW / 2;
      if (hProb[i] !== undefined) {
        const norm = Math.max(0.02, Math.min(1, (hProb[i] + 60) / 60));
        const bh = norm * plotH;
        ctx.fillStyle = COLORS.problem;
        ctx.fillRect(cx - barW - 1, pad.t + plotH - bh, barW, bh);
      }
      if (hRef[i] !== undefined) {
        const norm = Math.max(0.02, Math.min(1, (hRef[i] + 60) / 60));
        const bh = norm * plotH;
        ctx.fillStyle = COLORS.reference;
        ctx.fillRect(cx + 1, pad.t + plotH - bh, barW, bh);
      }
      ctx.fillStyle = COLORS.axis;
      ctx.textAlign = "center";
      ctx.fillText(`H${i + 1}`, cx, h - 7);
    }
  }

  function drawScope(canvas, samples, rms) {
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    ctx.strokeStyle = "rgba(148, 160, 184, 0.14)";
    ctx.beginPath();
    ctx.moveTo(0, h / 2);
    ctx.lineTo(w, h / 2);
    ctx.stroke();

    const grad = ctx.createLinearGradient(0, 0, w, 0);
    grad.addColorStop(0, "#fb7185");
    grad.addColorStop(0.5, "#eab308");
    grad.addColorStop(1, "#2dd4bf");

    ctx.strokeStyle = rms > 0.015 ? grad : "rgba(148, 160, 184, 0.35)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    const step = Math.max(1, Math.floor(samples.length / w));
    for (let x = 0; x < w; x++) {
      const idx = Math.min(samples.length - 1, x * step);
      const v = samples[idx] || 0;
      const y = h / 2 - v * (h * 0.44);
      if (x === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  function renderAll(tests, family) {
    const envTitle = document.getElementById("envChartTitle");
    if (envTitle) {
      envTitle.textContent =
        family === "percussion"
          ? "Strike Attack & Decay Envelope (Sustain / Beating)"
          : family === "keyboard"
          ? "Key Attack, Unison Beating & Sustain Envelope"
          : family === "strings"
          ? "Bow / Pluck Attack & Sustain Envelope"
          : "Amplitude & Attack Envelope";
    }
    drawSpectrum(document.getElementById("spectrumCanvas"), tests);
    drawEnvelope(document.getElementById("envelopeCanvas"), tests);
    drawPitchTrack(document.getElementById("pitchCanvas"), tests);
    drawHarmonics(document.getElementById("harmonicCanvas"), tests);
  }

  return { renderAll, drawScope };
})();
