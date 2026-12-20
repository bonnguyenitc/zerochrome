#!/usr/bin/env python3
"""Studio v5 interactive frontend assets (CSS + HTML fragments + JS module).

Imported by `studio/build-studio.py` and embedded deterministically into
`studio/index.html`. Keeping the v5 UI here keeps build-studio.py readable and
regeneration byte-identical.
"""

from __future__ import annotations

V5_STYLES = r"""
    /* ================= STUDIO V5 ADDITIONS ================= */
    .v5-topbar-tools {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      margin-left: auto;
      margin-right: 8px;
    }
    .v5-select, .v5-input {
      background: #101521;
      color: var(--text-primary, #e5e7eb);
      border: 1px solid rgba(148, 163, 184, 0.35);
      border-radius: 6px;
      padding: 4px 7px;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
    }
    .v5-btn, .v5-icon-btn {
      background: #131928;
      color: var(--text-primary, #e5e7eb);
      border: 1px solid rgba(148, 163, 184, 0.32);
      border-radius: 6px;
      padding: 4px 8px;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
      cursor: pointer;
      transition: background 0.12s ease, border-color 0.12s ease;
      white-space: nowrap;
    }
    .v5-btn:hover, .v5-icon-btn:hover { background: #1b2438; border-color: rgba(34, 211, 238, 0.55); }
    .v5-btn.active, .v5-icon-btn.active { background: rgba(34, 211, 238, 0.22); border-color: #22d3ee; color: #a5f3fc; }
    .v5-status-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 8px;
      border-radius: 999px;
      background: rgba(124, 58, 237, 0.14);
      border: 1px solid rgba(124, 58, 237, 0.4);
      font-family: var(--font-mono, monospace);
      font-size: 10px;
      color: #c4b5fd;
      white-space: nowrap;
    }
    .v5-status-pill.online { background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.5); color: #6ee7b7; }
    .v5-status-pill.error { background: rgba(239, 68, 68, 0.18); border-color: rgba(239, 68, 68, 0.55); color: #fca5a5; }

    .viewport-wrapper.v5-live-on #studio-video { display: none !important; }
    .v5-canvas-stage {
      position: absolute;
      inset: 0;
      display: none;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      z-index: 2;
      touch-action: none;
    }
    .viewport-wrapper.v5-live-on .v5-canvas-stage { display: flex; }
    .v5-canvas-stage.checkerboard-on {
      background-color: #1a2030;
      background-image:
        linear-gradient(45deg, #2a3346 25%, transparent 25%),
        linear-gradient(-45deg, #2a3346 25%, transparent 25%),
        linear-gradient(45deg, transparent 75%, #2a3346 75%),
        linear-gradient(-45deg, transparent 75%, #2a3346 75%);
      background-size: 20px 20px;
      background-position: 0 0, 0 10px, 10px -10px, -10px 0;
    }
    .v5-canvas-stage.hand-tool { cursor: grab; }
    .v5-canvas-stage.hand-tool.dragging { cursor: grabbing; }
    #studio-live-canvas {
      max-width: 100%;
      max-height: 100%;
      width: auto;
      height: auto;
      display: block;
      transform-origin: center center;
      will-change: transform;
      background: transparent;
      box-shadow: 0 0 0 1px rgba(148, 163, 184, 0.18);
    }
    .v5-viewport-tools {
      position: absolute;
      right: 10px;
      bottom: 10px;
      display: flex;
      align-items: center;
      gap: 4px;
      z-index: 6;
      background: rgba(8, 11, 18, 0.78);
      border: 1px solid rgba(148, 163, 184, 0.25);
      border-radius: 8px;
      padding: 4px 6px;
      backdrop-filter: blur(8px);
    }
    .v5-viewport-tools button {
      background: rgba(24, 32, 50, 0.9);
      color: #e5e7eb;
      border: 1px solid rgba(148, 163, 184, 0.25);
      border-radius: 5px;
      min-width: 24px;
      height: 22px;
      cursor: pointer;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
    }
    .v5-viewport-tools button.active { background: rgba(34, 211, 238, 0.25); border-color: #22d3ee; }
    .v5-viewport-tools .v5-readout { font-family: var(--font-mono, monospace); font-size: 10px; color: #93c5fd; }
    .v5-viewport-tools .v5-render-ms { font-family: var(--font-mono, monospace); font-size: 10px; color: #6ee7b7; min-width: 56px; text-align: right; }
    .v5-audio-meter {
      position: absolute;
      left: 10px;
      bottom: 10px;
      width: 96px;
      height: 6px;
      background: rgba(8, 11, 18, 0.8);
      border: 1px solid rgba(148, 163, 184, 0.25);
      border-radius: 4px;
      overflow: hidden;
      z-index: 6;
    }
    #v5-audio-meter-fill {
      height: 100%;
      width: 0%;
      background: linear-gradient(90deg, #22d3ee, #34d399);
      transition: width 0.06s linear;
    }

    /* timeline v5 */
    .v5-timeline-body { grid-template-columns: 176px minmax(0, 1fr) !important; overflow-y: auto !important; }
    .v5-track-headers { display: flex !important; flex-direction: column; }
    .v5-track-headers .ruler-corner { height: 26px; flex: 0 0 26px; }
    .v5-track-header {
      height: 28px;
      flex: 0 0 28px;
      display: flex;
      align-items: center;
      gap: 5px;
      padding: 0 6px;
      border-bottom: 1px solid rgba(34, 42, 58, 0.72);
      box-sizing: border-box;
    }
    .v5-track-header .track-code { width: 26px; height: 18px; font-size: 9px; }
    .v5-track-header .track-name { flex: 1; min-width: 0; font-size: 10.5px; }
    .v5-track-actions { display: flex; gap: 2px; }
    .v5-ms-btn {
      width: 18px;
      height: 18px;
      border-radius: 4px;
      border: 1px solid rgba(148, 163, 184, 0.3);
      background: #131928;
      color: #94a3b8;
      font-family: var(--font-mono, monospace);
      font-size: 9px;
      font-weight: 700;
      cursor: pointer;
      padding: 0;
    }
    .v5-ms-btn.mute-on { background: rgba(239, 68, 68, 0.35); border-color: #f87171; color: #fecaca; }
    .v5-ms-btn.solo-on { background: rgba(245, 158, 11, 0.35); border-color: #fbbf24; color: #fef3c7; }
    .v5-lanes {
      position: relative !important;
      display: block !important;
      overflow-x: auto !important;
      overflow-y: hidden !important;
      cursor: crosshair;
      user-select: none;
      touch-action: none;
    }
    #v5-timeline-inner { position: relative; min-height: 100%; display: flex; flex-direction: column; }
    .v5-lanes .time-ruler { position: relative; height: 26px; flex: 0 0 26px; background: #101521; border-bottom: 1px solid var(--border, #1f2937); overflow: hidden; }
    .v5-lane-stack { display: flex; flex-direction: column; }
    .v5-track-lane {
      position: relative;
      height: 28px;
      flex: 0 0 28px;
      border-bottom: 1px solid rgba(34, 42, 58, 0.72);
      background: rgba(15, 20, 30, 0.45);
      box-sizing: border-box;
    }
    .v5-track-lane.v5-track-dim { opacity: 0.32; }
    .v5-track-lane.v5-track-solo { box-shadow: inset 0 0 0 1px rgba(251, 191, 36, 0.35); }
    .v5-clip {
      position: absolute;
      top: 4px;
      bottom: 4px;
      border-radius: 5px;
      padding: 0 5px;
      display: flex;
      align-items: center;
      overflow: hidden;
      cursor: pointer;
      border: 1px solid rgba(124, 58, 237, 0.55);
      background: rgba(124, 58, 237, 0.25);
      color: #ede9fe;
      font-family: var(--font-mono, monospace);
      font-size: 9.5px;
      white-space: nowrap;
      box-sizing: border-box;
      min-width: 2px;
    }
    .v5-clip[data-kind="caption"] { background: rgba(236, 72, 153, 0.25); border-color: rgba(236, 72, 153, 0.6); color: #fbcfe8; }
    .v5-clip[data-kind="audio"] { background: rgba(16, 185, 129, 0.22); border-color: rgba(16, 185, 129, 0.6); color: #a7f3d0; }
    .v5-clip[data-kind="transition"] { background: rgba(245, 158, 11, 0.24); border-color: rgba(245, 158, 11, 0.6); color: #fde68a; }
    .v5-clip[data-kind="effect"] { background: rgba(56, 189, 248, 0.18); border-color: rgba(56, 189, 248, 0.55); color: #bae6fd; }
    .v5-clip.active { border-color: #ffffff !important; box-shadow: 0 0 0 1px rgba(255,255,255,0.35) inset, 0 0 10px rgba(34, 211, 238, 0.35); z-index: 4; }
    .v5-workarea-region {
      position: absolute;
      top: 0;
      bottom: 0;
      background: rgba(34, 211, 238, 0.11);
      border-left: 1px solid rgba(34, 211, 238, 0.7);
      border-right: 1px solid rgba(34, 211, 238, 0.7);
      pointer-events: none;
      z-index: 2;
    }
    .v5-io-marker {
      position: absolute;
      top: 0;
      bottom: 0;
      width: 1px;
      pointer-events: none;
      z-index: 8;
    }
    .v5-io-marker.in { background: #34d399; }
    .v5-io-marker.out { background: #f59e0b; }
    .v5-marker {
      position: absolute;
      top: 0;
      width: 9px;
      height: 11px;
      margin-left: -4px;
      background: #f472b6;
      clip-path: polygon(0 0, 100% 0, 100% 100%, 50% 72%, 0 100%);
      cursor: pointer;
      z-index: 10;
      pointer-events: auto;
    }
    .v5-timeline-controls {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      margin-left: 12px;
    }
    .v5-timeline-controls input[type="range"] { width: 100px; accent-color: #22d3ee; }
    .v5-duration { font-family: var(--font-mono, monospace); font-size: 10.5px; color: #93c5fd; white-space: nowrap; }
    .v5-io-readout { font-family: var(--font-mono, monospace); font-size: 10px; color: #a7f3d0; white-space: nowrap; }
    .v5-tooltip {
      position: fixed;
      z-index: 9999;
      pointer-events: none;
      background: rgba(8, 11, 18, 0.94);
      border: 1px solid rgba(34, 211, 238, 0.5);
      border-radius: 6px;
      padding: 4px 7px;
      font-family: var(--font-mono, monospace);
      font-size: 10px;
      color: #e5e7eb;
      max-width: 360px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      display: none;
    }

    /* props inspector */
    .v5-props-inspector-wrap { margin-top: 10px; border-top: 1px solid rgba(148, 163, 184, 0.18); padding-top: 8px; }
    .v5-props-inspector { display: flex; flex-direction: column; gap: 6px; }
    .v5-props-valid { font-family: var(--font-mono, monospace); font-size: 10px; color: #6ee7b7; }
    .v5-props-valid.invalid { color: #fca5a5; }
    .ps-fieldset { border: 1px solid rgba(148, 163, 184, 0.22); border-radius: 6px; padding: 6px 8px 8px; margin: 0; }
    .ps-fieldset > legend { font-family: var(--font-mono, monospace); font-size: 10.5px; color: #93c5fd; padding: 0 4px; display: flex; align-items: center; gap: 4px; }
    .ps-toggle { background: none; border: none; color: #93c5fd; cursor: pointer; font-size: 10px; padding: 0 2px; }
    .ps-children { display: flex; flex-direction: column; gap: 6px; margin-top: 2px; }
    .ps-children.collapsed { display: none; }
    .ps-field { display: flex; flex-direction: column; gap: 2px; }
    .ps-field > label, .ps-label { font-family: var(--font-mono, monospace); font-size: 10px; color: #cbd5e1; display: flex; gap: 4px; align-items: center; flex-wrap: wrap; }
    .ps-field input[type="text"], .ps-field input[type="number"], .ps-field textarea, .ps-field select {
      width: 100%;
      box-sizing: border-box;
      background: #0b1018;
      color: #e5e7eb;
      border: 1px solid rgba(148, 163, 184, 0.3);
      border-radius: 5px;
      padding: 4px 6px;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
    }
    .ps-field textarea { min-height: 52px; resize: vertical; }
    .ps-field input[type="color"] { width: 34px; height: 24px; padding: 0; border: 1px solid rgba(148,163,184,0.3); background: #0b1018; border-radius: 4px; }
    .ps-color-row { display: flex; gap: 5px; align-items: center; }
    .ps-color-row input[type="text"] { flex: 1; }
    .ps-number-row { display: flex; gap: 6px; align-items: center; }
    .ps-number-row input[type="number"] { flex: 0 0 88px; }
    .ps-number-row input[type="range"] { flex: 1; accent-color: #22d3ee; }
    .ps-check { display: flex; align-items: center; gap: 5px; }
    .ps-array { border: 1px dashed rgba(148, 163, 184, 0.25); border-radius: 6px; padding: 5px 6px; display: flex; flex-direction: column; gap: 4px; }
    .ps-array-head { display: flex; align-items: center; justify-content: space-between; gap: 4px; font-family: var(--font-mono, monospace); font-size: 10px; color: #93c5fd; }
    .ps-array-item { display: flex; align-items: flex-start; gap: 4px; border-left: 2px solid rgba(56, 189, 248, 0.35); padding-left: 5px; }
    .ps-array-item .ps-field { flex: 1; min-width: 0; }
    .ps-array-btns { display: flex; gap: 2px; flex-shrink: 0; }
    .ps-mini-btn { background: #131928; border: 1px solid rgba(148,163,184,0.28); color: #cbd5e1; border-radius: 4px; font-family: var(--font-mono, monospace); font-size: 9.5px; padding: 1px 4px; cursor: pointer; }
    .ps-matrix { display: grid; gap: 3px; }
    .ps-matrix input { width: 100%; text-align: center; padding: 2px 3px; }
    .ps-error { color: #fca5a5; font-family: var(--font-mono, monospace); font-size: 9.5px; margin-top: 1px; }
    .ps-summary-errors { margin-top: 4px; display: flex; flex-direction: column; gap: 2px; }

    /* modals */
    .v5-modal[hidden] { display: none !important; }
    .v5-modal {
      position: fixed;
      inset: 0;
      z-index: 10000;
      background: rgba(2, 4, 10, 0.72);
      backdrop-filter: blur(4px);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 20px;
    }
    .v5-modal-card {
      width: min(600px, 100%);
      max-height: 86vh;
      overflow: auto;
      background: #0d1220;
      border: 1px solid rgba(124, 58, 237, 0.5);
      border-radius: 12px;
      padding: 14px 16px 16px;
      box-shadow: 0 24px 80px rgba(0, 0, 0, 0.7);
      color: #e5e7eb;
      font-family: var(--font-sans, system-ui, sans-serif);
    }
    .v5-modal-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
    .v5-modal-head h2 { margin: 0; font-size: 14px; letter-spacing: 0.03em; }
    .v5-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; }
    .v5-form-grid label { display: flex; flex-direction: column; gap: 3px; font-family: var(--font-mono, monospace); font-size: 10px; color: #94a3b8; }
    .v5-form-grid input, .v5-form-grid select {
      background: #0b1018;
      color: #e5e7eb;
      border: 1px solid rgba(148, 163, 184, 0.3);
      border-radius: 5px;
      padding: 5px 6px;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
    }
    .v5-form-grid .v5-check { flex-direction: row; align-items: center; gap: 6px; margin-top: 16px; }
    .v5-form-grid .v5-check input { width: auto; }
    .v5-modal-actions { display: flex; gap: 8px; margin-top: 12px; }
    .v5-primary-btn, .v5-danger-btn {
      border-radius: 6px;
      padding: 6px 12px;
      font-family: var(--font-mono, monospace);
      font-size: 11px;
      font-weight: 700;
      cursor: pointer;
      border: 1px solid transparent;
    }
    .v5-primary-btn { background: linear-gradient(135deg, #7c3aed, #2563eb); color: white; }
    .v5-primary-btn:disabled { opacity: 0.5; cursor: default; }
    .v5-danger-btn { background: rgba(239, 68, 68, 0.2); border-color: rgba(239, 68, 68, 0.6); color: #fca5a5; }
    .v5-danger-btn:disabled { opacity: 0.4; cursor: default; }
    .v5-progress-row { display: flex; align-items: center; gap: 8px; margin-top: 12px; }
    .v5-progress-row progress { flex: 1; height: 12px; accent-color: #22d3ee; }
    #render-percent { font-family: var(--font-mono, monospace); font-size: 11px; min-width: 48px; text-align: right; }
    .v5-render-status { font-family: var(--font-mono, monospace); font-size: 10.5px; color: #94a3b8; margin-top: 6px; min-height: 14px; }
    .v5-render-output { margin-top: 10px; display: flex; flex-direction: column; gap: 6px; }
    .v5-render-output a { color: #22d3ee; font-family: var(--font-mono, monospace); font-size: 11px; }
    .v5-render-output img, .v5-render-output video { max-width: 100%; max-height: 240px; border-radius: 6px; border: 1px solid rgba(148,163,184,0.25); }
    #command-palette .v5-modal-card { width: min(520px, 100%); }
    #command-palette-input { width: 100%; box-sizing: border-box; margin-bottom: 8px; }
    .v5-cmd-list { display: flex; flex-direction: column; gap: 2px; max-height: 320px; overflow: auto; }
    .v5-cmd-item { padding: 6px 8px; border-radius: 5px; font-family: var(--font-mono, monospace); font-size: 11px; cursor: pointer; display: flex; justify-content: space-between; gap: 8px; }
    .v5-cmd-item.selected, .v5-cmd-item:hover { background: rgba(34, 211, 238, 0.18); color: #a5f3fc; }
    .v5-cmd-item .hint { color: #64748b; font-size: 10px; }
    #shortcuts-modal .v5-modal-card { width: min(520px, 100%); }
    .v5-shortcut-grid { display: grid; grid-template-columns: auto 1fr; gap: 5px 12px; font-family: var(--font-mono, monospace); font-size: 11px; }
    .v5-shortcut-grid kbd { background: #131928; border: 1px solid rgba(148,163,184,0.35); border-radius: 4px; padding: 1px 5px; color: #a5f3fc; justify-self: start; }
    .v5-shortcut-grid span { color: #cbd5e1; }
"""

