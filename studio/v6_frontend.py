#!/usr/bin/env python3
"""Studio v6 frontend UI layer (CSS + JS) injected by build-studio.py.

Cleanly extends Studio v5 without breaking any existing v5 DOM IDs, modals, or tests:
  1. Live GPU / CPU Preview Backend Toggle badge + ms/frame readout
  2. Real-time 8ms AVX2 Beat-Grid & 4-Band Audio Energy Overlay on the timeline
  3. AI Video Director Inspector Drawer (Composite Score, 5-Pillar Bars, WCAG /
     5% Title-Safe Canvas Overlay toggle, Issue List, one-click Self-Heal Scene)
"""

from __future__ import annotations

V6_STYLES = r"""
    /* ---- Studio v6 Controls & Telemetry ---- */
    .v6-backend-btn {
      display: inline-flex; align-items: center; gap: 5px;
      padding: 2px 8px; border-radius: 999px;
      border: 1px solid rgba(148,163,184,0.35);
      background: #131a2a; color: #cbd5e1;
      font-family: var(--font-mono, monospace); font-size: 10px; font-weight: 700;
      cursor: pointer; letter-spacing: 0.04em; transition: all 0.15s ease;
    }
    .v6-backend-btn:hover { border-color: #38bdf8; color: #f8fafc; }
    .v6-backend-btn.is-gpu {
      background: linear-gradient(135deg, rgba(16,185,129,0.22), rgba(14,165,233,0.22));
      border-color: rgba(52,211,153,0.75); color: #6ee7b7;
      box-shadow: 0 0 10px rgba(16,185,129,0.22);
    }
    .v6-backend-dot {
      width: 6px; height: 6px; border-radius: 50%; background: #94a3b8; display: inline-block;
    }
    .v6-backend-btn.is-gpu .v6-backend-dot { background: #34d399; box-shadow: 0 0 6px #34d399; }
    .v6-safe-btn {
      padding: 2px 7px; border-radius: 6px; border: 1px solid rgba(148,163,184,0.3);
      background: #131a2a; color: #94a3b8;
      font-family: var(--font-mono, monospace); font-size: 10px; cursor: pointer;
    }
    .v6-safe-btn:hover { color: #e2e8f0; border-color: #38bdf8; }
    .v6-safe-btn.active { background: rgba(56,189,248,0.2); border-color: #38bdf8; color: #7dd3fc; }

    /* Director canvas overlay (5% title-safe + element violation boxes) */
    #v6-director-overlay {
      position: absolute; pointer-events: none; z-index: 6;
      left: 0; top: 0; transform-origin: center center;
      display: none;
    }
    #v6-director-overlay.visible { display: block; }

    /* Topbar AI Director button & score pill */
    .v6-director-trigger {
      display: inline-flex; align-items: center; gap: 6px;
      background: linear-gradient(135deg, rgba(124,58,237,0.28), rgba(56,189,248,0.2));
      border: 1px solid rgba(167,139,250,0.48); color: #ede9fe;
      border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600;
      cursor: pointer; white-space: nowrap;
    }
    .v6-director-trigger:hover { border-color: #c4b5fd; background: rgba(124,58,237,0.42); }
    .v6-score-pill {
      display: inline-block; padding: 1px 6px; border-radius: 999px;
      font-family: var(--font-mono, monospace); font-size: 10px; font-weight: 700;
      background: rgba(15,23,42,0.85); color: #94a3b8;
    }
    .v6-score-pill.grade-a { color: #34d399; border: 1px solid rgba(52,211,153,0.5); }
    .v6-score-pill.grade-b { color: #38bdf8; border: 1px solid rgba(56,189,248,0.5); }
    .v6-score-pill.grade-c { color: #fbbf24; border: 1px solid rgba(251,191,36,0.5); }
    .v6-score-pill.grade-d { color: #f87171; border: 1px solid rgba(248,113,113,0.5); }

    /* Timeline Beat-Grid & Audio Energy Overlay */
    .v6-audio-group {
      display: inline-flex; align-items: center; gap: 5px;
      margin-left: 6px; padding-left: 8px;
      border-left: 1px solid rgba(148,163,184,0.22);
    }
    .v6-bpm-badge {
      display: inline-flex; align-items: center; gap: 4px;
      padding: 2px 7px; border-radius: 999px;
      background: rgba(14,165,233,0.14); border: 1px solid rgba(56,189,248,0.35);
      color: #7dd3fc; font-family: var(--font-mono, monospace); font-size: 10px; font-weight: 600;
      white-space: nowrap;
    }
    .v6-bpm-badge.empty {
      background: rgba(30,41,59,0.6); border-color: rgba(148,163,184,0.2); color: #64748b;
    }
    #v6-beat-overlay {
      position: absolute; left: 0; top: 0; bottom: 0; pointer-events: none; z-index: 4;
      display: none; overflow: hidden;
    }
    #v6-beat-overlay.visible { display: block; }
    .v6-beat-tick {
      position: absolute; top: 0; bottom: 0; width: 1px;
      background: rgba(56,189,248,0.26);
    }
    .v6-beat-tick.kick {
      width: 2px; background: rgba(168,85,247,0.48);
    }
    .v6-beat-tick::after {
      content: ""; position: absolute; top: 0; left: -2px;
      width: 5px; height: 5px; border-radius: 50%;
      background: rgba(56,189,248,0.85);
    }
    .v6-beat-tick.kick::after { background: #c084fc; }
    #v6-energy-canvas {
      position: absolute; left: 0; bottom: 0; height: 28px; pointer-events: none; opacity: 0.85;
    }

    /* Slide-out AI Director Inspector Drawer */
    #v6-director-drawer {
      position: fixed; top: 48px; right: 12px; bottom: 16px; width: 390px; max-width: calc(100vw - 24px);
      background: #0d1220; border: 1px solid rgba(148,163,184,0.28); border-radius: 12px;
      box-shadow: 0 22px 54px rgba(0,0,0,0.65); z-index: 1200;
      display: flex; flex-direction: column; overflow: hidden; color: #e2e8f0;
      font-family: system-ui, -apple-system, sans-serif;
    }
    #v6-director-drawer[hidden] { display: none; }
    .v6-drawer-head {
      display: flex; align-items: center; justify-content: space-between;
      padding: 11px 14px; background: linear-gradient(90deg, rgba(124,58,237,0.22), rgba(14,165,233,0.12));
      border-bottom: 1px solid rgba(148,163,184,0.2);
    }
    .v6-drawer-head h3 { margin: 0; font-size: 13px; font-weight: 700; letter-spacing: 0.02em; color: #f8fafc; }
    .v6-drawer-body {
      flex: 1; overflow-y: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 12px;
    }
    .v6-score-card {
      display: grid; grid-template-columns: 78px 1fr; gap: 12px; align-items: center;
      background: #131b2e; border: 1px solid rgba(148,163,184,0.2); border-radius: 10px; padding: 11px;
    }
    .v6-score-ring {
      width: 72px; height: 72px; border-radius: 50%;
      border: 4px solid #334155; display: flex; flex-direction: column;
      align-items: center; justify-content: center; background: #0a0f1c;
      font-family: var(--font-mono, monospace);
    }
    .v6-score-ring .num { font-size: 20px; font-weight: 800; line-height: 1.1; color: #f8fafc; }
    .v6-score-ring .grd { font-size: 11px; font-weight: 700; color: #94a3b8; }
    .v6-score-ring.grade-a { border-color: #10b981; }
    .v6-score-ring.grade-a .grd { color: #34d399; }
    .v6-score-ring.grade-b { border-color: #38bdf8; }
    .v6-score-ring.grade-b .grd { color: #38bdf8; }
    .v6-score-ring.grade-c { border-color: #f59e0b; }
    .v6-score-ring.grade-c .grd { color: #fbbf24; }
    .v6-score-ring.grade-d { border-color: #ef4444; }
    .v6-score-ring.grade-d .grd { color: #f87171; }
    .v6-pillars { display: flex; flex-direction: column; gap: 5px; }
    .v6-pillar-row { display: grid; grid-template-columns: 72px 1fr 34px; gap: 6px; align-items: center; font-size: 10px; }
    .v6-pillar-row span { color: #94a3b8; font-family: var(--font-mono, monospace); }
    .v6-pillar-bar { height: 6px; background: #1e293b; border-radius: 999px; overflow: hidden; }
    .v6-pillar-fill { height: 100%; background: #38bdf8; border-radius: 999px; transition: width 0.25s ease; }
    .v6-actions-row { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; }
    .v6-btn {
      padding: 7px 10px; border-radius: 7px; border: 1px solid rgba(148,163,184,0.3);
      background: #162036; color: #e2e8f0; font-size: 11px; font-weight: 600; cursor: pointer;
    }
    .v6-btn:hover { border-color: #38bdf8; background: #1c2a46; }
    .v6-btn:disabled { opacity: 0.5; cursor: wait; }
    .v6-btn-heal {
      grid-column: span 2;
      background: linear-gradient(135deg, #7c3aed, #0284c7); border-color: rgba(196,181,253,0.5); color: #fff;
    }
    .v6-btn-heal:hover { filter: brightness(1.1); }
    .v6-status-bar {
      font-family: var(--font-mono, monospace); font-size: 10.5px; color: #94a3b8;
      background: #0a0f1c; border: 1px solid rgba(148,163,184,0.16); border-radius: 7px; padding: 7px 9px;
    }
    .v6-status-bar.ok { color: #6ee7b7; border-color: rgba(16,185,129,0.35); }
    .v6-status-bar.err { color: #fca5a5; border-color: rgba(239,68,68,0.4); }
    .v6-section-label {
      font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: #94a3b8;
      display: flex; align-items: center; justify-content: space-between;
    }
    .v6-issues-list { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow-y: auto; }
    .v6-issue-item {
      padding: 7px 9px; border-radius: 7px; background: #131b2e;
      border-left: 3px solid #38bdf8; cursor: pointer; font-size: 11px; line-height: 1.35;
    }
    .v6-issue-item:hover { background: #1a2540; }
    .v6-issue-item.sev-critical { border-left-color: #ef4444; }
    .v6-issue-item.sev-warning { border-left-color: #f59e0b; }
    .v6-issue-item.sev-info { border-left-color: #38bdf8; }
    .v6-issue-meta { font-family: var(--font-mono, monospace); font-size: 9.5px; color: #94a3b8; margin-bottom: 2px; }
    .v6-audio-box {
      background: #131b2e; border: 1px solid rgba(148,163,184,0.2); border-radius: 8px; padding: 9px;
      display: flex; flex-direction: column; gap: 7px;
    }
    .v6-audio-row { display: flex; gap: 6px; }
    .v6-input {
      flex: 1; background: #0a0f1c; border: 1px solid rgba(148,163,184,0.3); border-radius: 6px;
      color: #e2e8f0; padding: 5px 8px; font-family: var(--font-mono, monospace); font-size: 10.5px;
    }
    .v6-audio-metrics {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 5px;
      font-family: var(--font-mono, monospace); font-size: 10px;
    }
    .v6-metric-chip {
      background: #0a0f1c; border-radius: 6px; padding: 5px 6px; text-align: center;
      border: 1px solid rgba(148,163,184,0.14);
    }
    .v6-metric-chip b { display: block; color: #7dd3fc; font-size: 11px; }
    .v6-metric-chip span { color: #64748b; font-size: 9px; }
"""