V5_TOPBAR_HTML = r"""
      <div class="v5-topbar-tools" aria-label="Studio v5 Tools">
        <select id="composition-switcher" class="v5-select" title="Composition / Folder" aria-label="Composition Switcher">
          <option value="">Loading compositions…</option>
        </select>
        <span id="v5-server-status" class="v5-status-pill" title="Studio v5 server status">V5 · offline</span>
        <button type="button" class="v5-btn" id="btn-open-render" title="Open Render Job Modal (R)">Render</button>
        <button type="button" class="v5-btn" id="btn-command-palette" title="Command Palette (Ctrl/Cmd+K)">⌘K</button>
        <button type="button" class="v5-btn" id="btn-shortcuts" title="Keyboard Shortcuts (?)">?</button>
      </div>
"""

V5_VIEWPORT_HTML = r"""
          <div class="v5-canvas-stage" id="v5-canvas-stage" aria-label="Live native preview canvas stage">
            <canvas id="studio-live-canvas" width="640" height="360" title="Live preview frame (native Rattle render)"></canvas>
          </div>
          <div class="v5-viewport-tools" role="toolbar" aria-label="Canvas pan and zoom">
            <button type="button" id="btn-hand" title="Hand tool: pan canvas (middle mouse / Space+drag)">✋</button>
            <button type="button" id="btn-zoom-out" title="Zoom canvas out">−</button>
            <span class="v5-readout" id="v5-canvas-zoom">100%</span>
            <button type="button" id="btn-zoom-in" title="Zoom canvas in">+</button>
            <button type="button" id="btn-fit" title="Fit canvas to view">Fit</button>
            <button type="button" id="btn-checker" title="Toggle checkerboard transparency backdrop (H)">▦</button>
            <span class="v5-render-ms" id="v5-render-ms" title="Last live frame render time">-- ms</span>
          </div>
          <div class="v5-audio-meter" id="v5-audio-meter" title="WebAudio RMS level meter"><div id="v5-audio-meter-fill"></div></div>
"""

V5_PROPS_HTML = r"""
          <div class="v5-props-inspector-wrap">
            <div class="section-header">
              <span class="section-title">Props Inspector (JSON Schema · zod-types)</span>
              <span id="props-validation-summary" class="v5-props-valid">valid</span>
            </div>
            <div id="props-inspector" class="v5-props-inspector" aria-label="Recursive composition props inspector"></div>
            <div id="props-validation-errors" class="ps-summary-errors"></div>
          </div>
"""

V5_TIMELINE_TOOLBAR_HTML = r"""
        <div class="v5-timeline-controls" aria-label="Timeline zoom and work area controls">
          <span class="v5-duration" id="v5-duration-label">-- frames</span>
          <button type="button" class="v5-icon-btn" id="v5-zoom-minus" title="Zoom timeline out">−</button>
          <input type="range" id="timeline-zoom" min="0.5" max="20" step="0.5" value="4" aria-label="Timeline zoom (px per frame)" />
          <button type="button" class="v5-icon-btn" id="v5-zoom-plus" title="Zoom timeline in">+</button>
          <span class="v5-io-readout" id="v5-zoom-readout">4 px/f</span>
          <span class="v5-io-readout" id="v5-in-readout">I –</span>
          <span class="v5-io-readout" id="v5-out-readout">O –</span>
          <button type="button" class="v5-icon-btn" id="btn-set-in" title="Set work-area in point (I)">Set I</button>
          <button type="button" class="v5-icon-btn" id="btn-set-out" title="Set work-area out point (O)">Set O</button>
          <button type="button" class="v5-icon-btn" id="btn-clear-io" title="Clear work area (Alt+I / Alt+O / Shift+Backspace)">Clear I/O</button>
        </div>
"""

V5_MODALS_HTML = r"""
  <div id="render-modal" class="v5-modal" role="dialog" aria-modal="true" aria-labelledby="render-modal-title" hidden>
    <div class="v5-modal-card">
      <div class="v5-modal-head">
        <h2 id="render-modal-title">Render Job (Native Rattle → ffmpeg)</h2>
        <button type="button" class="v5-icon-btn" id="render-close-btn" aria-label="Close render modal">✕</button>
      </div>
      <div class="v5-form-grid">
        <label>Mode
          <select id="render-mode">
            <option value="video">video</option>
            <option value="still">still</option>
          </select>
        </label>
        <label>Codec
          <select id="render-codec">
            <option value="h264">h264</option>
            <option value="vp9">vp9</option>
            <option value="prores">prores</option>
          </select>
        </label>
        <label>CRF (0–63)
          <input id="render-crf" type="number" min="0" max="63" value="23" />
        </label>
        <label>Scale
          <select id="render-scale">
            <option value="0.5">0.5×</option>
            <option value="1" selected>1×</option>
            <option value="2">2×</option>
          </select>
        </label>
        <label>Start frame
          <input id="render-start" type="number" min="0" value="0" />
        </label>
        <label>End frame
          <input id="render-end" type="number" min="1" value="30" />
        </label>
        <label>Pixel format
          <select id="render-pixfmt">
            <option value="yuv420p">yuv420p</option>
            <option value="yuv422p10le">yuv422p10le</option>
            <option value="rgb24">rgb24</option>
          </select>
        </label>
        <label class="v5-check"><input id="render-muted" type="checkbox" /> Muted (no audio track)</label>
      </div>
      <div class="v5-modal-actions">
        <button type="button" class="v5-primary-btn" id="render-start-btn">Start Render</button>
        <button type="button" class="v5-danger-btn" id="render-cancel-btn" disabled>Cancel Job</button>
      </div>
      <div class="v5-progress-row">
        <progress id="render-progress" max="100" value="0"></progress>
        <span id="render-percent">0%</span>
      </div>
      <div id="render-status" class="v5-render-status" role="status" aria-live="polite">Idle</div>
      <div class="v5-render-output">
        <a id="render-download" href="#" download hidden>Download</a>
        <img id="render-preview-img" alt="Rendered still preview" hidden />
        <video id="render-preview-video" controls playsinline hidden></video>
      </div>
    </div>
  </div>

  <div id="command-palette" class="v5-modal" role="dialog" aria-modal="true" aria-labelledby="command-palette-title" hidden>
    <div class="v5-modal-card">
      <div class="v5-modal-head">
        <h2 id="command-palette-title">Command Palette</h2>
        <button type="button" class="v5-icon-btn" id="command-palette-close" aria-label="Close command palette">✕</button>
      </div>
      <input id="command-palette-input" class="v5-input" type="search" placeholder="Type a command… (Enter to run, Esc to close)" aria-label="Search commands" />
      <div id="command-palette-list" class="v5-cmd-list" role="listbox"></div>
    </div>
  </div>

  <div id="shortcuts-modal" class="v5-modal" role="dialog" aria-modal="true" aria-labelledby="shortcuts-modal-title" hidden>
    <div class="v5-modal-card">
      <div class="v5-modal-head">
        <h2 id="shortcuts-modal-title">Keyboard Shortcuts &amp; NLE Controls</h2>
        <button type="button" class="v5-icon-btn" id="shortcuts-close-btn" aria-label="Close shortcuts">✕</button>
      </div>
      <div class="v5-shortcut-grid">
        <kbd>Space</kbd><span>Play / Pause live preview (rAF clock, skips frames to stay real-time)</span>
        <kbd>J</kbd><span>Shuttle backward: -1× then -2× on repeat</span>
        <kbd>K</kbd><span>Stop / pause and keep playhead</span>
        <kbd>L</kbd><span>Shuttle forward: 1× then 2× on repeat</span>
        <kbd>← / →</kbd><span>Step -1 / +1 frame (Shift: ±10 frames)</span>
        <kbd>Home / End</kbd><span>Jump to in-point / 0 and out-point-1 / last frame</span>
        <kbd>I / O</kbd><span>Set work-area In / Out point (swaps if crossed)</span>
        <kbd>Alt+I / Alt+O</kbd><span>Clear In / Out point (Shift+Backspace clears both)</span>
        <kbd>M</kbd><span>Master mute (WebAudio GainNode + video)</span>
        <kbd>H</kbd><span>Toggle checkerboard transparency backdrop</span>
        <kbd>R</kbd><span>Open Render modal</span>
        <kbd>Ctrl/Cmd+M</kbd><span>Add timeline marker at playhead</span>
        <kbd>Ctrl/Cmd+K</kbd><span>Open command palette</span>
        <kbd>?</kbd><span>Toggle this shortcut help modal</span>
        <kbd>Esc</kbd><span>Close open modal / palette / help (does not cancel jobs)</span>
        <kbd>Ctrl/Cmd+wheel</kbd><span>Zoom timeline around cursor (0.5–20 px/frame)</span>
        <kbd>Drag timeline</kbd><span>Scrub live canvas frames (AbortController cancels stale frames)</span>
        <kbd>Middle-drag / Hand</kbd><span>Pan canvas · buttons zoom 25%–400% · Fit resets</span>
      </div>
    </div>
  </div>
  <div id="v5-tooltip" class="v5-tooltip" role="tooltip"></div>
"""

V5_JS = r"""
  (function () {
    "use strict";

    const $ = function (id) { return document.getElementById(id); };
    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
    function escapeHtml(str) {
      return String(str == null ? "" : str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }
    function escapeAttr(str) { return escapeHtml(str).replace(/'/g, "&#39;"); }
    function deepClone(obj) { try { return JSON.parse(JSON.stringify(obj)); } catch (_) { return {}; } }
    function pad(n, w) { return String(Math.max(0, Math.floor(n))).padStart(w, "0"); }
    function formatClock(seconds) {
      const s = Math.max(0, seconds);
      const m = Math.floor(s / 60);
      const sec = Math.floor(s % 60);
      const cs = Math.floor((s - Math.floor(s)) * 100 + 1e-4);
      return pad(m, 2) + ":" + pad(sec, 2) + "." + pad(cs, 2);
    }

    const state = {
      online: false,
      timeline: null,
      sceneSha: "",
      pathRel: null,
      width: 640,
      height: 360,
      fps: 30,
      duration: 120,
      maxFrame: 0,
      currentFrame: 0,
      inPoint: null,
      outPoint: null,
      markers: [],
      pxPerFrame: 4,
      playing: false,
      playbackRate: 1,
      loopEnabled: true,
      loopLastTs: 0,
      lastTickerTs: 0,
      playFraction: 0,
      masterMuted: false,
      mutedTracks: new Set(),
      soloTracks: new Set(),
      canvasZoom: 1,
      panX: 0,
      panY: 0,
      handTool: false,
      checkerboard: false,
      spaceHeld: false,
      lastFrameImageData: null,
      lastCanvasSize: { w: 0, h: 0 },
      lastRenderedFrame: -1,
      lastRenderMs: null,
      lastError: null,
      propsSchema: null,
      propsDefaults: {},
      currentProps: {},
      propsDirty: false,
      propsValid: true,
      propsErrors: [],
      propsPreviewCount: 0,
      propsValidationCount: 0,
      activeJobId: null,
      jobSource: null,
      compositions: [],
      hmrConnected: false,
      hmrLastEventAt: 0,
      activeTimelineDrag: false,
      lastSessionId: Math.random().toString(36).slice(2)
    };

    // ================= LIVE FRAME CANVAS =================
    let liveAbort = null;
    let liveSeq = 0;

    function paintFrameImageData(img) {
      const canvas = $("studio-live-canvas");
      if (!canvas || !img) return;
      if (canvas.width !== img.width) canvas.width = img.width;
      if (canvas.height !== img.height) canvas.height = img.height;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      if (state.checkerboard) {
        const tile = 12;
        for (let y = 0; y < canvas.height; y += tile) {
          for (let x = 0; x < canvas.width; x += tile) {
            ctx.fillStyle = ((Math.floor(x / tile) + Math.floor(y / tile)) % 2 === 0) ? "#1f2637" : "#2b3448";
            ctx.fillRect(x, y, tile, tile);
          }
        }
        try {
          const off = document.createElement("canvas");
          off.width = img.width; off.height = img.height;
          off.getContext("2d").putImageData(img, 0, 0);
          ctx.save();
          ctx.globalAlpha = 0.86;
          ctx.drawImage(off, 0, 0);
          ctx.restore();
        } catch (_) { ctx.putImageData(img, 0, 0); }
      } else {
        ctx.putImageData(img, 0, 0);
      }
    }

    function drawRawFrame(bytes, w, h) {
      const canvas = $("studio-live-canvas");
      if (!canvas || !(w > 0) || !(h > 0)) return;
      if (bytes.length >= 4 && bytes[0] === 0x89 && bytes[1] === 0x50) {
        // PNG fallback path (if server returned PNG)
        try {
          const blob = new Blob([bytes], { type: "image/png" });
          if (window.createImageBitmap) {
            window.createImageBitmap(blob).then(function (bmp) {
              canvas.width = bmp.width; canvas.height = bmp.height;
              const ctx = canvas.getContext("2d");
              ctx.drawImage(bmp, 0, 0);
              state.lastFrameImageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
            }).catch(function () {});
          }
        } catch (_) {}
        return;
      }
      const expected = w * h * 3;
      if (bytes.length < expected) return;
      const img = new ImageData(w, h);
      const d = img.data;
      for (let i = 0, j = 0; i < expected; i += 3, j += 4) {
        d[j] = bytes[i];
        d[j + 1] = bytes[i + 1];
        d[j + 2] = bytes[i + 2];
        d[j + 3] = 255;
      }
      state.lastFrameImageData = img;
      state.lastCanvasSize = { w: w, h: h };
      paintFrameImageData(img);
    }

    async function requestLiveFrame(frame, opts) {
      if (!state.online) return;
      opts = opts || {};
      const targetFrame = clamp(Math.round(frame), 0, Math.max(0, state.maxFrame));
      if (liveAbort) { try { liveAbort.abort(); } catch (_) {} }
      const ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
      liveAbort = ctrl;
      const seq = ++liveSeq;
      const hasProps = state.propsSchema && state.currentProps && Object.keys(state.currentProps).length > 0;
      const v6Backend = (window.__STUDIO_V6__ && typeof window.__STUDIO_V6__.getBackend === "function")
        ? window.__STUDIO_V6__.getBackend()
        : "cpu";
      try {
        let res;
        if (opts.fetchOnly || hasProps) {
          const payload = { frame: targetFrame, nocache: !!opts.nocache };
          if (hasProps) payload.props = state.currentProps;
          if (opts.w) payload.w = opts.w;
          if (opts.h) payload.h = opts.h;
          if (v6Backend === "gpu") payload.backend = "gpu";
          res = await fetch("/api/live-frame", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            cache: "no-store",
            signal: ctrl ? ctrl.signal : undefined,
            body: JSON.stringify(payload)
          });
        } else {
          const q = new URLSearchParams();
          q.set("f", String(targetFrame));
          if (state.sceneSha) q.set("scene_sha", state.sceneSha);
          if (opts.nocache) q.set("nocache", "1");
          if (opts.w) q.set("w", String(opts.w));
          if (opts.h) q.set("h", String(opts.h));
          if (v6Backend === "gpu") q.set("backend", "gpu");
          res = await fetch("/api/live-frame?" + q.toString(), {
            cache: "no-store",
            signal: ctrl ? ctrl.signal : undefined
          });
        }
        if (!res.ok) {
          let msg = "HTTP " + res.status;
          try { msg += ": " + (await res.text()).slice(0, 220); } catch (_) {}
          state.lastError = msg;
          return;
        }
        const buf = await res.arrayBuffer();
        if (seq !== liveSeq) return;
        const w = parseInt(res.headers.get("X-Frame-Width") || "0", 10);
        const h = parseInt(res.headers.get("X-Frame-Height") || "0", 10);
        const idx = parseInt(res.headers.get("X-Frame-Index") || String(targetFrame), 10);
        const rms = parseFloat(res.headers.get("X-Render-Ms") || "0");
        const hdrBackend = res.headers.get("X-Render-Backend") || v6Backend;
        drawRawFrame(new Uint8Array(buf), w, h);
        state.lastRenderMs = isNaN(rms) ? null : rms;
        state.lastRenderedFrame = idx;
        const msEl = $("v5-render-ms");
        if (msEl) {
          msEl.textContent = (isNaN(rms) ? "?" : rms.toFixed(1)) + " ms";
        }
        if (window.__STUDIO_V6__ && typeof window.__STUDIO_V6__.onFrameRendered === "function") {
          window.__STUDIO_V6__.onFrameRendered(hdrBackend, isNaN(rms) ? null : rms, w, h);
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;
        state.lastError = String((err && err.message) || err);
      }
    }

    function setLiveModeActive() {
      try { document.documentElement.classList.add("v5-live-active"); } catch (_) {}
    }

    function guardLegacyVideo() {
      const video = $("studio-video");
      if (!video) return;
      function resyncTransportFromLiveState() {
        if (!state.online) return;
        try { if (!video.paused) video.pause(); } catch (_) {}
        updateFrameReadouts();
        updatePlayPauseUI();
        updateMuteUI();
      }
      ["play", "pause", "ended", "timeupdate", "durationchange", "loadedmetadata", "seeked", "volumechange", "ratechange"].forEach(function (evt) {
        video.addEventListener(evt, resyncTransportFromLiveState);
      });
    }

    // ================= FRAME STATE / TRANSPORT =================
    function updateFrameReadouts() {
      const f = state.currentFrame;
      const sec = f / Math.max(1, state.fps);
      const totalClock = formatClock(state.duration / Math.max(1, state.fps));
      const tcFrame = $("tc-frame");
      if (tcFrame) tcFrame.textContent = pad(f, 3);
      const tcTotal = $("tc-total");
      if (tcTotal) tcTotal.textContent = String(state.duration);
      const tcClock = $("tc-clock");
      if (tcClock) tcClock.textContent = formatClock(sec) + " / " + totalClock;
      const hudFrame = $("hud-frame");
      if (hudFrame) hudFrame.textContent = pad(f, 3) + " / " + state.duration;
      const hudTime = $("hud-time");
      if (hudTime) hudTime.textContent = formatClock(sec);
      updatePlayheadPosition();
      updateActiveClips();
    }

    function setFrame(frame, opts) {
      opts = opts || {};
      const f = clamp(Math.round(frame), 0, Math.max(0, state.maxFrame));
      const changed = f !== state.currentFrame;
      state.currentFrame = f;
      if (changed || opts.force) {
        updateFrameReadouts();
        requestLiveFrame(f, { nocache: !!opts.nocache });
        if (state.playing && audio.buffer) startAudioSource();
      } else if (!opts.silent) {
        updateFrameReadouts();
      }
    }

    function setupPlayControl() {
      if (state.playing) {
        state.lastTickerTs = 0;
        updatePlayPauseUI();
        requestLiveFrame(state.currentFrame, { force: true });
        ensureAudioLoaded();
        if (audio.buffer) startAudioSource();
      } else {
        updatePlayPauseUI();
        stopAudioSource();
      }
    }

    function setPlaying(flag) {
      state.playing = !!flag;
      setupPlayControl();
    }

    function togglePlay() {
      if (state.playing) {
        setPlaying(false);
      } else {
        if (state.currentFrame >= state.maxFrame) setFrame(0, { silent: true });
        if (state.playbackRate < 0) state.playbackRate = 1;
        setPlaying(true);
      }
    }

    function pausePlayback() {
      if (state.playing) setPlaying(false);
    }

    function stepFrame(delta) {
      pausePlayback();
      let next = state.currentFrame + delta;
      const lo = state.inPoint != null ? state.inPoint : 0;
      const hi = state.outPoint != null ? state.outPoint - 1 : state.maxFrame;
      if (state.loopEnabled) {
        const span = Math.max(1, hi - lo + 1);
        next = lo + (((next - lo) % span) + span) % span;
      } else {
        next = clamp(next, 0, state.maxFrame);
      }
      setFrame(next);
    }

    function shuttleBackward() {
      const now = Date.now();
      if (state.playing && state.playbackRate < 0) {
        state.playbackRate = state.playbackRate === -1 ? -2 : -1;
      } else {
        state.playbackRate = -1;
      }
      state.loopLastTs = now;
      if (!state.playing) setPlaying(true);
    }

    function shuttleForward() {
      const now = Date.now();
      if (state.playing && state.playbackRate > 0 && now - state.loopLastTs < 1200) {
        state.playbackRate = state.playbackRate >= 2 ? 1 : state.playbackRate * 2;
      } else {
        state.playbackRate = 1;
      }
      state.loopLastTs = now;
      if (!state.playing) setPlaying(true);
    }

    function stopShuttle() {
      setPlaying(false);
    }

    function updatePlayPauseUI() {
      const iconPlay = $("icon-play");
      const iconPause = $("icon-pause");
      if (iconPlay) iconPlay.style.display = state.playing ? "none" : "block";
      if (iconPause) iconPause.style.display = state.playing ? "block" : "none";
    }

    function updateMuteUI() {
      const on = $("icon-vol-on");
      const off = $("icon-vol-off");
      const btn = $("btn-mute");
      if (on) on.style.display = state.masterMuted ? "none" : "block";
      if (off) off.style.display = state.masterMuted ? "block" : "none";
      if (btn) btn.classList.toggle("active", state.masterMuted);
      const video = $("studio-video");
      if (video) video.muted = state.masterMuted;
      refreshAudioGain();
    }

    function toggleMasterMute() {
      state.masterMuted = !state.masterMuted;
      updateMuteUI();
    }

    function playbackTick(ts) {
      if (state.playing) {
        if (!state.lastTickerTs) state.lastTickerTs = ts;
        const dt = Math.min(0.25, (ts - state.lastTickerTs) / 1000);
        state.lastTickerTs = ts;
        if (dt > 0.0005) {
          const fps = Math.max(1, state.fps || 30);
          state.playFraction += dt * fps * state.playbackRate;
          const step = Math.trunc(state.playFraction);
          if (step !== 0) {
            state.playFraction -= step;
            const lo = state.inPoint != null ? state.inPoint : 0;
            const hi = state.outPoint != null ? state.outPoint : state.duration;
            const span = Math.max(1, hi - lo);
            let f = state.currentFrame + step;
            if (state.playbackRate >= 0) {
              if (f >= hi) {
                if (state.loopEnabled) {
                  f = lo + ((f - lo) % span);
                } else {
                  f = Math.max(lo, hi - 1);
                  state.currentFrame = f;
                  updateFrameReadouts();
                  setPlaying(false);
                  window.requestAnimationFrame(playbackTick);
                  return;
                }
              }
            } else {
              if (f < lo) {
                if (state.loopEnabled) {
                  f = hi - 1 - ((((lo - f - 1) % span) + span) % span);
                } else {
                  f = lo;
                  state.currentFrame = f;
                  updateFrameReadouts();
                  setPlaying(false);
                  window.requestAnimationFrame(playbackTick);
                  return;
                }
              }
            }
            setFrame(f, { fromPlayback: true });
          }
        }
      } else {
        state.lastTickerTs = 0;
      }
      window.requestAnimationFrame(playbackTick);
    }

    // ================= WORK AREA / MARKERS =================
    function setInPoint(f) {
      const v = clamp(Math.round(f), 0, state.maxFrame);
      state.inPoint = v;
      if (state.outPoint != null && state.inPoint >= state.outPoint) {
        if (state.outPoint > v) { state.inPoint = state.outPoint; state.outPoint = v; }
        else if (state.outPoint === v) { state.outPoint = Math.min(state.duration, v + 1); }
      }
      renderWorkArea();
      updateWorkAreaReadouts();
    }

    function setOutPoint(f) {
      const v = clamp(Math.round(f), 0, state.maxFrame);
      const outVal = Math.min(state.duration, v); // out is exclusive-ish display; effective hi = out
      state.outPoint = outVal;
      if (state.inPoint != null && state.inPoint >= state.outPoint) {
        const oldIn = state.inPoint;
        if (v > oldIn && v <= state.maxFrame) {
          state.inPoint = oldIn;
          state.outPoint = Math.min(state.duration, v + 1);
        } else {
          state.inPoint = v;
          state.outPoint = Math.min(state.duration, Math.max(v + 1, oldIn));
        }
      }
      if (state.outPoint == null || state.outPoint <= 0) state.outPoint = Math.min(state.duration, 1);
      renderWorkArea();
      updateWorkAreaReadouts();
    }

    function clearInPoint() { state.inPoint = null; renderWorkArea(); updateWorkAreaReadouts(); }
    function clearOutPoint() { state.outPoint = null; renderWorkArea(); updateWorkAreaReadouts(); }
    function clearWorkArea() { state.inPoint = null; state.outPoint = null; renderWorkArea(); updateWorkAreaReadouts(); }

    function updateWorkAreaReadouts() {
      const inEl = $("v5-in-readout");
      const outEl = $("v5-out-readout");
      if (inEl) inEl.textContent = "I " + (state.inPoint != null ? state.inPoint : "–");
      if (outEl) outEl.textContent = "O " + (state.outPoint != null ? state.outPoint : "–");
    }

    function frameToX(f) { return 12 + f * state.pxPerFrame; }

    function renderWorkArea() {
      const inner = $("v5-timeline-inner");
      if (!inner) return;
      let region = $("v5-workarea-region");
      if (!region) {
        region = document.createElement("div");
        region.id = "v5-workarea-region";
        region.className = "v5-workarea-region";
        inner.appendChild(region);
      }
      const inF = state.inPoint != null ? state.inPoint : 0;
      const outF = state.outPoint != null ? state.outPoint : state.duration;
      if (state.inPoint == null && state.outPoint == null) {
        region.style.display = "none";
      } else {
        region.style.display = "block";
        region.style.left = frameToX(Math.min(inF, outF)) + "px";
        region.style.width = Math.max(1, Math.abs(outF - inF) * state.pxPerFrame) + "px";
      }
      let inMark = $("v5-workarea-in");
      let outMark = $("v5-workarea-out");
      if (!inMark) {
        inMark = document.createElement("div"); inMark.id = "v5-workarea-in"; inMark.className = "v5-io-marker in"; inner.appendChild(inMark);
      }
      if (!outMark) {
        outMark = document.createElement("div"); outMark.id = "v5-workarea-out"; outMark.className = "v5-io-marker out"; inner.appendChild(outMark);
      }
      inMark.style.display = state.inPoint != null ? "block" : "none";
      outMark.style.display = state.outPoint != null ? "block" : "none";
      if (state.inPoint != null) inMark.style.left = frameToX(state.inPoint) + "px";
      if (state.outPoint != null) outMark.style.left = frameToX(state.outPoint) + "px";
      inner.setAttribute("data-in-point", state.inPoint != null ? String(state.inPoint) : "");
      inner.setAttribute("data-out-point", state.outPoint != null ? String(state.outPoint) : "");
      renderMarkers();
    }

    function addMarker(f) {
      const v = clamp(Math.round(f), 0, state.maxFrame);
      if (state.markers.indexOf(v) === -1) state.markers.push(v);
      state.markers.sort(function (a, b) { return a - b; });
      renderMarkers();
    }

    function renderMarkers() {
      const inner = $("v5-timeline-inner");
      if (!inner) return;
      let wrap = $("v5-markers");
      if (!wrap) {
        wrap = document.createElement("div");
        wrap.id = "v5-markers";
        inner.appendChild(wrap);
      }
      wrap.innerHTML = "";
      state.markers.forEach(function (f) {
        const mk = document.createElement("div");
        mk.className = "v5-marker";
        mk.setAttribute("data-marker-frame", String(f));
        mk.title = "Marker @ frame " + f;
        mk.style.left = frameToX(f) + "px";
        mk.addEventListener("pointerdown", function (ev) {
          ev.stopPropagation();
          setFrame(f);
        });
        wrap.appendChild(mk);
      });
      updatePlayheadPosition();
    }

    // ================= DYNAMIC TIMELINE =================
    function timelineInnerWidth() {
      const lanes = $("timeline-lanes");
      const minW = lanes ? Math.max(120, lanes.clientWidth) : 400;
      return Math.max(minW, Math.ceil(state.duration * state.pxPerFrame) + 32);
    }

    function chooseMajorTick() {
      const candidates = [1, 2, 5, 10, 15, 20, 30, 60, 120, 150, 240, 300, 600, 900, 1200, 1800, 3600];
      for (let i = 0; i < candidates.length; i++) {
        if (candidates[i] * state.pxPerFrame >= 72) return candidates[i];
      }
      return candidates[candidates.length - 1];
    }

    function renderTimelineDOM() {
      const headers = $("track-headers");
      const lanes = $("timeline-lanes");
      if (!headers || !lanes || !state.timeline) return;
      const tracks = state.timeline.tracks || [];
      const innerW = timelineInnerWidth();

      headers.innerHTML = '<div class="ruler-corner">FRAMES</div>';
      const inner = document.createElement("div");
      inner.id = "v5-timeline-inner";
      inner.style.width = innerW + "px";
      inner.style.minHeight = "100%";
      const ruler = document.createElement("div");
      ruler.id = "time-ruler";
      ruler.className = "time-ruler";
      inner.appendChild(ruler);
      const stack = document.createElement("div");
      stack.className = "v5-lane-stack";
      inner.appendChild(stack);

      const major = chooseMajorTick();
      const minor = Math.max(1, Math.round(major / 6));
      for (let f = 0; f <= state.duration; f += minor) {
        const tick = document.createElement("div");
        const isMajor = (f % major === 0) || f === state.duration;
        tick.className = "ruler-tick " + (isMajor ? "major" : "minor");
        tick.style.left = frameToX(f) + "px";
        ruler.appendChild(tick);
        if (isMajor) {
          const lbl = document.createElement("span");
          lbl.className = "ruler-label" + (f === 0 ? " edge-left" : (f >= state.duration - minor ? " edge-right" : ""));
          lbl.style.left = frameToX(f) + "px";
          lbl.textContent = String(f) + (f > 0 && f % state.fps === 0 ? " (" + (f / state.fps) + "s)" : "");
          ruler.appendChild(lbl);
        }
      }

      tracks.forEach(function (track) {
        const hdr = document.createElement("div");
        hdr.className = "track-header v5-track-header";
        hdr.setAttribute("data-track-id", track.id);
        hdr.setAttribute("data-track-kind", track.kind);
        const code = escapeHtml(String(track.label || track.kind).slice(0, 3).toUpperCase());
        const color = track.kind === "audio" ? "#10b981" : (track.kind === "caption" ? "#ec4899" : (track.kind === "transition" ? "#f59e0b" : (track.kind === "effect" ? "#0ea5e9" : "#7c3aed")));
        hdr.innerHTML =
          '<span class="track-code" style="background:' + color + ';">' + code + '</span>' +
          '<span class="track-name" title="' + escapeAttr(track.label + " (" + track.items.length + " items)") + '">' + escapeHtml(track.label) + '</span>' +
          '<span class="v5-track-actions">' +
          '<button type="button" class="v5-ms-btn" data-mute-track="' + escapeAttr(track.id) + '" title="Mute track ' + escapeAttr(track.label) + '">M</button>' +
          '<button type="button" class="v5-ms-btn" data-solo-track="' + escapeAttr(track.id) + '" title="Solo track ' + escapeAttr(track.label) + '">S</button>' +
          '</span>';
        headers.appendChild(hdr);

        const lane = document.createElement("div");
        lane.className = "track-lane v5-track-lane";
        lane.setAttribute("data-track-id", track.id);
        lane.setAttribute("data-track-kind", track.kind);
        (track.items || []).forEach(function (item) {
          const clip = document.createElement("div");
          clip.className = "v5-clip";
          clip.setAttribute("data-kind", item.kind === "CAPTION" ? "caption" : (track.kind === "audio" ? "audio" : (item.kind === "FADE" ? "transition" : (track.kind === "effect" ? "effect" : "video"))));
          clip.setAttribute("data-line", String(item.line));
          clip.setAttribute("data-from", String(item.from));
          clip.setAttribute("data-dur", String(item.dur));
          const left = frameToX(item.from);
          const width = Math.max(2, item.dur * state.pxPerFrame);
          clip.style.left = left + "px";
          clip.style.width = width + "px";
          clip.style.background = item.color ? item.color : "";
          const text = item.text != null ? ('" ' + item.text + ' "') : (item.path ? item.path.split("/").pop() : "");
          clip.textContent = item.kind + (text ? " · " + text : "") + " (" + item.from + "–" + (item.from + item.dur) + ")";
          clip.title = item.kind + " from " + item.from + ".." + (item.from + item.dur) + (item.text ? " " + item.text : "");
          const tipText = item.kind + " " + item.from + ".." + (item.from + item.dur) + (item.text ? " · " + item.text : (item.path ? " · " + item.path : ""));
          clip.addEventListener("pointermove", function (ev) { showTimelineTooltip(ev, tipText); });
          clip.addEventListener("pointerleave", hideTimelineTooltip);
          clip.addEventListener("pointerdown", function (ev) {
            ev.stopPropagation();
            pausePlayback();
            setFrame(item.from);
          });
          lane.appendChild(clip);
        });
        stack.appendChild(lane);
      });

      const playhead = document.createElement("div");
      playhead.className = "playhead";
      playhead.id = "playhead";
      playhead.innerHTML = '<div class="playhead-head"></div><div class="playhead-tag" id="playhead-tag">F 000</div>';
      inner.appendChild(playhead);
      lanes.innerHTML = "";
      lanes.appendChild(inner);

      headers.querySelectorAll("[data-mute-track]").forEach(function (btn) {
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          toggleTrackMute(btn.getAttribute("data-mute-track"));
        });
      });
      headers.querySelectorAll("[data-solo-track]").forEach(function (btn) {
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          toggleTrackSolo(btn.getAttribute("data-solo-track"));
        });
      });

      renderWorkArea();
      updateTrackMuteVisuals();
      updatePlayheadPosition();
      updateActiveClips();
      updateTimelineZoomUI();
    }

    function updateTimelineZoomUI() {
      const slider = $("timeline-zoom");
      if (slider) slider.value = String(state.pxPerFrame);
      const ro = $("v5-zoom-readout");
      if (ro) ro.textContent = state.pxPerFrame.toFixed(2).replace(/\.00$/, "") + " px/f";
    }

    function zoomTimeline(newPx, anchorFrame, anchorClientX) {
      const lanes = $("timeline-lanes");
      const inner = $("v5-timeline-inner");
      if (!lanes || !inner) { state.pxPerFrame = clamp(newPx, 0.5, 20); return; }
      const oldPx = state.pxPerFrame;
      const clamped = clamp(Math.round(newPx * 2) / 2, 0.5, 20);
      if (clamped === oldPx) return;
      const rect = lanes.getBoundingClientRect();
      let anchor = anchorFrame;
      let viewportOffset = (anchorClientX != null) ? (anchorClientX - rect.left) : (frameToX(state.currentFrame) - lanes.scrollLeft);
      if (anchor == null) {
        anchor = (lanes.scrollLeft + Math.max(0, lanes.clientWidth / 2 - 12)) / oldPx;
      }
      state.pxPerFrame = clamped;
      renderTimelineDOM();
      const newInner = $("v5-timeline-inner");
      if (newInner) {
        const newX = frameToX(anchor);
        lanes.scrollLeft = Math.max(0, newX - viewportOffset);
      }
      updateTimelineZoomUI();
    }

    function updatePlayheadPosition() {
      const playhead = $("playhead");
      if (!playhead) return;
      const x = frameToX(state.currentFrame);
      playhead.style.left = x + "px";
      playhead.style.top = "0px";
      playhead.style.bottom = "0px";
      const tag = $("playhead-tag");
      if (tag) tag.textContent = "F " + pad(state.currentFrame, 3);
    }

    function updateActiveClips() {
      document.querySelectorAll(".v5-clip").forEach(function (el) {
        const from = parseInt(el.getAttribute("data-from") || "0", 10);
        const dur = parseInt(el.getAttribute("data-dur") || "0", 10);
        const active = state.currentFrame >= from && state.currentFrame < from + Math.max(1, dur);
        el.classList.toggle("active", active);
      });
    }

    function updateTrackMuteVisuals() {
      const hasSolo = state.soloTracks.size > 0;
      document.querySelectorAll(".v5-track-header").forEach(function (hdr) {
        const id = hdr.getAttribute("data-track-id");
        const muteBtn = hdr.querySelector("[data-mute-track]");
        const soloBtn = hdr.querySelector("[data-solo-track]");
        if (muteBtn) muteBtn.classList.toggle("mute-on", state.mutedTracks.has(id));
        if (soloBtn) soloBtn.classList.toggle("solo-on", state.soloTracks.has(id));
      });
      document.querySelectorAll(".v5-track-lane").forEach(function (lane) {
        const id = lane.getAttribute("data-track-id");
        const dimmed = state.mutedTracks.has(id) || (hasSolo && !state.soloTracks.has(id));
        lane.classList.toggle("v5-track-dim", dimmed);
        lane.classList.toggle("v5-track-solo", state.soloTracks.has(id));
      });
      refreshAudioGain();
    }

    function toggleTrackMute(id) {
      if (!id) return;
      if (state.mutedTracks.has(id)) state.mutedTracks.delete(id); else state.mutedTracks.add(id);
      updateTrackMuteVisuals();
    }

    function toggleTrackSolo(id) {
      if (!id) return;
      if (state.soloTracks.has(id)) state.soloTracks.delete(id); else state.soloTracks.add(id);
      updateTrackMuteVisuals();
    }

    function showTimelineTooltip(ev, text) {
      const tip = $("v5-tooltip");
      if (!tip) return;
      tip.textContent = text;
      tip.style.display = "block";
      tip.style.left = Math.min(window.innerWidth - 20, ev.clientX + 12) + "px";
      tip.style.top = Math.max(8, ev.clientY - 26) + "px";
    }

    function hideTimelineTooltip() {
      const tip = $("v5-tooltip");
      if (tip) tip.style.display = "none";
    }

    function initTimelineInteractions() {
      const headers = $("track-headers");
      const lanes = $("timeline-lanes");
      if (headers) headers.classList.add("v5-track-headers");
      if (lanes) lanes.classList.add("v5-lanes");
      const body = document.querySelector(".timeline-body");
      if (body) body.classList.add("v5-timeline-body");

      if (lanes) {
        function frameFromPointer(ev) {
          const inner = $("v5-timeline-inner");
          if (!inner) return state.currentFrame;
          const rect = inner.getBoundingClientRect();
          const x = ev.clientX - rect.left - 12;
          return clamp(Math.round(x / state.pxPerFrame), 0, state.maxFrame);
        }
        lanes.addEventListener("pointerdown", function (ev) {
          if (ev.button === 1 || ev.button === 2) return;
          if (ev.target && ev.target.closest && ev.target.closest(".v5-clip, .v5-marker, .playhead")) return;
          state.activeTimelineDrag = true;
          pausePlayback();
          try { lanes.setPointerCapture(ev.pointerId); } catch (_) {}
          setFrame(frameFromPointer(ev));
          ev.preventDefault();
        });
        lanes.addEventListener("pointermove", function (ev) {
          if (!state.activeTimelineDrag) return;
          setFrame(frameFromPointer(ev));
        });
        function endDrag(ev) {
          if (!state.activeTimelineDrag) return;
          state.activeTimelineDrag = false;
          try { lanes.releasePointerCapture(ev.pointerId); } catch (_) {}
        }
        lanes.addEventListener("pointerup", endDrag);
        lanes.addEventListener("pointercancel", endDrag);
        lanes.addEventListener("wheel", function (ev) {
          if (!(ev.ctrlKey || ev.metaKey)) return;
          ev.preventDefault();
          const factor = ev.deltaY < 0 ? 1.25 : 0.8;
          const rect = lanes.getBoundingClientRect();
          const offsetX = ev.clientX - rect.left;
          const inner = $("v5-timeline-inner");
          const innerRect = inner ? inner.getBoundingClientRect() : rect;
          const anchorFrame = Math.max(0, (ev.clientX - innerRect.left - 12) / state.pxPerFrame);
          zoomTimeline(state.pxPerFrame * factor, anchorFrame, ev.clientX);
        }, { passive: false });
      }
    }

    // ================= CANVAS PAN / ZOOM / CHECKERBOARD =================
    function applyCanvasTransform() {
      const canvas = $("studio-live-canvas");
      if (!canvas) return;
      canvas.style.transform = "translate(" + state.panX.toFixed(1) + "px, " + state.panY.toFixed(1) + "px) scale(" + state.canvasZoom.toFixed(3) + ")";
      const ro = $("v5-canvas-zoom");
      if (ro) ro.textContent = Math.round(state.canvasZoom * 100) + "%";
    }

    function zoomCanvas(factor) {
      state.canvasZoom = clamp(state.canvasZoom * factor, 0.25, 4.0);
      applyCanvasTransform();
    }

    function fitCanvas() {
      const canvas = $("studio-live-canvas");
      const stage = $("v5-canvas-stage");
      state.panX = 0; state.panY = 0;
      if (canvas && stage && canvas.width > 0 && canvas.height > 0) {
        const sw = stage.clientWidth || 640;
        const sh = stage.clientHeight || 360;
        state.canvasZoom = clamp(Math.min(sw / canvas.width, sh / canvas.height), 0.25, 4.0);
      } else {
        state.canvasZoom = 1;
      }
      applyCanvasTransform();
    }

    function toggleCheckerboard() {
      state.checkerboard = !state.checkerboard;
      const stage = $("v5-canvas-stage");
      if (stage) stage.classList.toggle("checkerboard-on", state.checkerboard);
      const btn = $("btn-checker");
      if (btn) btn.classList.toggle("active", state.checkerboard);
      if (state.lastFrameImageData) paintFrameImageData(state.lastFrameImageData);
    }

    function initCanvasInteractions() {
      const stage = $("v5-canvas-stage");
      if (!stage) return;
      let dragging = false;
      let startX = 0, startY = 0, basePanX = 0, basePanY = 0;
      stage.addEventListener("pointerdown", function (ev) {
        const shouldPan = ev.button === 1 || state.handTool || (state.spaceHeld && ev.button === 0);
        if (!shouldPan) return;
        dragging = true;
        startX = ev.clientX; startY = ev.clientY;
        basePanX = state.panX; basePanY = state.panY;
        stage.classList.add("dragging");
        try { stage.setPointerCapture(ev.pointerId); } catch (_) {}
        ev.preventDefault();
      });
      stage.addEventListener("pointermove", function (ev) {
        if (!dragging) return;
        state.panX = basePanX + (ev.clientX - startX);
        state.panY = basePanY + (ev.clientY - startY);
        applyCanvasTransform();
      });
      function endPan(ev) {
        if (!dragging) return;
        dragging = false;
        stage.classList.remove("dragging");
        try { stage.releasePointerCapture(ev.pointerId); } catch (_) {}
      }
      stage.addEventListener("pointerup", endPan);
      stage.addEventListener("pointercancel", endPan);
      stage.addEventListener("wheel", function (ev) {
        if (!(ev.ctrlKey || ev.metaKey || ev.altKey)) return;
        ev.preventDefault();
        zoomCanvas(ev.deltaY < 0 ? 1.1 : 0.9);
      }, { passive: false });
      stage.addEventListener("dblclick", fitCanvas);
    }

    // ================= AUDIO WORKLET + GAIN GRAPH =================
    const audio = {
      ctx: null,
      gain: null,
      worklet: null,
      workletInit: false,
      buffer: null,
      source: null,
      loading: false,
      failed: false,
      sha: null
    };

    const WORKLET_CODE = [
      "class GainMeterProcessor extends AudioWorkletProcessor {",
      "  constructor() { super(); this._n = 0; this._acc = 0; this._cnt = 0; }",
      "  process(inputs, outputs) {",
      "    const inp = inputs[0]; const out = outputs[0];",
      "    let sum = 0, count = 0;",
      "    if (inp && inp.length) {",
      "      for (let c = 0; c < inp.length; c++) {",
      "        const ch = inp[c]; const oc = (out && out[c]) ? out[c] : null;",
      "        if (!ch) continue;",
      "        for (let i = 0; i < ch.length; i++) {",
      "          const v = ch[i];",
      "          if (oc) oc[i] = v;",
      "          sum += v * v; count++;",
      "        }",
      "      }",
      "    }",
      "    this._acc += sum; this._cnt += count; this._n++;",
      "    if (this._n >= 8) {",
      "      const rms = this._cnt > 0 ? Math.sqrt(this._acc / this._cnt) : 0;",
      "      this.port.postMessage({ rms: rms });",
      "      this._acc = 0; this._cnt = 0; this._n = 0;",
      "    }",
      "    return true;",
      "  }",
      "}",
      "registerProcessor('gain-meter-processor', GainMeterProcessor);"
    ].join("\n");

    function computeGain() {
      if (state.masterMuted) return 0;
      const slider = $("volume-slider");
      let vol = slider ? parseFloat(slider.value) : 0.85;
      if (!isFinite(vol)) vol = 0.85;
      const tracks = (state.timeline && state.timeline.tracks) || [];
      const audioTracks = tracks.filter(function (t) { return t.kind === "audio"; });
      if (audioTracks.length > 0) {
        const anySoloNonAudio = state.soloTracks.size > 0 && audioTracks.every(function (t) { return !state.soloTracks.has(t.id); });
        if (anySoloNonAudio) return 0;
        const allMuted = audioTracks.every(function (t) { return state.mutedTracks.has(t.id); });
        if (allMuted) return 0;
        if (state.soloTracks.size > 0 && !audioTracks.some(function (t) { return state.soloTracks.has(t.id); })) return 0;
      }
      return vol;
    }

    function refreshAudioGain() {
      if (!audio.gain || !audio.ctx) return;
      const g = computeGain();
      try {
        if (audio.gain.gain.setTargetAtTime) {
          audio.gain.gain.setTargetAtTime(g, audio.ctx.currentTime, 0.015);
        } else {
          audio.gain.gain.value = g;
        }
      } catch (_) {
        try { audio.gain.gain.value = g; } catch (__) {}
      }
    }

    function updateMeter(rms) {
      const fill = $("v5-audio-meter-fill");
      if (!fill) return;
      const pct = clamp(Math.round(Math.sqrt(Math.max(0, rms)) * 160), 0, 100);
      fill.style.width = pct + "%";
    }

    async function initAudioContext() {
      if (audio.ctx || audio.failed) return;
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) { audio.failed = true; return; }
        const ctx = new AC();
        const gain = ctx.createGain();
        gain.gain.value = computeGain();
        gain.connect(ctx.destination);
        audio.ctx = ctx;
        audio.gain = gain;
        if (ctx.audioWorklet && typeof AudioWorkletNode !== "undefined" && !audio.workletInit) {
          audio.workletInit = true;
          try {
            const url = URL.createObjectURL(new Blob([WORKLET_CODE], { type: "application/javascript" }));
            await ctx.audioWorklet.addModule(url);
            URL.revokeObjectURL(url);
            const node = new AudioWorkletNode(ctx, "gain-meter-processor");
            node.port.onmessage = function (ev) {
              if (ev.data && typeof ev.data.rms === "number") updateMeter(ev.data.rms);
            };
            node.connect(gain);
            audio.worklet = node;
          } catch (_) { audio.worklet = null; }
        }
      } catch (_) {
        audio.failed = true;
      }
    }

    async function ensureAudioLoaded() {
      if (audio.failed || audio.loading) return;
      if (audio.buffer && audio.sha === state.sceneSha) return;
      audio.loading = true;
      try {
        await initAudioContext();
        if (!audio.ctx) return;
        if (audio.ctx.state === "suspended") { try { await audio.ctx.resume(); } catch (_) {} }
        const res = await fetch("/api/audio-mix", { cache: "no-store" });
        if (!res.ok) { audio.failed = true; return; }
        const ab = await res.arrayBuffer();
        if (!ab || ab.byteLength <= 44) { audio.failed = true; return; }
        const decoded = await audio.ctx.decodeAudioData(ab);
        audio.buffer = decoded;
        audio.sha = state.sceneSha;
        audio.failed = false;
      } catch (_) {
        audio.failed = true;
      } finally {
        audio.loading = false;
        if (audio.buffer && state.playing) startAudioSource();
      }
    }

    function stopAudioSource() {
      if (audio.source) {
        try { audio.source.stop(); } catch (_) {}
        try { audio.source.disconnect(); } catch (_) {}
        audio.source = null;
      }
    }

    function startAudioSource() {
      if (!audio.buffer || !audio.ctx || !audio.gain) return;
      stopAudioSource();
      try {
        if (audio.ctx.state === "suspended") audio.ctx.resume().catch(function () {});
        const src = audio.ctx.createBufferSource();
        src.buffer = audio.buffer;
        src.loop = true;
        const input = audio.worklet || audio.gain;
        src.connect(input);
        const rate = Math.abs(state.playbackRate || 1);
        src.playbackRate.value = rate;
        const dur = audio.buffer.duration || 1;
        const offset = ((state.currentFrame / Math.max(1, state.fps)) % dur + dur) % dur;
        src.start(0, offset);
        audio.source = src;
        refreshAudioGain();
      } catch (_) {
        audio.source = null;
      }
    }

    function resetAudioForScene() {
      stopAudioSource();
      audio.buffer = null;
      audio.sha = null;
      audio.failed = false;
    }

    // ================= PROPS INSPECTOR (JSON SCHEMA) =================
    function ptrJoin(pathArr) {
      if (!pathArr || !pathArr.length) return "";
      return "/" + pathArr.map(function (p) { return String(p).replace(/~/g, "~0").replace(/\//g, "~1"); }).join("/");
    }
    function getAtPath(obj, pathArr) {
      let cur = obj;
      for (let i = 0; i < pathArr.length; i++) {
        if (cur == null || typeof cur !== "object") return undefined;
        cur = cur[pathArr[i]];
      }
      return cur;
    }
    function setAtPath(obj, pathArr, value) {
      let cur = obj;
      for (let i = 0; i < pathArr.length - 1; i++) {
        const k = pathArr[i];
        if (cur[k] == null || typeof cur[k] !== "object") {
          cur[k] = (typeof pathArr[i + 1] === "number") ? [] : {};
        }
        cur = cur[k];
      }
      cur[pathArr[pathArr.length - 1]] = value;
    }
    function clampNumberToSchema(value, schema) {
      let n = (typeof value === "number" && isFinite(value)) ? value : ((typeof schema.minimum === "number") ? schema.minimum : 0);
      const types = Array.isArray(schema.type) ? schema.type : [schema.type];
      if (types.indexOf("integer") !== -1) n = Math.round(n);
      if (typeof schema.minimum === "number" && n < schema.minimum) n = schema.minimum;
      if (typeof schema.maximum === "number" && n > schema.maximum) n = schema.maximum;
      if (typeof schema.exclusiveMinimum === "number" && n <= schema.exclusiveMinimum) n = schema.exclusiveMinimum + (types.indexOf("integer") !== -1 ? 1 : 0.01);
      if (typeof schema.exclusiveMaximum === "number" && n >= schema.exclusiveMaximum) n = schema.exclusiveMaximum - (types.indexOf("integer") !== -1 ? 1 : 0.01);
      return n;
    }
    function schemaDefault(schema) {
      if (!schema || typeof schema !== "object") return "";
      if (schema.const !== undefined) return deepClone(schema.const);
      if (schema.default !== undefined) return deepClone(schema.default);
      if (schema.enum && schema.enum.length) return deepClone(schema.enum[0]);
      if (Array.isArray(schema.anyOf) && schema.anyOf.length) return schemaDefault(schema.anyOf[0]);
      if (Array.isArray(schema.oneOf) && schema.oneOf.length) return schemaDefault(schema.oneOf[0]);
      const t = Array.isArray(schema.type) ? schema.type[0] : schema.type;
      if (t === "string") {
        if (schema["x-zod-type"] === "zColor" || schema.format === "color") return "#7c3aed";
        const minLen = (typeof schema.minLength === "number" && schema.minLength > 0) ? Math.ceil(schema.minLength) : 0;
        let str = minLen > 0 ? "x".repeat(minLen) : "";
        if (typeof schema.maxLength === "number" && schema.maxLength >= 0 && str.length > schema.maxLength) str = str.slice(0, schema.maxLength);
        return str;
      }
      if (t === "number" || t === "integer") return clampNumberToSchema(schemaDefaultNumericSeed(schema), schema);
      if (t === "boolean") return false;
      if (t === "null") return null;
      if (t === "array") {
        if (schema["x-zod-type"] === "zMatrix") return [1,0,0,0,1,0,0,0,1];
        const out = [];
        const minItems = (typeof schema.minItems === "number" && schema.minItems > 0) ? Math.ceil(schema.minItems) : 0;
        const itemSchema = (schema.items && typeof schema.items === "object" && !Array.isArray(schema.items)) ? schema.items : {};
        for (let i = 0; i < minItems; i++) out.push(schemaDefault(itemSchema));
        return out;
      }
      if (t === "object") {
        const o = {};
        const props = schema.properties || {};
        Object.keys(props).forEach(function (k) { o[k] = schemaDefault(props[k]); });
        return o;
      }
      return "";
    }
    function schemaDefaultNumericSeed(schema) {
      if (typeof schema.minimum === "number") return schema.minimum;
      if (typeof schema.exclusiveMinimum === "number") return schema.exclusiveMinimum + 1;
      if (typeof schema.maximum === "number" && schema.maximum < 0) return schema.maximum;
      if (typeof schema.exclusiveMaximum === "number" && schema.exclusiveMaximum <= 0) return schema.exclusiveMaximum - 1;
      return 0;
    }
    function isValueValidForSchema(value, schema) {
      try { return mirrorValidate(value, schema, "", []).length === 0; } catch (_) { return false; }
    }
    function projectInitialProps(schema, provided) {
      // Project initial props onto schema properties: schema-valid defaults + valid provided keys only.
      if (!schema || typeof schema !== "object") return deepClone(provided || {});
      const source = (provided && typeof provided === "object" && !Array.isArray(provided)) ? provided : {};
      const props = schema.properties;
      if (!props || typeof props !== "object") {
        return schema.additionalProperties === false ? {} : deepClone(source);
      }
      const out = {};
      const required = Array.isArray(schema.required) ? schema.required : [];
      Object.keys(props).forEach(function (key) {
        const sub = props[key];
        let got = false;
        if (Object.prototype.hasOwnProperty.call(source, key) && isValueValidForSchema(source[key], sub)) {
          out[key] = deepClone(source[key]);
          got = true;
        }
        if (!got && sub && typeof sub === "object" && sub.default !== undefined && isValueValidForSchema(sub.default, sub)) {
          out[key] = deepClone(sub.default);
          got = true;
        }
        if (!got) {
          const gen = schemaDefault(sub);
          if (isValueValidForSchema(gen, sub)) {
            out[key] = gen;
            got = true;
          }
        }
        if (!got && required.indexOf(key) !== -1) {
          const types = Array.isArray(sub.type) ? sub.type : [sub.type];
          let cand;
          if (types.indexOf("string") !== -1) {
            const minLen = (typeof sub.minLength === "number" && sub.minLength > 0) ? Math.ceil(sub.minLength) : 0;
            cand = minLen > 0 ? "x".repeat(minLen) : "";
          } else if (types.indexOf("number") !== -1 || types.indexOf("integer") !== -1) {
            cand = clampNumberToSchema(schemaDefaultNumericSeed(sub), sub);
          } else if (types.indexOf("boolean") !== -1) {
            cand = false;
          } else if (types.indexOf("array") !== -1) {
            cand = schemaDefault(sub);
          } else {
            cand = schemaDefault(sub);
          }
          if (isValueValidForSchema(cand, sub)) out[key] = cand;
        }
      });
      if (schema.additionalProperties !== false) {
        Object.keys(source).forEach(function (k) {
          if (!(k in out)) out[k] = deepClone(source[k]);
        });
      }
      return out;
    }
    function extractSchemaDefaults(schema) {
      if (!schema || typeof schema !== "object") return {};
      if (schema.default && typeof schema.default === "object") return deepClone(schema.default);
      const out = {};
      const props = schema.properties || {};
      Object.keys(props).forEach(function (k) {
        const sub = props[k];
        if (sub && typeof sub === "object" && sub.default !== undefined) out[k] = deepClone(sub.default);
        else {
          const nested = extractSchemaDefaults(sub);
          if (nested && typeof nested === "object" && Object.keys(nested).length) out[k] = nested;
        }
      });
      return out;
    }

    function normalizeColorToHex(val) {
      if (typeof val !== "string") return "#000000";
      const s = val.trim();
      if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
      if (/^#[0-9a-fA-F]{3}$/.test(s)) return ("#" + s[1] + s[1] + s[2] + s[2] + s[3] + s[3]).toLowerCase();
      return "#000000";
    }

    function markPropsEdited() {
      state.propsDirty = true;
      runClientValidation();
      scheduleServerValidation();
      schedulePropsPreview();
    }

    let previewTimer = null;
    function schedulePropsPreview() {
      if (previewTimer) clearTimeout(previewTimer);
      previewTimer = setTimeout(function () {
        previewTimer = null;
        state.propsPreviewCount += 1;
        requestLiveFrame(state.currentFrame);
      }, 200);
    }

    let validateTimer = null;
    function scheduleServerValidation() {
      if (validateTimer) clearTimeout(validateTimer);
      validateTimer = setTimeout(function () {
        validateTimer = null;
        validatePropsServer();
      }, 150);
    }

    let serverValidationSeq = 0;
    function validatePropsServer() {
      if (!state.online) return;
      const mySeq = ++serverValidationSeq;
      const snapshot = JSON.stringify(state.currentProps);
      fetch("/api/props/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        cache: "no-store",
        body: JSON.stringify({ props: state.currentProps })
      }).then(function (res) { return res.ok ? res.json() : null; }).then(function (json) {
        if (mySeq !== serverValidationSeq) return;
        if (json && typeof json.valid === "boolean") {
          state.propsValidationCount += 1;
          state.propsValid = json.valid;
          state.propsErrors = Array.isArray(json.errors) ? json.errors : [];
          applyValidationUI();
        }
      }).catch(function () {});
    }

    function colorOk(s) {
      if (typeof s !== "string") return false;
      const t = s.trim();
      if (!t) return false;
      if (/^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(t)) return true;
      if (/^(rgb|rgba|hsl|hsla)\(/i.test(t)) return true;
      if (/^[a-zA-Z]+$/.test(t)) {
        if (typeof CSS !== "undefined" && CSS && typeof CSS.supports === "function") {
          try { return CSS.supports("color", t); } catch (_) {}
        }
        return true;
      }
      return false;
    }

    function mirrorValidate(value, schema, path, errors) {
      errors = errors || [];
      if (!schema || schema === true) return errors;
      if (schema === false) { errors.push({ path: path, message: "value is not allowed" }); return errors; }
      const types = Array.isArray(schema.type) ? schema.type : (schema.type ? [schema.type] : null);
      if (types) {
        const t = typeof value;
        const okType = types.some(function (tt) {
          if (tt === "object") return value && typeof value === "object" && !Array.isArray(value);
          if (tt === "array") return Array.isArray(value);
          if (tt === "string") return typeof value === "string";
          if (tt === "boolean") return typeof value === "boolean";
          if (tt === "null") return value === null;
          if (tt === "integer") return typeof value === "number" && Math.floor(value) === value;
          if (tt === "number") return typeof value === "number" && isFinite(value);
          return true;
        });
        if (!okType) { errors.push({ path: path, message: "must be of type " + types.join("|") }); return errors; }
      }
      if (schema.enum && !schema.enum.some(function (e) { return e === value; })) {
        errors.push({ path: path, message: "must be one of " + JSON.stringify(schema.enum) });
      }
      if (schema.anyOf) {
        const okAny = schema.anyOf.some(function (sub) { return mirrorValidate(value, sub, path, []).length === 0; });
        if (!okAny) errors.push({ path: path, message: "must match anyOf schema" });
      }
      if (schema.oneOf) {
        const matches = schema.oneOf.filter(function (sub) { return mirrorValidate(value, sub, path, []).length === 0; }).length;
        if (matches !== 1) errors.push({ path: path, message: "must match exactly one oneOf schema" });
      }
      if (typeof value === "number") {
        if (typeof schema.minimum === "number" && value < schema.minimum) errors.push({ path: path, message: "must be >= " + schema.minimum });
        if (typeof schema.maximum === "number" && value > schema.maximum) errors.push({ path: path, message: "must be <= " + schema.maximum });
      }
      if (typeof value === "string") {
        if (schema.minLength != null && value.length < schema.minLength) errors.push({ path: path, message: "min length " + schema.minLength });
        if (schema.maxLength != null && value.length > schema.maxLength) errors.push({ path: path, message: "max length " + schema.maxLength });
        if (schema.format === "color" || schema["x-zod-type"] === "zColor") {
          if (!colorOk(value)) errors.push({ path: path, message: "must be a valid color" });
        }
      }
      if (Array.isArray(value)) {
        if (schema.minItems != null && value.length < schema.minItems) errors.push({ path: path, message: "min items " + schema.minItems });
        if (schema.maxItems != null && value.length > schema.maxItems) errors.push({ path: path, message: "max items " + schema.maxItems });
        if (schema["x-zod-type"] === "zMatrix") {
          const flatOk = value.every(function (x) { return typeof x === "number"; }) && (value.length === 9 || value.length === 16);
          if (!flatOk) errors.push({ path: path, message: "zMatrix must be 9 (3x3) or 16 (4x4) numbers" });
        }
        if (schema.items && typeof schema.items === "object" && schema.items.type !== "array") {
          value.forEach(function (item, idx) {
            mirrorValidate(item, schema.items, path + "/" + idx, errors);
          });
        }
      }
      if (value && typeof value === "object" && !Array.isArray(value)) {
        const props = schema.properties || {};
        if (Array.isArray(schema.required)) {
          schema.required.forEach(function (req) {
            if (!(req in value)) errors.push({ path: (path === "/" ? "" : path) + "/" + String(req).replace(/~/g, "~0").replace(/\//g, "~1"), message: "required property '" + req + "' is missing" });
          });
        }
        if (schema.additionalProperties === false) {
          Object.keys(value).forEach(function (k) {
            if (!(k in props)) errors.push({ path: (path === "/" ? "" : path) + "/" + k, message: "unexpected property '" + k + "'" });
          });
        }
        Object.keys(props).forEach(function (k) {
          if (k in value) mirrorValidate(value[k], props[k], (path === "/" ? "" : path) + "/" + String(k).replace(/~/g, "~0").replace(/\//g, "~1"), errors);
        });
      }
      return errors;
    }

    function runClientValidation() {
      const errs = mirrorValidate(state.currentProps, state.propsSchema || { type: "object" }, "", []);
      state.propsValid = errs.length === 0;
      state.propsErrors = errs;
      applyValidationUI();
    }

    function applyValidationUI() {
      const summary = $("props-validation-summary");
      if (summary) {
        summary.textContent = state.propsValid ? "valid" : (state.propsErrors.length + " error(s)");
        summary.classList.toggle("invalid", !state.propsValid);
      }
      document.querySelectorAll(".ps-error").forEach(function (el) { el.remove(); });
      const generic = $("props-validation-errors");
      if (generic) generic.innerHTML = "";
      const attached = new Set();
      document.querySelectorAll("[data-field-path]").forEach(function (field) {
        const fp = field.getAttribute("data-field-path");
        state.propsErrors.forEach(function (err) {
          if (err && err.path === fp) {
            const div = document.createElement("div");
            div.className = "ps-error";
            div.textContent = err.message || "invalid";
            field.appendChild(div);
            attached.add(err);
          }
        });
      });
      state.propsErrors.forEach(function (err) {
        if (!attached.has(err) && generic) {
          const div = document.createElement("div");
          div.className = "ps-error";
          div.textContent = (err.path || "(root)") + ": " + (err.message || "invalid");
          generic.appendChild(div);
        }
      });
    }

    function onPropControlInput(pathArr, value, rerender) {
      setAtPath(state.currentProps, pathArr, value);
      if (rerender) renderPropsInspector();
      markPropsEdited();
    }

    function buildPropField(name, schema, pathArr, level) {
      schema = (schema && typeof schema === "object") ? schema : {};
      const ptr = ptrJoin(pathArr);
      const value = getAtPath(state.currentProps, pathArr);
      const zod = schema["x-zod-type"] || "";
      const fmt = schema.format || "";
      const types = Array.isArray(schema.type) ? schema.type : (schema.type ? [schema.type] : []);
      const wrapper = document.createElement("div");
      wrapper.className = "ps-field";
      wrapper.setAttribute("data-field-path", ptr);

      const label = document.createElement("label");
      label.className = "ps-label";
      label.textContent = (name === "" ? ("Item #" + pathArr[pathArr.length - 1]) : name) + (schema.description ? " — " + schema.description : "");
      if (name !== "") wrapper.appendChild(label);

      function commit(val, rerender) {
        onPropControlInput(pathArr, val, rerender);
      }

      if (zod === "zMatrix" || (Array.isArray(value) && zod === "zMatrix")) {
        const n = (Array.isArray(value) && value.length === 16) ? 4 : 3;
        const flat = [];
        for (let i = 0; i < n * n; i++) flat.push((Array.isArray(value) && typeof value[i] === "number") ? value[i] : 0);
        const grid = document.createElement("div");
        grid.className = "ps-matrix";
        grid.style.gridTemplateColumns = "repeat(" + n + ", minmax(0, 1fr))";
        for (let r = 0; r < n; r++) {
          for (let c = 0; c < n; c++) {
            const idx = r * n + c;
            const inp = document.createElement("input");
            inp.type = "number";
            inp.step = "any";
            inp.value = String(flat[idx]);
            inp.setAttribute("data-prop-path", ptr);
            inp.setAttribute("data-matrix-index", String(idx));
            inp.setAttribute("aria-label", (name || "matrix") + " [" + r + "," + c + "]");
            inp.addEventListener("input", function () {
              const v = parseFloat(inp.value);
              flat[idx] = isFinite(v) ? v : 0;
              commit(flat.slice(), false);
            });
            grid.appendChild(inp);
          }
        }
        wrapper.appendChild(grid);
        return wrapper;
      }

      if (schema.enum && Array.isArray(schema.enum)) {
        const sel = document.createElement("select");
        sel.setAttribute("data-prop-path", ptr);
        schema.enum.forEach(function (optVal) {
          const opt = document.createElement("option");
          opt.value = String(optVal);
          opt.textContent = String(optVal);
          if (value === optVal) opt.selected = true;
          sel.appendChild(opt);
        });
        sel.addEventListener("change", function () {
          const chosen = schema.enum.filter(function (e) { return String(e) === sel.value; })[0];
          commit(chosen !== undefined ? chosen : sel.value, false);
        });
        wrapper.appendChild(sel);
        return wrapper;
      }

      if (types.indexOf("object") !== -1 || (schema.properties && typeof schema.properties === "object")) {
        const fs = document.createElement("fieldset");
        fs.className = "ps-fieldset";
        const legend = document.createElement("legend");
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "ps-toggle";
        toggle.textContent = "▾";
        toggle.title = "Collapse / expand";
        legend.appendChild(toggle);
        const legendText = document.createElement("span");
        legendText.textContent = name || "object";
        legend.appendChild(legendText);
        fs.appendChild(legend);
        const kids = document.createElement("div");
        kids.className = "ps-children";
        let objVal = value;
        if (!objVal || typeof objVal !== "object" || Array.isArray(objVal)) {
          objVal = {};
          setAtPath(state.currentProps, pathArr, objVal);
        }
        const props = schema.properties || {};
        Object.keys(props).forEach(function (k) {
          kids.appendChild(buildPropField(k, props[k], pathArr.concat([k]), level + 1));
        });
        if (schema.additionalProperties === false) {
          Object.keys(objVal).forEach(function (k) {
            if (!(k in props)) kids.appendChild(buildPropField(k, { type: typeof objVal[k] === "number" ? "number" : (typeof objVal[k] === "boolean" ? "boolean" : "string") }, pathArr.concat([k]), level + 1));
          });
        }
        if (!Object.keys(props).length) {
          const empty = document.createElement("div");
          empty.className = "ps-label";
          empty.textContent = "(no properties)";
          kids.appendChild(empty);
        }
        toggle.addEventListener("click", function (ev) {
          ev.preventDefault();
          const collapsed = kids.classList.toggle("collapsed");
          toggle.textContent = collapsed ? "▸" : "▾";
        });
        fs.appendChild(kids);
        wrapper.appendChild(fs);
        return wrapper;
      }

      if (types.indexOf("array") !== -1 || Array.isArray(value)) {
        const arr = Array.isArray(value) ? value : [];
        if (!Array.isArray(value)) setAtPath(state.currentProps, pathArr, arr);
        if (zod === "zMatrix") {
          wrapper.appendChild(buildPropField(name, schema, pathArr, level + 1));
          return wrapper;
        }
        const box = document.createElement("div");
        box.className = "ps-array";
        const head = document.createElement("div");
        head.className = "ps-array-head";
        const titleEl = document.createElement("span");
        titleEl.textContent = (name || "items") + " [" + arr.length + "]";
        head.appendChild(titleEl);
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "ps-mini-btn";
        addBtn.textContent = "+ Add";
        addBtn.addEventListener("click", function () {
          const next = deepClone(arr);
          next.push(schemaDefault(schema.items || {}));
          commit(next, true);
        });
        head.appendChild(addBtn);
        box.appendChild(head);
        const itemSchema = (schema.items && typeof schema.items === "object") ? schema.items : {};
        arr.forEach(function (itemVal, idx) {
          const row = document.createElement("div");
          row.className = "ps-array-item";
          const btns = document.createElement("div");
          btns.className = "ps-array-btns";
          const up = document.createElement("button");
          up.type = "button"; up.className = "ps-mini-btn"; up.textContent = "↑"; up.title = "Move up";
          up.disabled = idx === 0;
          up.addEventListener("click", function () {
            if (idx === 0) return;
            const next = deepClone(arr);
            const tmp = next[idx - 1]; next[idx - 1] = next[idx]; next[idx] = tmp;
            commit(next, true);
          });
          const down = document.createElement("button");
          down.type = "button"; down.className = "ps-mini-btn"; down.textContent = "↓"; down.title = "Move down";
          down.disabled = idx === arr.length - 1;
          down.addEventListener("click", function () {
            if (idx === arr.length - 1) return;
            const next = deepClone(arr);
            const tmp = next[idx + 1]; next[idx + 1] = next[idx]; next[idx] = tmp;
            commit(next, true);
          });
          const rm = document.createElement("button");
          rm.type = "button"; rm.className = "ps-mini-btn"; rm.textContent = "✕"; rm.title = "Remove item";
          rm.addEventListener("click", function () {
            const next = deepClone(arr);
            next.splice(idx, 1);
            commit(next, true);
          });
          btns.appendChild(up); btns.appendChild(down); btns.appendChild(rm);
          row.appendChild(btns);
          row.appendChild(buildPropField("", itemSchema, pathArr.concat([idx]), level + 1));
          box.appendChild(row);
        });
        wrapper.appendChild(box);
        return wrapper;
      }

      if (types.indexOf("boolean") !== -1 || typeof value === "boolean") {
        const lab = document.createElement("label");
        lab.className = "ps-check";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = !!value;
        cb.setAttribute("data-prop-path", ptr);
        cb.addEventListener("change", function () { commit(!!cb.checked, false); });
        lab.appendChild(cb);
        const span = document.createElement("span");
        span.textContent = name || "enabled";
        lab.appendChild(span);
        wrapper.appendChild(lab);
        return wrapper;
      }

      if (types.indexOf("number") !== -1 || types.indexOf("integer") !== -1 || typeof value === "number") {
        const row = document.createElement("div");
        row.className = "ps-number-row";
        const num = document.createElement("input");
        num.type = "number";
        num.step = (types.indexOf("integer") !== -1) ? "1" : "any";
        if (typeof schema.minimum === "number") num.min = String(schema.minimum);
        if (typeof schema.maximum === "number") num.max = String(schema.maximum);
        num.value = (typeof value === "number") ? String(value) : "";
        num.setAttribute("data-prop-path", ptr);
        let range = null;
        if (typeof schema.minimum === "number" && typeof schema.maximum === "number" && schema.maximum >= schema.minimum) {
          range = document.createElement("input");
          range.type = "range";
          range.min = String(schema.minimum);
          range.max = String(schema.maximum);
          range.step = (types.indexOf("integer") !== -1) ? "1" : String((schema.maximum - schema.minimum) / 100 || 0.01);
          range.value = String(clamp(typeof value === "number" ? value : schema.minimum, schema.minimum, schema.maximum));
          range.setAttribute("aria-label", (name || "number") + " slider");
          range.addEventListener("input", function () {
            const v = parseFloat(range.value);
            num.value = range.value;
            commit(v, false);
          });
        }
        function onNumInput() {
          let v = parseFloat(num.value);
          if (!isFinite(v)) return;
          if (types.indexOf("integer") !== -1) v = Math.round(v);
          if (range) range.value = String(clamp(v, parseFloat(range.min), parseFloat(range.max)));
          commit(v, false);
        }
        num.addEventListener("input", onNumInput);
        row.appendChild(num);
        if (range) row.appendChild(range);
        wrapper.appendChild(row);
        return wrapper;
      }

      if (fmt === "color" || zod === "zColor") {
        const row = document.createElement("div");
        row.className = "ps-color-row";
        const picker = document.createElement("input");
        picker.type = "color";
        picker.value = normalizeColorToHex(value);
        picker.setAttribute("aria-label", (name || "color") + " picker");
        const txt = document.createElement("input");
        txt.type = "text";
        txt.value = (typeof value === "string") ? value : picker.value;
        txt.setAttribute("data-prop-path", ptr);
        picker.addEventListener("input", function () {
          txt.value = picker.value;
          commit(picker.value, false);
        });
        txt.addEventListener("input", function () {
          picker.value = normalizeColorToHex(txt.value);
          commit(txt.value, false);
        });
        row.appendChild(picker);
        row.appendChild(txt);
        wrapper.appendChild(row);
        return wrapper;
      }

      if (fmt === "textarea" || zod === "zTextarea") {
        const ta = document.createElement("textarea");
        ta.value = (typeof value === "string") ? value : "";
        ta.setAttribute("data-prop-path", ptr);
        if (schema.maxLength != null) ta.maxLength = schema.maxLength;
        ta.addEventListener("input", function () { commit(ta.value, false); });
        wrapper.appendChild(ta);
        return wrapper;
      }

      const txt = document.createElement("input");
      txt.type = "text";
      txt.value = (value == null) ? "" : String(value);
      txt.setAttribute("data-prop-path", ptr);
      if (schema.maxLength != null) txt.maxLength = schema.maxLength;
      txt.addEventListener("input", function () { commit(txt.value, false); });
      wrapper.appendChild(txt);
      return wrapper;
    }

    function renderPropsInspector() {
      const root = $("props-inspector");
      if (!root) return;
      root.innerHTML = "";
      if (!state.propsSchema || typeof state.propsSchema !== "object") {
        root.textContent = "No props schema loaded for this composition.";
        return;
      }
      const props = state.propsSchema.properties;
      if (!props || !Object.keys(props).length) {
        const empty = document.createElement("div");
        empty.className = "ps-label";
        empty.textContent = "No schema properties. Add <scene>.schema.json sidecar or {{tokens}} to the scene.";
        root.appendChild(empty);
        return;
      }
      Object.keys(props).forEach(function (k) {
        root.appendChild(buildPropField(k, props[k], [k], 0));
      });
      applyValidationUI();
    }

    // ================= COMPOSITIONS / SCENE LOAD =================
    function updateServerStatus(text, cls) {
      const el = $("v5-server-status");
      if (!el) return;
      el.textContent = text;
      el.classList.remove("online", "error");
      if (cls) el.classList.add(cls);
    }

    function updateDurationLabel() {
      const el = $("v5-duration-label");
      if (el) el.textContent = state.duration + " frames · " + state.fps + " fps · " + state.width + "×" + state.height;
    }

    function applyTimeline(tl, opts) {
      opts = opts || {};
      if (!tl || typeof tl !== "object") return;
      const prevSha = state.sceneSha;
      state.timeline = tl;
      state.sceneSha = tl.scene_sha || "";
      state.pathRel = tl.path_rel || null;
      state.width = tl.width || 640;
      state.height = tl.height || 360;
      state.fps = tl.fps || 30;
      state.duration = tl.duration || 120;
      state.maxFrame = Math.max(0, state.duration - 1);
      if (!opts.preserveFrame) {
        state.currentFrame = clamp(state.currentFrame, 0, state.maxFrame);
      } else {
        state.currentFrame = clamp(state.currentFrame, 0, state.maxFrame);
      }
      state.inPoint = state.inPoint != null ? clamp(state.inPoint, 0, state.maxFrame) : null;
      state.outPoint = state.outPoint != null ? clamp(state.outPoint, 1, state.duration) : null;
      setLiveModeActive();
      const wrapper = document.querySelector(".viewport-wrapper");
      if (wrapper) {
        wrapper.classList.add("v5-live-on");
        wrapper.style.aspectRatio = String(state.width / Math.max(1, state.height));
      }
      const compMeta = $("comp-meta");
      if (compMeta) {
        compMeta.innerHTML = '<span class="dot" aria-hidden="true"></span><span>' +
          escapeHtml(state.width + "×" + state.height + " · " + state.fps + " fps · " + state.duration + " frames") +
          (state.pathRel ? " · " + escapeHtml(state.pathRel) : "") + "</span>";
      }
      updateDurationLabel();
      renderTimelineDOM();
      updateWorkAreaReadouts();
      updateFrameReadouts();
      const endInput = $("render-end");
      if (endInput) {
        endInput.max = String(state.duration);
        const cur = parseInt(endInput.value, 10);
        if (!isFinite(cur) || cur > state.duration || cur <= 0) endInput.value = String(Math.min(state.duration, 30));
      }
      const startInput = $("render-start");
      if (startInput) {
        startInput.max = String(Math.max(0, state.duration - 1));
        const curS = parseInt(startInput.value, 10);
        if (!isFinite(curS) || curS >= state.duration) startInput.value = "0";
      }
      if (prevSha && prevSha !== state.sceneSha) resetAudioForScene();
      const sel = $("composition-switcher");
      if (sel && state.pathRel) {
        try { sel.value = state.pathRel; } catch (_) {}
      }
    }

    async function loadTimeline(opts) {
      opts = opts || {};
      try {
        const res = await fetch("/api/timeline", { cache: "no-store" });
        if (!res.ok) throw new Error("timeline HTTP " + res.status);
        const tl = await res.json();
        applyTimeline(tl, opts);
        if (opts.loadSceneText !== false) {
          fetch("/api/scene", { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
            if (j && typeof j.scene === "string") {
              const ed = $("dsl-editor");
              if (ed && !opts.preserveEditor) { ed.value = j.scene; }
            }
          }).catch(function () {});
        }
        await requestLiveFrame(state.currentFrame, { force: true });
        return tl;
      } catch (err) {
        state.lastError = String((err && err.message) || err);
        updateServerStatus("V5 · offline", "error");
        return null;
      }
    }

    async function loadCompositions() {
      try {
        const res = await fetch("/api/compositions", { cache: "no-store" });
        if (!res.ok) return;
        const json = await res.json();
        state.compositions = json.compositions || [];
        const sel = $("composition-switcher");
        if (!sel) return;
        sel.innerHTML = "";
        const folders = json.folders || [];
        if (folders.length) {
          folders.forEach(function (folder) {
            const grp = document.createElement("optgroup");
            grp.label = folder.name;
            (folder.children || []).forEach(function (comp) {
              const opt = document.createElement("option");
              opt.value = comp.path_rel;
              opt.textContent = comp.label + " (" + comp.width + "×" + comp.height + " · " + comp.duration + "f)";
              opt.setAttribute("data-comp-id", comp.id);
              opt.setAttribute("data-folder", folder.name);
              if (comp.path_rel === state.pathRel) opt.selected = true;
              grp.appendChild(opt);
            });
            sel.appendChild(grp);
          });
        } else if (state.compositions.length) {
          state.compositions.forEach(function (comp) {
            const opt = document.createElement("option");
            opt.value = comp.path_rel;
            opt.textContent = comp.label + " (" + comp.width + "×" + comp.height + " · " + comp.duration + "f)";
            if (comp.path_rel === state.pathRel) opt.selected = true;
            sel.appendChild(opt);
          });
        } else {
          const opt = document.createElement("option");
          opt.value = "";
          opt.textContent = "No .rscene compositions found";
          sel.appendChild(opt);
        }
      } catch (_) {}
    }

    async function switchComposition(rel) {
      if (!rel) return;
      pausePlayback();
      try {
        const res = await fetch("/api/load-scene", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: rel })
        });
        const json = await res.json().catch(function () { return {}; });
        if (!res.ok) {
          updateServerStatus("load error: " + (json.error || res.status), "error");
          return;
        }
        state.currentFrame = 0;
        state.inPoint = null;
        state.outPoint = null;
        state.markers = [];
        resetAudioForScene();
        const ed = $("dsl-editor");
        if (ed && typeof json.scene === "string") ed.value = json.scene;
        await loadTimeline({ preserveFrame: false, loadSceneText: false });
        await loadPropsSchema();
        updateServerStatus("V5 · online" + (state.hmrConnected ? " · HMR" : ""), "online");
      } catch (err) {
        state.lastError = String((err && err.message) || err);
      }
    }

    // ================= PROPS SCHEMA LOAD =================
    async function loadPropsSchema() {
      try {
        const res = await fetch("/api/props-schema", { cache: "no-store" });
        if (!res.ok) throw new Error("props-schema HTTP " + res.status);
        const json = await res.json();
        state.propsSchema = json.schema || null;
        const provided = (json.defaults && typeof json.defaults === "object") ? json.defaults : extractSchemaDefaults(json.schema);
        state.propsDefaults = deepClone(provided);
        state.currentProps = projectInitialProps(state.propsSchema || { type: "object" }, provided);
        state.propsDirty = false;
        state.propsErrors = [];
        state.propsValid = true;
        renderPropsInspector();
        runClientValidation();
        validatePropsServer();
      } catch (_) {
        state.propsSchema = null;
        state.currentProps = {};
        renderPropsInspector();
      }
    }

    // ================= RENDER MODAL / JOBS =================
    function openRenderModal() {
      const modal = $("render-modal");
      if (!modal) return;
      modal.hidden = false;
      const endInput = $("render-end");
      if (endInput) {
        const cur = parseInt(endInput.value, 10);
        if (!isFinite(cur) || cur > state.duration || cur <= 0) endInput.value = String(Math.min(state.duration, 30));
        endInput.max = String(state.duration);
      }
      const startInput = $("render-start");
      if (startInput) {
        if (!isFinite(parseInt(startInput.value, 10))) startInput.value = "0";
        startInput.max = String(Math.max(0, state.maxFrame));
      }
    }
    function closeRenderModal() { const m = $("render-modal"); if (m) m.hidden = true; }

    function setRenderStatus(text, isError) {
      const el = $("render-status");
      if (!el) return;
      el.textContent = text;
      el.style.color = isError ? "#fca5a5" : "#94a3b8";
    }

    function closeJobEvents() {
      if (state.jobSource) {
        try { state.jobSource.close(); } catch (_) {}
        state.jobSource = null;
      }
    }

    function updateRenderProgress(progress, percentText) {
      const p = (progress && typeof progress.percent === "number") ? progress.percent : 0;
      const progEl = $("render-progress");
      if (progEl) progEl.value = p;
      const pc = $("render-percent");
      if (pc) pc.textContent = (percentText != null ? percentText : Math.round(p) + "%");
    }

    async function startRenderJob() {
      const modeEl = $("render-mode");
      const mode = modeEl ? modeEl.value : "video";
      const codecEl = $("render-codec");
      const crfEl = $("render-crf");
      const scaleEl = $("render-scale");
      const mutedEl = $("render-muted");
      const pixEl = $("render-pixfmt");
      const startEl = $("render-start");
      const endEl = $("render-end");
      const body = {
        mode: mode,
        codec: codecEl ? codecEl.value : "h264",
        crf: parseInt(crfEl ? crfEl.value : "23", 10) || 0,
        scale: parseFloat(scaleEl ? scaleEl.value : "1") || 1,
        muted: !!(mutedEl && mutedEl.checked),
        pixelFormat: pixEl ? pixEl.value : "yuv420p"
      };
      const startF = Math.max(0, parseInt(startEl ? startEl.value : "0", 10) || 0);
      const endF = Math.max(startF + 1, parseInt(endEl ? endEl.value : String(state.duration), 10) || state.duration);
      if (mode === "still") {
        body.frame = startF;
      } else {
        body.frameRange = [startF, Math.min(state.duration, endF)];
      }
      setRenderStatus("Submitting render job…", false);
      updateRenderProgress({ percent: 0 });
      const startBtn = $("render-start-btn");
      if (startBtn) startBtn.disabled = true;
      try {
        const res = await fetch("/api/jobs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        });
        const json = await res.json().catch(function () { return {}; });
        if (!res.ok) {
          setRenderStatus("Error: " + (json.error || ("HTTP " + res.status)) + (json.code ? " [" + json.code + "]" : ""), true);
          if (startBtn) startBtn.disabled = false;
          return;
        }
        state.activeJobId = json.job_id;
        const cancelBtn = $("render-cancel-btn");
        if (cancelBtn) cancelBtn.disabled = false;
        setRenderStatus("Job " + json.job_id + " queued…", false);
        bindJobEvents(json.job_id);
      } catch (err) {
        setRenderStatus("Error: " + String((err && err.message) || err), true);
        if (startBtn) startBtn.disabled = false;
      }
    }

    function bindJobEvents(jobId) {
      closeJobEvents();
      if (typeof EventSource === "undefined") return;
      const es = new EventSource("/api/jobs/" + encodeURIComponent(jobId) + "/events");
      state.jobSource = es;
      const doneHandler = function () { es.close(); if (state.jobSource === es) state.jobSource = null; };
      es.addEventListener("progress", function (ev) {
        try {
          const data = JSON.parse(ev.data);
          updateRenderProgress(data.progress, Math.round((data.progress && data.progress.percent) || 0) + "%");
          setRenderStatus("Rendering… " + ((data.progress && data.progress.rendered) || 0) + " / " + ((data.progress && data.progress.total) || 0), false);
        } catch (_) {}
      });
      es.addEventListener("done", function (ev) {
        doneHandler();
        let data = {};
        try { data = JSON.parse(ev.data); } catch (_) {}
        updateRenderProgress({ percent: 100 }, "100%");
        setRenderStatus("Done" + (data.output_url ? " · " + data.output_url : ""), false);
        const cancelBtn = $("render-cancel-btn");
        if (cancelBtn) cancelBtn.disabled = true;
        const startBtn = $("render-start-btn");
        if (startBtn) startBtn.disabled = false;
        fetchJobResult(jobId, data.output_url);
      });
      es.addEventListener("error", function (ev) {
        if (ev && ev.data) {
          doneHandler();
          let data = {};
          try { data = JSON.parse(ev.data); } catch (_) {}
          setRenderStatus("Error: " + (data.error || "render failed"), true);
          const cancelBtn = $("render-cancel-btn");
          if (cancelBtn) cancelBtn.disabled = true;
          const startBtn = $("render-start-btn");
          if (startBtn) startBtn.disabled = false;
        }
      });
      es.addEventListener("cancelled", function () {
        doneHandler();
        setRenderStatus("Job cancelled.", false);
        const cancelBtn = $("render-cancel-btn");
        if (cancelBtn) cancelBtn.disabled = true;
        const startBtn = $("render-start-btn");
        if (startBtn) startBtn.disabled = false;
      });
      es.onerror = function () {
        // Server closes SSE cleanly after terminal event; only fetch state if job still active.
        if (!state.activeJobId) return;
        fetch("/api/jobs/" + encodeURIComponent(jobId), { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
          if (j && (j.status === "done" || j.status === "error" || j.status === "cancelled")) {
            doneHandler();
            if (j.status === "done") { updateRenderProgress({percent:100}, "100%"); fetchJobResult(jobId, j.output_url); }
            else if (j.status === "cancelled") setRenderStatus("Job cancelled.", false);
            else setRenderStatus("Error: " + (j.error || "render failed"), true);
          }
        }).catch(function () {});
      };
    }

    function fetchJobResult(jobId, fallbackUrl) {
      fetch("/api/jobs/" + encodeURIComponent(jobId), { cache: "no-store" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (job) {
          if (!job || job.status !== "done" || !job.output_url) return;
          const url = job.output_url;
          const link = $("render-download");
          const img = $("render-preview-img");
          const vid = $("render-preview-video");
          const isStill = job.mode === "still" || /\.png$/i.test(url);
          if (link) {
            link.href = url;
            link.download = isStill ? "render.png" : "render.mp4";
            link.textContent = isStill ? "Download PNG" : "Download MP4";
            link.hidden = false;
          }
          if (img && isStill) { img.src = url; img.hidden = false; }
          if (vid && !isStill) { vid.src = url; vid.hidden = false; }
        }).catch(function () {});
    }

    async function cancelActiveJob() {
      if (!state.activeJobId) return;
      try {
        setRenderStatus("Cancelling job…", false);
        await fetch("/api/jobs/" + encodeURIComponent(state.activeJobId), { method: "DELETE" });
      } catch (_) {}
    }

    // ================= COMMAND PALETTE =================
    const commands = [
      { label: "Play / Pause", hint: "Space", run: function () { togglePlay(); } },
      { label: "Go to Start", hint: "Home", run: function () { pausePlayback(); setFrame(state.inPoint != null ? state.inPoint : 0); } },
      { label: "Go to End", hint: "End", run: function () { pausePlayback(); setFrame(state.outPoint != null ? state.outPoint - 1 : state.maxFrame); } },
      { label: "Set In Point", hint: "I", run: function () { setInPoint(state.currentFrame); } },
      { label: "Set Out Point", hint: "O", run: function () { setOutPoint(state.currentFrame); } },
      { label: "Clear Work Area", hint: "Shift+Backspace", run: function () { clearWorkArea(); } },
      { label: "Add Marker at Playhead", hint: "Ctrl/Cmd+M", run: function () { addMarker(state.currentFrame); } },
      { label: "Open Render Modal…", hint: "R", run: function () { openRenderModal(); } },
      { label: "Export OTIO (.otio)", hint: "", run: function () { const b = $("btn-export-otio"); if (b) b.click(); } },
      { label: "Fit Canvas to View", hint: "double-click", run: function () { fitCanvas(); } },
      { label: "Zoom Canvas In", hint: "+", run: function () { zoomCanvas(1.25); } },
      { label: "Zoom Canvas Out", hint: "−", run: function () { zoomCanvas(0.8); } },
      { label: "Toggle Checkerboard Backdrop", hint: "H", run: function () { toggleCheckerboard(); } },
      { label: "Toggle Master Mute", hint: "M", run: function () { toggleMasterMute(); } },
      { label: "Zoom Timeline In", hint: "", run: function () { zoomTimeline(state.pxPerFrame * 1.5); } },
      { label: "Zoom Timeline Out", hint: "", run: function () { zoomTimeline(state.pxPerFrame / 1.5); } },
      { label: "Toggle Hand Tool", hint: "", run: function () { setHandTool(!state.handTool); } }
    ];
    let paletteSelection = 0;
    let paletteFiltered = commands.slice();

    function renderCommandPalette() {
      const list = $("command-palette-list");
      const input = $("command-palette-input");
      if (!list) return;
      const q = (input ? input.value : "").trim().toLowerCase();
      paletteFiltered = commands.filter(function (c) { return !q || c.label.toLowerCase().indexOf(q) !== -1; });
      if (paletteSelection >= paletteFiltered.length) paletteSelection = Math.max(0, paletteFiltered.length - 1);
      list.innerHTML = "";
      paletteFiltered.forEach(function (cmd, idx) {
        const item = document.createElement("div");
        item.className = "v5-cmd-item" + (idx === paletteSelection ? " selected" : "");
        item.setAttribute("role", "option");
        item.innerHTML = "<span>" + escapeHtml(cmd.label) + '</span><span class="hint">' + escapeHtml(cmd.hint || "") + "</span>";
        item.addEventListener("click", function () { runPaletteCommand(idx); });
        list.appendChild(item);
      });
    }

    function runPaletteCommand(idx) {
      const cmd = paletteFiltered[idx];
      closeModals();
      if (cmd && typeof cmd.run === "function") {
        try { cmd.run(); } catch (_) {}
      }
    }

    function openCommandPalette() {
      const m = $("command-palette");
      if (!m) return;
      m.hidden = false;
      paletteSelection = 0;
      const input = $("command-palette-input");
      if (input) { input.value = ""; try { input.focus(); } catch (_) {} }
      renderCommandPalette();
    }

    function toggleCommandPalette() {
      const m = $("command-palette");
      if (!m) return;
      if (m.hidden) openCommandPalette(); else closeModals();
    }

    function toggleShortcutsModal() {
      const m = $("shortcuts-modal");
      if (!m) return;
      if (m.hidden) { closeModals(); m.hidden = false; } else m.hidden = true;
    }

    function closeModals() {
      ["render-modal", "command-palette", "shortcuts-modal"].forEach(function (id) {
        const m = $(id);
        if (m) m.hidden = true;
      });
    }

    function anyModalOpen() {
      return ["render-modal", "command-palette", "shortcuts-modal"].some(function (id) {
        const m = $(id);
        return m && !m.hidden;
      });
    }

    // ================= KEYBOARD SHORTCUTS =================
    function setHandTool(on) {
      state.handTool = !!on;
      const stage = $("v5-canvas-stage");
      if (stage) stage.classList.toggle("hand-tool", state.handTool);
      const btn = $("btn-hand");
      if (btn) btn.classList.toggle("active", state.handTool);
    }

    function bindKeyboard() {
      document.addEventListener("keydown", function (ev) {
        const target = ev.target || {};
        const tag = (target.tagName || "").toUpperCase();
        const editable = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable === true;

        if (ev.key === "Escape") {
          if (anyModalOpen()) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            if (!$("render-modal").hidden && state.activeJobId) {
              // Closing the modal never cancels a running job.
              const status = $("render-status");
              if (status) status.textContent = (status.textContent || "") + "";
            }
            closeModals();
            return;
          }
          return;
        }

        if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && (ev.key === "k" || ev.key === "K")) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          toggleCommandPalette();
          return;
        }

        if (editable) return; // typing in props/dsl/forms never triggers shortcuts

        if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && (ev.key === "m" || ev.key === "M")) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          addMarker(state.currentFrame);
          return;
        }
        if (ev.metaKey || ev.ctrlKey) return;

        if (ev.altKey && (ev.key === "i" || ev.key === "I")) {
          ev.preventDefault(); ev.stopImmediatePropagation(); clearInPoint(); return;
        }
        if (ev.altKey && (ev.key === "o" || ev.key === "O")) {
          ev.preventDefault(); ev.stopImmediatePropagation(); clearOutPoint(); return;
        }
        if (ev.altKey) return;

        if (ev.code === "Space" || ev.key === " ") {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          state.spaceHeld = true;
          if (ev.repeat) return;
          togglePlay();
          return;
        }
        if (ev.key === "?" || (ev.shiftKey && ev.key === "/")) {
          ev.preventDefault(); ev.stopImmediatePropagation(); toggleShortcutsModal(); return;
        }
        if (ev.key === "j" || ev.key === "J") { ev.preventDefault(); ev.stopImmediatePropagation(); shuttleBackward(); return; }
        if (ev.key === "k" || ev.key === "K") { ev.preventDefault(); ev.stopImmediatePropagation(); stopShuttle(); return; }
        if (ev.key === "l" || ev.key === "L") { ev.preventDefault(); ev.stopImmediatePropagation(); shuttleForward(); return; }
        if (ev.key === "ArrowLeft") { ev.preventDefault(); ev.stopImmediatePropagation(); stepFrame(ev.shiftKey ? -10 : -1); return; }
        if (ev.key === "ArrowRight") { ev.preventDefault(); ev.stopImmediatePropagation(); stepFrame(ev.shiftKey ? 10 : 1); return; }
        if (ev.key === "Home") {
          ev.preventDefault(); ev.stopImmediatePropagation();
          pausePlayback(); setFrame(state.inPoint != null ? state.inPoint : 0); return;
        }
        if (ev.key === "End") {
          ev.preventDefault(); ev.stopImmediatePropagation();
          pausePlayback(); setFrame(state.outPoint != null ? state.outPoint - 1 : state.maxFrame); return;
        }
        if (ev.key === "i" || ev.key === "I") { ev.preventDefault(); ev.stopImmediatePropagation(); setInPoint(state.currentFrame); return; }
        if (ev.key === "o" || ev.key === "O") { ev.preventDefault(); ev.stopImmediatePropagation(); setOutPoint(state.currentFrame); return; }
        if (ev.shiftKey && (ev.key === "Backspace" || ev.key === "Delete")) {
          ev.preventDefault(); ev.stopImmediatePropagation(); clearWorkArea(); return;
        }
        if (ev.key === "m" || ev.key === "M") { ev.preventDefault(); ev.stopImmediatePropagation(); toggleMasterMute(); return; }
        if (ev.key === "h" || ev.key === "H") { ev.preventDefault(); ev.stopImmediatePropagation(); toggleCheckerboard(); return; }
        if (ev.key === "r" || ev.key === "R") { ev.preventDefault(); ev.stopImmediatePropagation(); openRenderModal(); return; }
      }, true);

      document.addEventListener("keyup", function (ev) {
        if (ev.code === "Space" || ev.key === " ") state.spaceHeld = false;
      }, true);

      const paletteInput = $("command-palette-input");
      if (paletteInput) {
        paletteInput.addEventListener("input", function () {
          paletteSelection = 0;
          renderCommandPalette();
        });
        paletteInput.addEventListener("keydown", function (ev) {
          if (ev.key === "ArrowDown") {
            ev.preventDefault(); paletteSelection = Math.min(paletteFiltered.length - 1, paletteSelection + 1); renderCommandPalette();
          } else if (ev.key === "ArrowUp") {
            ev.preventDefault(); paletteSelection = Math.max(0, paletteSelection - 1); renderCommandPalette();
          } else if (ev.key === "Enter") {
            ev.preventDefault(); runPaletteCommand(paletteSelection);
          } else if (ev.key === "Escape") {
            ev.preventDefault(); ev.stopPropagation(); closeModals();
          }
        }, true);
      }
    }

    // ================= BUTTON WIRING =================
    function cloneReplace(id) {
      const old = $(id);
      if (!old) return null;
      const neu = old.cloneNode(true);
      old.replaceWith(neu);
      return neu;
    }

    function bindControls() {
      const btnPlay = cloneReplace("btn-play");
      const btnStart = cloneReplace("btn-start");
      const btnPrev = cloneReplace("btn-prev");
      const btnNext = cloneReplace("btn-next");
      const btnLoop = cloneReplace("btn-loop");
      const btnMute = cloneReplace("btn-mute");
      if (btnPlay) btnPlay.addEventListener("click", togglePlay);
      if (btnStart) btnStart.addEventListener("click", function () { pausePlayback(); setFrame(state.inPoint != null ? state.inPoint : 0); });
      if (btnPrev) btnPrev.addEventListener("click", function () { stepFrame(-1); });
      if (btnNext) btnNext.addEventListener("click", function () { stepFrame(1); });
      if (btnLoop) btnLoop.addEventListener("click", function () {
        state.loopEnabled = !state.loopEnabled;
        btnLoop.classList.toggle("active", state.loopEnabled);
        btnLoop.setAttribute("aria-pressed", String(state.loopEnabled));
      });
      if (btnMute) btnMute.addEventListener("click", toggleMasterMute);

      const vol = $("volume-slider");
      if (vol) vol.addEventListener("input", refreshAudioGain);
      document.querySelectorAll(".speed-btn").forEach(function (btn) {
        btn.addEventListener("click", function () {
          const rate = parseFloat(btn.getAttribute("data-speed") || "1");
          if (isFinite(rate) && rate > 0) {
            state.playbackRate = rate;
            state.loopLastTs = Date.now();
            if (state.playing && audio.buffer) startAudioSource();
          }
        });
      });

      const openRender = $("btn-open-render");
      if (openRender) openRender.addEventListener("click", openRenderModal);
      const closeRender = $("render-close-btn");
      if (closeRender) closeRender.addEventListener("click", closeRenderModal);
      const startBtn = $("render-start-btn");
      if (startBtn) startBtn.addEventListener("click", startRenderJob);
      const cancelBtn = $("render-cancel-btn");
      if (cancelBtn) cancelBtn.addEventListener("click", cancelActiveJob);
      const renderModal = $("render-modal");
      if (renderModal) renderModal.addEventListener("click", function (ev) { if (ev.target === renderModal) closeRenderModal(); });

      const paletteBtn = $("btn-command-palette");
      if (paletteBtn) paletteBtn.addEventListener("click", openCommandPalette);
      const paletteClose = $("command-palette-close");
      if (paletteClose) paletteClose.addEventListener("click", closeModals);
      const paletteModal = $("command-palette");
      if (paletteModal) paletteModal.addEventListener("click", function (ev) { if (ev.target === paletteModal) closeModals(); });

      const shortcutsBtn = $("btn-shortcuts");
      if (shortcutsBtn) shortcutsBtn.addEventListener("click", function () { closeModals(); const m = $("shortcuts-modal"); if (m) m.hidden = false; });
      const shortcutsClose = $("shortcuts-close-btn");
      if (shortcutsClose) shortcutsClose.addEventListener("click", closeModals);
      const shortcutsModal = $("shortcuts-modal");
      if (shortcutsModal) shortcutsModal.addEventListener("click", function (ev) { if (ev.target === shortcutsModal) closeModals(); });

      const compSel = $("composition-switcher");
      if (compSel) compSel.addEventListener("change", function () { switchComposition(compSel.value); });

      // canvas controls
      const handBtn = $("btn-hand");
      if (handBtn) handBtn.addEventListener("click", function () { setHandTool(!state.handTool); });
      const zo = $("btn-zoom-out");
      if (zo) zo.addEventListener("click", function () { zoomCanvas(0.8); });
      const zi = $("btn-zoom-in");
      if (zi) zi.addEventListener("click", function () { zoomCanvas(1.25); });
      const fitBtn = $("btn-fit");
      if (fitBtn) fitBtn.addEventListener("click", fitCanvas);
      const checkerBtn = $("btn-checker");
      if (checkerBtn) checkerBtn.addEventListener("click", toggleCheckerboard);

      // timeline zoom + io controls
      const zoomSlider = $("timeline-zoom");
      if (zoomSlider) zoomSlider.addEventListener("input", function () { zoomTimeline(parseFloat(zoomSlider.value)); });
      const zMinus = $("v5-zoom-minus");
      if (zMinus) zMinus.addEventListener("click", function () { zoomTimeline(state.pxPerFrame - 0.5); });
      const zPlus = $("v5-zoom-plus");
      if (zPlus) zPlus.addEventListener("click", function () { zoomTimeline(state.pxPerFrame + 0.5); });
      const setInBtn = $("btn-set-in");
      if (setInBtn) setInBtn.addEventListener("click", function () { setInPoint(state.currentFrame); });
      const setOutBtn = $("btn-set-out");
      if (setOutBtn) setOutBtn.addEventListener("click", function () { setOutPoint(state.currentFrame); });
      const clearIoBtn = $("btn-clear-io");
      if (clearIoBtn) clearIoBtn.addEventListener("click", clearWorkArea);
    }

    // ================= HMR =================
    function connectHmr() {
      if (typeof EventSource === "undefined") return;
      try {
        const es = new EventSource("/api/hmr");
        state.hmrSource = es;
        es.addEventListener("hmr", function (ev) {
          let data = null;
          try { data = JSON.parse(ev.data); } catch (_) { return; }
          if (!data) return;
          if (data.type === "hello") {
            state.hmrConnected = true;
            state.hmrLastEventAt = Date.now();
            updateServerStatus("V5 · online · HMR", "online");
            return;
          }
          if (data.type === "scene-changed") {
            state.hmrLastEventAt = Date.now();
            const same = (data.path_rel == null) || (state.pathRel == null) || (data.path_rel === state.pathRel);
            if (same) {
              refreshActiveScene({ preserveFrame: true, nocache: true });
            } else {
              loadCompositions();
            }
          }
        });
        es.onopen = function () {
          state.hmrConnected = true;
          updateServerStatus("V5 · online · HMR", "online");
        };
        es.onerror = function () {
          state.hmrConnected = false;
          updateServerStatus("V5 · online", "online");
        };
      } catch (_) {}
    }

    async function refreshActiveScene(opts) {
      opts = opts || {};
      const savedFrame = state.currentFrame;
      const savedPx = state.pxPerFrame;
      const savedZoom = state.canvasZoom;
      const savedSha = state.sceneSha;
      const tl = await loadTimeline({ preserveFrame: true, loadSceneText: true });
      if (tl) {
        state.currentFrame = clamp(savedFrame, 0, state.maxFrame);
        if (state.pxPerFrame !== savedPx) {
          state.pxPerFrame = savedPx;
          renderTimelineDOM();
        }
        state.canvasZoom = savedZoom;
        applyCanvasTransform();
        updateFrameReadouts();
        await requestLiveFrame(state.currentFrame, { nocache: !!opts.nocache, force: true });
        if (savedSha !== tl.scene_sha) {
          resetAudioForScene();
          loadPropsSchema();
        }
      }
    }

    // ================= INIT =================
    async function initV5() {
      // Detach legacy timeline DOM nodes (and their listeners) without changing IDs.
      const oldHeaders = $("track-headers");
      if (oldHeaders) {
        const freshHeaders = oldHeaders.cloneNode(false);
        freshHeaders.innerHTML = "";
        freshHeaders.className = "track-headers v5-track-headers";
        oldHeaders.replaceWith(freshHeaders);
      }
      const oldLanes = $("timeline-lanes");
      if (oldLanes) {
        const freshLanes = oldLanes.cloneNode(false);
        freshLanes.innerHTML = "";
        freshLanes.className = "timeline-lanes-area v5-lanes";
        oldLanes.replaceWith(freshLanes);
      }
      const oldBody = document.querySelector(".timeline-body");
      if (oldBody) oldBody.classList.add("v5-timeline-body");

      // Hide legacy embedded video only once we know the server is online.
      const video = $("studio-video");
      if (video) { try { video.pause(); } catch (_) {} }

      bindControls();
      guardLegacyVideo();
      initTimelineInteractions();
      initCanvasInteractions();
      bindKeyboard();
      applyCanvasTransform();
      updateMuteUI();
      updatePlayPauseUI();

      try {
        const hres = await fetch("/api/health", { cache: "no-store" });
        if (!hres.ok) throw new Error("health HTTP " + hres.status);
        const health = await hres.json();
        if (!health || !health.ok) throw new Error("health not ok");
        state.online = true;
        setLiveModeActive();
        updateServerStatus("V5 · online", "online");
      } catch (_) {
        state.online = false;
        updateServerStatus("V5 · offline", "error");
        return;
      }

      await loadTimeline({ preserveFrame: false });
      await loadCompositions();
      await loadPropsSchema();
      connectHmr();
      applyCanvasTransform();
      updateWorkAreaReadouts();
      window.requestAnimationFrame(playbackTick);

      // Periodic meter decay when audio is silent.
      setInterval(function () {
        if (!audio.ctx || !state.playing) updateMeter(0);
      }, 250);
    }

    // Debug/test bridge.
    window.__STUDIO_V5__ = {
      state: state,
      getState: function () {
        return {
          online: state.online,
          currentFrame: state.currentFrame,
          inPoint: state.inPoint,
          outPoint: state.outPoint,
          duration: state.duration,
          fps: state.fps,
          width: state.width,
          height: state.height,
          sceneSha: state.sceneSha,
          pathRel: state.pathRel,
          pxPerFrame: state.pxPerFrame,
          playing: state.playing,
          playbackRate: state.playbackRate,
          masterMuted: state.masterMuted,
          checkerboard: state.checkerboard,
          handTool: state.handTool,
          canvasZoom: state.canvasZoom,
          lastRenderedFrame: state.lastRenderedFrame,
          lastRenderMs: state.lastRenderMs,
          propsValid: state.propsValid,
          propsErrors: state.propsErrors,
          propsPreviewCount: state.propsPreviewCount,
          propsValidationCount: state.propsValidationCount,
          currentProps: deepClone(state.currentProps),
          markers: state.markers.slice(),
          hmrConnected: state.hmrConnected,
          activeJobId: state.activeJobId,
          lastError: state.lastError,
          sessionId: state.lastSessionId
        };
      },
      setFrame: setFrame,
      requestLiveFrame: requestLiveFrame,
      refreshActiveScene: refreshActiveScene,
      loadTimeline: loadTimeline,
      openRenderModal: openRenderModal,
      closeRenderModal: closeRenderModal
    };

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () {
        initV5().catch(function (err) { state.lastError = String((err && err.message) || err); });
      });
    } else {
      initV5().catch(function (err) { state.lastError = String((err && err.message) || err); });
    }
  })();
"""