V6_JS = r"""
  (function () {
    "use strict";

    const $ = function (id) { return document.getElementById(id); };
    function esc(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    const v6 = {
      backend: "cpu",
      lastBackend: "cpu",
      lastRenderMs: null,
      gpuAvailable: null,
      beatOverlayEnabled: true,
      safeOverlayEnabled: false,
      audioTelemetry: null,
      layoutReport: null,
      auditReport: null,
      lastHealReport: null,
      drawerOpen: false
    };

    function gradeClass(grade) {
      const g = String(grade || "").toUpperCase();
      if (g.startsWith("A")) return "grade-a";
      if (g.startsWith("B")) return "grade-b";
      if (g.startsWith("C")) return "grade-c";
      return "grade-d";
    }

    function setDrawerStatus(msg, cls) {
      const el = $("v6-director-status");
      if (!el) return;
      el.textContent = msg;
      el.className = "v6-status-bar" + (cls ? " " + cls : "");
    }

    // ================= 1. GPU / CPU Preview Toggle =================
    function updateBackendUI() {
      const btn = $("btn-v6-backend");
      const label = $("v6-backend-label");
      const ms = $("v6-backend-ms");
      if (btn) {
        btn.classList.toggle("is-gpu", v6.backend === "gpu");
        btn.setAttribute("aria-pressed", v6.backend === "gpu" ? "true" : "false");
        btn.title = "Preview backend: " + v6.backend.toUpperCase() + " (click to toggle CPU / Vulkan GPU)";
      }
      if (label) {
        label.textContent = v6.backend === "gpu" ? "GPU" : "CPU";
      }
      if (ms) {
        const btag = (v6.lastBackend || v6.backend).toUpperCase();
        ms.textContent = v6.lastRenderMs != null ? (btag + " · " + v6.lastRenderMs.toFixed(1) + "ms") : btag;
      }
    }

    function setBackend(next) {
      const norm = String(next || "cpu").toLowerCase();
      if (norm !== "cpu" && norm !== "gpu") return v6.backend;
      v6.backend = norm;
      updateBackendUI();
      if (window.__STUDIO_V5__ && typeof window.__STUDIO_V5__.requestLiveFrame === "function") {
        const st = window.__STUDIO_V5__.getState();
        window.__STUDIO_V5__.requestLiveFrame(st.currentFrame || 0, { nocache: true, force: true });
      }
      return v6.backend;
    }

    function toggleBackend() {
      return setBackend(v6.backend === "gpu" ? "cpu" : "gpu");
    }

    function onFrameRendered(hdrBackend, renderMs, w, h) {
      if (hdrBackend) v6.lastBackend = String(hdrBackend).toLowerCase();
      if (typeof renderMs === "number" && !isNaN(renderMs)) v6.lastRenderMs = renderMs;
      updateBackendUI();
      if (v6.safeOverlayEnabled) {
        syncAndDrawSafeOverlay(w, h);
      }
    }

    // ================= 2. 8ms AVX2 Beat-Grid & Energy Overlay =================
    function renderBeatOverlay() {
      const lanes = $("timeline-lanes");
      if (!lanes) return;
      let wrap = $("v6-beat-overlay");
      if (!wrap) {
        wrap = document.createElement("div");
        wrap.id = "v6-beat-overlay";
        const energyCanvas = document.createElement("canvas");
        energyCanvas.id = "v6-energy-canvas";
        wrap.appendChild(energyCanvas);
        lanes.appendChild(wrap);
      }
      const tel = v6.audioTelemetry;
      const show = !!(v6.beatOverlayEnabled && tel && Array.isArray(tel.beat_frames));
      wrap.classList.toggle("visible", show);
      if (!show) return;

      const v5st = window.__STUDIO_V5__ ? window.__STUDIO_V5__.getState() : { pxPerFrame: 4, duration: 150 };
      const px = Math.max(0.5, Number(v5st.pxPerFrame) || 4);
      const totalFrames = Math.max(1, Number(v5st.duration) || Number(tel.num_frames) || 150);
      const totalW = Math.max(lanes.scrollWidth || 0, Math.round(totalFrames * px));
      wrap.style.width = totalW + "px";

      // Remove old beat ticks, keep canvas
      const oldTicks = wrap.querySelectorAll(".v6-beat-tick");
      for (let i = 0; i < oldTicks.length; i++) oldTicks[i].remove();

      const kickSet = new Set(Array.isArray(tel.kick_frames) ? tel.kick_frames : []);
      const frag = document.createDocumentFragment();
      for (let i = 0; i < tel.beat_frames.length; i++) {
        const f = tel.beat_frames[i];
        if (f > totalFrames) continue;
        const tick = document.createElement("div");
        tick.className = "v6-beat-tick" + (kickSet.has(f) ? " kick" : "");
        tick.style.left = Math.round(f * px) + "px";
        frag.appendChild(tick);
      }
      wrap.appendChild(frag);

      // Draw 4-band energy envelope on bottom sparkline canvas
      const c = $("v6-energy-canvas");
      if (c && tel.bands && Array.isArray(tel.bands.sub_bass)) {
        const cw = Math.min(8192, Math.max(100, totalW));
        const ch = 28;
        c.width = cw;
        c.height = ch;
        c.style.width = totalW + "px";
        const ctx = c.getContext("2d");
        if (ctx) {
          ctx.clearRect(0, 0, cw, ch);
          const scaleX = cw / Math.max(1, totalFrames);
          const bands = [
            { arr: tel.bands.sub_bass, color: "rgba(168,85,247,0.75)" },
            { arr: tel.bands.low_mid, color: "rgba(56,189,248,0.65)" },
            { arr: tel.bands.vocal_mid, color: "rgba(52,211,153,0.6)" },
            { arr: tel.bands.presence_air, color: "rgba(251,191,36,0.55)" }
          ];
          for (let b = 0; b < bands.length; b++) {
            const arr = bands[b].arr;
            if (!Array.isArray(arr) || arr.length === 0) continue;
            ctx.beginPath();
            ctx.strokeStyle = bands[b].color;
            ctx.lineWidth = 1.25;
            for (let i = 0; i < arr.length; i++) {
              const x = i * scaleX;
              const y = ch - 2 - Math.min(1, Math.max(0, Number(arr[i]) || 0)) * (ch - 5);
              if (i === 0) ctx.moveTo(x, y);
              else ctx.lineTo(x, y);
            }
            ctx.stroke();
          }
        }
      }
    }

    function updateAudioTelemetryUI() {
      const badge = $("v6-bpm-badge");
      const tel = v6.audioTelemetry;
      if (badge) {
        if (tel && typeof tel.bpm === "number") {
          badge.classList.remove("empty");
          badge.textContent = tel.bpm.toFixed(1) + " BPM · " + Number(tel.integrated_lufs || 0).toFixed(1) + " LUFS";
          badge.title = "AVX2 Audio Sync (" + (tel.simd || "AVX2") + ") · " + tel.num_beats + " beats · " + tel.analysis_ms + " ms native";
        } else {
          badge.classList.add("empty");
          badge.textContent = "Beat Grid: off";
        }
      }
      const mBpm = $("v6-m-bpm");
      const mLufs = $("v6-m-lufs");
      const mBeats = $("v6-m-beats");
      const mMs = $("v6-m-ms");
      if (tel && mBpm) {
        mBpm.textContent = Number(tel.bpm || 0).toFixed(1);
        if (mLufs) mLufs.textContent = Number(tel.integrated_lufs || 0).toFixed(1);
        if (mBeats) mBeats.textContent = String(tel.num_beats || 0) + "/" + String(tel.num_kicks || 0);
        if (mMs) mMs.textContent = Number(tel.analysis_ms || 0).toFixed(1) + "ms";
      }
      renderBeatOverlay();
    }

    async function analyzeAudio(opts) {
      opts = opts || {};
      const payload = {};
      if (opts.path) payload.path = opts.path;
      if (opts.fps) payload.fps = opts.fps;
      setDrawerStatus("Running native AVX2 audio beat analysis…", "");
      try {
        const res = await fetch("/api/audio/analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          cache: "no-store",
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          setDrawerStatus("Audio analyze failed: " + (data.error || ("HTTP " + res.status)), "err");
          return null;
        }
        v6.audioTelemetry = data;
        v6.beatOverlayEnabled = true;
        updateAudioTelemetryUI();
        setDrawerStatus(
          "Beat-locked " + Number(data.bpm).toFixed(1) + " BPM (" + data.num_beats + " beats, " +
          Number(data.analysis_ms).toFixed(1) + "ms native AVX2)",
          "ok"
        );
        return data;
      } catch (err) {
        setDrawerStatus("Audio analyze error: " + String((err && err.message) || err), "err");
        return null;
      }
    }

    async function loadAudioTelemetry(path) {
      try {
        const url = path ? ("/api/audio/telemetry?path=" + encodeURIComponent(path)) : "/api/audio/telemetry";
        const res = await fetch(url, { cache: "no-store" });
        if (!res.ok) return null;
        const data = await res.json();
        if (data && data.loaded) {
          v6.audioTelemetry = data;
          updateAudioTelemetryUI();
          return data;
        }
      } catch (_) {}
      return null;
    }

    function toggleBeatOverlay() {
      v6.beatOverlayEnabled = !v6.beatOverlayEnabled;
      const btn = $("btn-v6-beat-toggle");
      if (btn) btn.classList.toggle("active", v6.beatOverlayEnabled);
      renderBeatOverlay();
      return v6.beatOverlayEnabled;
    }

    // ================= 3. Safe-Margin & WCAG Canvas Overlay =================
    function syncAndDrawSafeOverlay() {
      const overlay = $("v6-director-overlay");
      const liveCanvas = $("studio-live-canvas");
      if (!overlay || !liveCanvas) return;
      overlay.classList.toggle("visible", !!v6.safeOverlayEnabled);
      if (!v6.safeOverlayEnabled) return;

      const w = liveCanvas.width || 640;
      const h = liveCanvas.height || 360;
      if (overlay.width !== w) overlay.width = w;
      if (overlay.height !== h) overlay.height = h;
      overlay.style.left = (liveCanvas.offsetLeft || 0) + "px";
      overlay.style.top = (liveCanvas.offsetTop || 0) + "px";
      overlay.style.width = (liveCanvas.offsetWidth || w) + "px";
      overlay.style.height = (liveCanvas.offsetHeight || h) + "px";
      overlay.style.transform = liveCanvas.style.transform || "";

      const ctx = overlay.getContext("2d");
      if (!ctx) return;
      ctx.clearRect(0, 0, w, h);

      // 5% broadcast title-safe margin guide
      const mx = w * 0.05;
      const my = h * 0.05;
      ctx.save();
      ctx.strokeStyle = "rgba(56,189,248,0.85)";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(mx, my, w - 2 * mx, h - 2 * my);
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(15,23,42,0.75)";
      ctx.fillRect(mx + 4, my + 4, 108, 16);
      ctx.fillStyle = "#7dd3fc";
      ctx.font = "bold 10px monospace";
      ctx.fillText("5% TITLE SAFE", mx + 9, my + 15);

      // Draw layout element boxes & violations if available
      const rep = v6.layoutReport || (v6.auditReport && v6.auditReport.layout);
      if (rep && rep.width && rep.height) {
        const sx = w / rep.width;
        const sy = h / rep.height;
        const badLines = new Set();
        const recs = (v6.auditReport && v6.auditReport.recommendations) || (rep.recommendations) || [];
        for (let i = 0; i < recs.length; i++) {
          const r = recs[i];
          if (r && r.metric && r.metric.line != null) badLines.add(r.metric.line);
          if (r && r.metric && Array.isArray(r.metric.bbox) && r.metric.bbox.length === 4) {
            const bb = r.metric.bbox;
            ctx.strokeStyle = r.severity === "critical" ? "#ef4444" : "#f59e0b";
            ctx.lineWidth = 2;
            ctx.strokeRect(bb[0] * sx, bb[1] * sy, (bb[2] - bb[0]) * sx, (bb[3] - bb[1]) * sy);
            ctx.fillStyle = r.severity === "critical" ? "rgba(239,68,68,0.85)" : "rgba(245,158,11,0.85)";
            ctx.fillRect(bb[0] * sx, Math.max(0, bb[1] * sy - 14), 90, 14);
            ctx.fillStyle = "#fff";
            ctx.font = "bold 9px monospace";
            ctx.fillText(String(r.code || "ISSUE").slice(0, 14), bb[0] * sx + 3, Math.max(10, bb[1] * sy - 4));
          }
        }
        if (Array.isArray(rep.elements_at_frame)) {
          for (let i = 0; i < rep.elements_at_frame.length; i++) {
            const el = rep.elements_at_frame[i];
            if (!el || el.is_background || !Array.isArray(el.bbox)) continue;
            const bb = el.bbox;
            if (badLines.has(el.line)) continue;
            ctx.strokeStyle = "rgba(52,211,153,0.55)";
            ctx.lineWidth = 1;
            ctx.strokeRect(bb[0] * sx, bb[1] * sy, (bb[2] - bb[0]) * sx, (bb[3] - bb[1]) * sy);
          }
        }
      }
      ctx.restore();
    }

    function toggleSafeOverlay() {
      v6.safeOverlayEnabled = !v6.safeOverlayEnabled;
      const btn = $("btn-v6-safe-overlay");
      if (btn) btn.classList.toggle("active", v6.safeOverlayEnabled);
      const chk = $("v6-chk-safe-overlay");
      if (chk) chk.checked = v6.safeOverlayEnabled;
      if (v6.safeOverlayEnabled && !v6.layoutReport) {
        runLayoutCheck();
      } else {
        syncAndDrawSafeOverlay();
      }
      return v6.safeOverlayEnabled;
    }

    // ================= 4. AI Video Director Inspector Drawer =================
    function renderDirectorReport(report) {
      if (!report) return;
      const score = typeof report.quality_score === "number" ? report.quality_score : report.layout_score;
      const grade = report.grade || (score >= 90 ? "A" : score >= 80 ? "B" : score >= 70 ? "C" : "D");
      const gcls = gradeClass(grade);

      const pill = $("v6-director-score-pill");
      if (pill && typeof score === "number") {
        pill.textContent = score.toFixed(0) + " " + grade;
        pill.className = "v6-score-pill " + gcls;
      }
      const ring = $("v6-score-ring");
      if (ring && typeof score === "number") {
        ring.className = "v6-score-ring " + gcls;
        const num = ring.querySelector(".num");
        const grd = ring.querySelector(".grd");
        if (num) num.textContent = score.toFixed(1);
        if (grd) grd.textContent = grade;
      }

      const pillars = report.pillar_scores || {
        luminance: null,
        contrast: null,
        layout: report.layout_score,
        temporal: null,
        audio: null
      };
      const pillarKeys = ["luminance", "contrast", "layout", "temporal", "audio"];
      for (let i = 0; i < pillarKeys.length; i++) {
        const k = pillarKeys[i];
        const fill = $("v6-pfill-" + k);
        const val = $("v6-pval-" + k);
        const sc = pillars[k];
        if (fill) {
          fill.style.width = typeof sc === "number" ? Math.max(0, Math.min(100, sc)) + "%" : "0%";
          fill.style.background =
            typeof sc !== "number" ? "#334155" : sc >= 85 ? "#10b981" : sc >= 70 ? "#f59e0b" : "#ef4444";
        }
        if (val) val.textContent = typeof sc === "number" ? sc.toFixed(0) : "–";
      }

      const list = $("v6-director-issues");
      const countEl = $("v6-issue-count");
      const recs = Array.isArray(report.recommendations) ? report.recommendations : [];
      if (countEl) countEl.textContent = recs.length + " issue(s)";
      if (list) {
        if (recs.length === 0) {
          list.innerHTML = '<div class="v6-status-bar ok">✓ Zero issues — broadcast ready!</div>';
        } else {
          list.innerHTML = recs.map(function (r, idx) {
            const sev = esc(r.severity || "info");
            const frame = Number(r.frame || 0);
            return (
              '<div class="v6-issue-item sev-' + sev + '" data-issue-idx="' + idx + '" data-frame="' + frame + '">' +
                '<div class="v6-issue-meta">' + sev.toUpperCase() + ' · ' + esc(r.code || "CHECK") + ' · Frame ' + frame + '</div>' +
                '<div>' + esc(r.issue || "") + '</div>' +
              '</div>'
            );
          }).join("");
          const items = list.querySelectorAll(".v6-issue-item");
          for (let i = 0; i < items.length; i++) {
            items[i].addEventListener("click", function () {
              const f = parseInt(this.getAttribute("data-frame") || "0", 10);
              if (window.__STUDIO_V5__ && typeof window.__STUDIO_V5__.setFrame === "function") {
                window.__STUDIO_V5__.setFrame(f);
              }
            });
          }
        }
      }
      if (v6.safeOverlayEnabled) syncAndDrawSafeOverlay();
    }

    async function runLayoutCheck() {
      const st = window.__STUDIO_V5__ ? window.__STUDIO_V5__.getState() : { currentFrame: 0 };
      setDrawerStatus("Checking 5% title-safe margins & text layout…", "");
      try {
        const res = await fetch("/api/director/check-layout", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          cache: "no-store",
          body: JSON.stringify({ frame: st.currentFrame || 0, safe_margin_ratio: 0.05 })
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          setDrawerStatus("Layout check failed: " + (data.error || ("HTTP " + res.status)), "err");
          return null;
        }
        v6.layoutReport = data;
        if (!v6.auditReport) renderDirectorReport(data);
        else syncAndDrawSafeOverlay();
        setDrawerStatus(
          "Layout score " + Number(data.layout_score).toFixed(1) + " · " +
          (data.recommendations ? data.recommendations.length : 0) + " issue(s) (" + data.elapsed_ms + "ms)",
          "ok"
        );
        return data;
      } catch (err) {
        setDrawerStatus("Layout check error: " + String((err && err.message) || err), "err");
        return null;
      }
    }

    async function runAudit(opts) {
      opts = opts || {};
      const btn = $("btn-v6-run-audit");
      if (btn) btn.disabled = true;
      setDrawerStatus("Running AI Video Director perceptual + WCAG + layout audit…", "");
      try {
        const res = await fetch("/api/director/audit", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          cache: "no-store",
          body: JSON.stringify(opts)
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          setDrawerStatus("Audit failed: " + (data.error || ("HTTP " + res.status)), "err");
          return null;
        }
        v6.auditReport = data;
        renderDirectorReport(data);
        setDrawerStatus(
          "Broadcast Score " + Number(data.quality_score).toFixed(1) + " (" + data.grade + ") · " +
          data.frames_sampled + " frames audited in " + data.elapsed_ms + "ms",
          "ok"
        );
        return data;
      } catch (err) {
        setDrawerStatus("Audit error: " + String((err && err.message) || err), "err");
        return null;
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function runSelfHeal(opts) {
      opts = opts || {};
      const btn = $("btn-v6-self-heal");
      if (btn) btn.disabled = true;
      setDrawerStatus("AI Director self-healing scene (audit → patch → verify)…", "");
      try {
        const payload = Object.assign({ apply: true, max_iterations: 3 }, opts);
        const res = await fetch("/api/director/self-heal", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          cache: "no-store",
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          setDrawerStatus("Self-heal failed: " + (data.error || ("HTTP " + res.status)), "err");
          return null;
        }
        v6.lastHealReport = data;
        if (data.after_audit) {
          v6.auditReport = data.after_audit;
          renderDirectorReport(data.after_audit);
        }
        setDrawerStatus(
          "Self-Healed: " + Number(data.score_before).toFixed(1) + " " + data.grade_before +
          " → " + Number(data.score_after).toFixed(1) + " " + data.grade_after +
          " (+" + Number(data.score_delta).toFixed(1) + ", " + data.patches_applied_count + " patches)",
          "ok"
        );
        if (data.applied && window.__STUDIO_V5__ && typeof window.__STUDIO_V5__.refreshActiveScene === "function") {
          window.__STUDIO_V5__.refreshActiveScene({ preserveFrame: true, nocache: true });
        }
        return data;
      } catch (err) {
        setDrawerStatus("Self-heal error: " + String((err && err.message) || err), "err");
        return null;
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    function openDirectorDrawer() {
      const dr = $("v6-director-drawer");
      if (!dr) return;
      dr.hidden = false;
      v6.drawerOpen = true;
    }

    function closeDirectorDrawer() {
      const dr = $("v6-director-drawer");
      if (!dr) return;
      dr.hidden = true;
      v6.drawerOpen = false;
    }

    function toggleDirectorDrawer() {
      if (v6.drawerOpen) closeDirectorDrawer();
      else openDirectorDrawer();
    }

    // ================= DOM Mounting =================
    function mountV6UI() {
      // 1. Viewport toolbar: CPU/GPU backend toggle + Safe-Margin toggle
      const vpTools = document.querySelector(".v5-viewport-tools");
      if (vpTools && !$("btn-v6-backend")) {
        const backendBtn = document.createElement("button");
        backendBtn.type = "button";
        backendBtn.id = "btn-v6-backend";
        backendBtn.className = "v6-backend-btn";
        backendBtn.innerHTML = '<span class="v6-backend-dot"></span><span id="v6-backend-label">CPU</span>';
        backendBtn.addEventListener("click", toggleBackend);

        const backendMs = document.createElement("span");
        backendMs.id = "v6-backend-ms";
        backendMs.className = "v5-render-ms";
        backendMs.textContent = "CPU";
        backendMs.title = "Active preview backend and latency";

        const safeBtn = document.createElement("button");
        safeBtn.type = "button";
        safeBtn.id = "btn-v6-safe-overlay";
        safeBtn.className = "v6-safe-btn";
        safeBtn.textContent = "Safe 5%";
        safeBtn.title = "Toggle 5% broadcast title-safe & WCAG violation overlay";
        safeBtn.addEventListener("click", toggleSafeOverlay);

        vpTools.appendChild(backendBtn);
        vpTools.appendChild(backendMs);
        vpTools.appendChild(safeBtn);
      }

      // 2. Canvas overlay inside #v5-canvas-stage
      const stage = $("v5-canvas-stage");
      if (stage && !$("v6-director-overlay")) {
        const ov = document.createElement("canvas");
        ov.id = "v6-director-overlay";
        ov.width = 640;
        ov.height = 360;
        stage.appendChild(ov);
      }

      // 3. Topbar AI Director Drawer button
      const topbarTools = document.querySelector(".v5-topbar-tools");
      if (topbarTools && !$("btn-v6-director")) {
        const dirBtn = document.createElement("button");
        dirBtn.type = "button";
        dirBtn.id = "btn-v6-director";
        dirBtn.className = "v6-director-trigger";
        dirBtn.title = "Open AI Video Director Inspector & Self-Heal Drawer";
        dirBtn.innerHTML = '<span>AI Director</span><span id="v6-director-score-pill" class="v6-score-pill">--</span>';
        dirBtn.addEventListener("click", toggleDirectorDrawer);
        topbarTools.appendChild(dirBtn);
      }

      // 4. Timeline toolbar Beat Sync controls
      const tlCtrl = document.querySelector(".v5-timeline-controls");
      if (tlCtrl && !$("v6-bpm-badge")) {
        const grp = document.createElement("div");
        grp.className = "v6-audio-group";
        grp.innerHTML =
          '<button type="button" class="v5-icon-btn" id="btn-v6-audio-analyze" title="Analyze audio beats with 8ms AVX2 DSP">Beat Sync</button>' +
          '<span id="v6-bpm-badge" class="v6-bpm-badge empty">Beat Grid: off</span>' +
          '<button type="button" class="v5-icon-btn active" id="btn-v6-beat-toggle" title="Toggle beat-grid & 4-band energy overlay">Grid</button>';
        tlCtrl.appendChild(grp);
        const btnAn = $("btn-v6-audio-analyze");
        if (btnAn) btnAn.addEventListener("click", function () { analyzeAudio({}); });
        const btnTg = $("btn-v6-beat-toggle");
        if (btnTg) btnTg.addEventListener("click", toggleBeatOverlay);
      }

      // Re-sync beat overlay when timeline zoom changes
      const zoomSlider = $("timeline-zoom");
      if (zoomSlider) {
        zoomSlider.addEventListener("input", function () { setTimeout(renderBeatOverlay, 30); });
      }
      const zMinus = $("v5-zoom-minus");
      if (zMinus) zMinus.addEventListener("click", function () { setTimeout(renderBeatOverlay, 30); });
      const zPlus = $("v5-zoom-plus");
      if (zPlus) zPlus.addEventListener("click", function () { setTimeout(renderBeatOverlay, 30); });

      // 5. Slide-out AI Director Inspector Drawer
      if (!$("v6-director-drawer")) {
        const drawer = document.createElement("aside");
        drawer.id = "v6-director-drawer";
        drawer.setAttribute("aria-label", "AI Video Director Inspector");
        drawer.hidden = true;
        drawer.innerHTML =
          '<div class="v6-drawer-head">' +
            '<h3>AI Video Director · Studio v6</h3>' +
            '<button type="button" class="v5-icon-btn" id="v6-director-close" aria-label="Close AI Director">✕</button>' +
          '</div>' +
          '<div class="v6-drawer-body">' +
            '<div class="v6-score-card">' +
              '<div id="v6-score-ring" class="v6-score-ring"><span class="num">--</span><span class="grd">IDLE</span></div>' +
              '<div class="v6-pillars">' +
                '<div class="v6-pillar-row"><span>Luminance</span><div class="v6-pillar-bar"><div id="v6-pfill-luminance" class="v6-pillar-fill" style="width:0%"></div></div><span id="v6-pval-luminance">–</span></div>' +
                '<div class="v6-pillar-row"><span>WCAG</span><div class="v6-pillar-bar"><div id="v6-pfill-contrast" class="v6-pillar-fill" style="width:0%"></div></div><span id="v6-pval-contrast">–</span></div>' +
                '<div class="v6-pillar-row"><span>Layout</span><div class="v6-pillar-bar"><div id="v6-pfill-layout" class="v6-pillar-fill" style="width:0%"></div></div><span id="v6-pval-layout">–</span></div>' +
                '<div class="v6-pillar-row"><span>Temporal</span><div class="v6-pillar-bar"><div id="v6-pfill-temporal" class="v6-pillar-fill" style="width:0%"></div></div><span id="v6-pval-temporal">–</span></div>' +
                '<div class="v6-pillar-row"><span>EBU R128</span><div class="v6-pillar-bar"><div id="v6-pfill-audio" class="v6-pillar-fill" style="width:0%"></div></div><span id="v6-pval-audio">–</span></div>' +
              '</div>' +
            '</div>' +
            '<div class="v6-actions-row">' +
              '<button type="button" class="v6-btn" id="btn-v6-run-audit">Audit Scene</button>' +
              '<button type="button" class="v6-btn" id="btn-v6-check-layout">Check Layout</button>' +
              '<button type="button" class="v6-btn v6-btn-heal" id="btn-v6-self-heal">Self-Heal Scene</button>' +
            '</div>' +
            '<label style="display:flex;align-items:center;gap:7px;font-size:11px;color:#cbd5e1;cursor:pointer;">' +
              '<input type="checkbox" id="v6-chk-safe-overlay" /> Show 5% Title-Safe &amp; WCAG Overlay on Canvas' +
            '</label>' +
            '<div id="v6-director-status" class="v6-status-bar">Ready — run Audit Scene or Check Layout.</div>' +
            '<div class="v6-section-label"><span>Detected Issues</span><span id="v6-issue-count">0 issue(s)</span></div>' +
            '<div id="v6-director-issues" class="v6-issues-list"><div class="v6-status-bar">No audit run yet.</div></div>' +
            '<div class="v6-section-label"><span>AVX2 Beat-Locked Audio Sync</span></div>' +
            '<div class="v6-audio-box">' +
              '<div class="v6-audio-row">' +
                '<input id="v6-audio-path" class="v6-input" type="text" placeholder="Optional workspace audio path (or active scene audio)" />' +
                '<button type="button" class="v6-btn" id="btn-v6-drawer-audio">Analyze</button>' +
              '</div>' +
              '<div class="v6-audio-metrics">' +
                '<div class="v6-metric-chip"><b id="v6-m-bpm">--</b><span>BPM</span></div>' +
                '<div class="v6-metric-chip"><b id="v6-m-lufs">--</b><span>LUFS</span></div>' +
                '<div class="v6-metric-chip"><b id="v6-m-beats">--</b><span>B/K</span></div>' +
                '<div class="v6-metric-chip"><b id="v6-m-ms">--</b><span>AVX2</span></div>' +
              '</div>' +
            '</div>' +
          '</div>';
        document.body.appendChild(drawer);

        $("v6-director-close").addEventListener("click", closeDirectorDrawer);
        $("btn-v6-run-audit").addEventListener("click", function () { runAudit({}); });
        $("btn-v6-check-layout").addEventListener("click", function () { runLayoutCheck(); });
        $("btn-v6-self-heal").addEventListener("click", function () { runSelfHeal({ apply: true }); });
        $("v6-chk-safe-overlay").addEventListener("change", function () {
          v6.safeOverlayEnabled = !!this.checked;
          const btn = $("btn-v6-safe-overlay");
          if (btn) btn.classList.toggle("active", v6.safeOverlayEnabled);
          if (v6.safeOverlayEnabled && !v6.layoutReport) runLayoutCheck();
          else syncAndDrawSafeOverlay();
        });
        $("btn-v6-drawer-audio").addEventListener("click", function () {
          const inp = $("v6-audio-path");
          const p = inp ? inp.value.trim() : "";
          analyzeAudio(p ? { path: p } : {});
        });
      }

      document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && v6.drawerOpen) {
          closeDirectorDrawer();
        }
      });

      updateBackendUI();
      // Gently fetch any already-loaded audio telemetry without triggering errors
      loadAudioTelemetry();
    }

    window.__STUDIO_V6__ = {
      getBackend: function () { return v6.backend; },
      setBackend: setBackend,
      toggleBackend: toggleBackend,
      onFrameRendered: onFrameRendered,
      analyzeAudio: analyzeAudio,
      loadAudioTelemetry: loadAudioTelemetry,
      toggleBeatOverlay: toggleBeatOverlay,
      renderBeatOverlay: renderBeatOverlay,
      runLayoutCheck: runLayoutCheck,
      runAudit: runAudit,
      runSelfHeal: runSelfHeal,
      toggleSafeOverlay: toggleSafeOverlay,
      openDirectorDrawer: openDirectorDrawer,
      closeDirectorDrawer: closeDirectorDrawer,
      getState: function () {
        return {
          backend: v6.backend,
          lastBackend: v6.lastBackend,
          lastRenderMs: v6.lastRenderMs,
          beatOverlayEnabled: v6.beatOverlayEnabled,
          safeOverlayEnabled: v6.safeOverlayEnabled,
          drawerOpen: v6.drawerOpen,
          hasAudioTelemetry: !!v6.audioTelemetry,
          bpm: v6.audioTelemetry ? v6.audioTelemetry.bpm : null,
          auditScore: v6.auditReport ? v6.auditReport.quality_score : null,
          auditGrade: v6.auditReport ? v6.auditReport.grade : null,
          layoutScore: v6.layoutReport ? v6.layoutReport.layout_score : null
        };
      }
    };

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", mountV6UI);
    } else {
      mountV6UI();
    }
  })();
"""
