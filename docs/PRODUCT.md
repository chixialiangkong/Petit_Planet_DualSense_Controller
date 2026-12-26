# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

PC and Android players of *星布谷地* (*Petit Planet*) connecting Sony DualSense, DualShock 4, Nintendo Switch Pro, Xbox, or domestic XInput/DirectInput gamepads without Steam Input or DS4Windows. They keep this utility beside or behind the game to verify controller recognition, rebind 30+ normal and build-mode actions (including two-key chords and DualSense touchpad swipes), tune stick deadzones/triggers/sensitivity, diagnose USB/Bluetooth/UIPI status, and (on Windows with USB DualSense) configure real-time HD audio haptics, adaptive triggers, and sound-event templates.

## Product Purpose

Give players immediate clarity on whether their controller is connected and delivering valid frames, let them customize every normal/build-mode chord and DualSense haptic parameter in seconds, and stay calm and unobtrusive during frequent back-and-forth checks while playing.

## Positioning

Native Windows HID/XInput/WinMM + WASAPI 4-channel DualSense audio haptics + Android Accessibility touch mapping sharing one zero-dependency static HTML/CSS/JS workbench, requiring no external driver stacks or runtime frameworks.

## Operating Context

- Desktop Windows app window (1280×820 default via Edge/Chrome `--app` mode) served from `127.0.0.1:8765`, polling `/api/state` at ~16 Hz and `/api/feedback/state` at ~8 Hz.
- Android WebView loading `index.html`, `workbench.css`, `workbench-api.js`, and `workbench.js` offline (without `feedback.js`/`feedback.css`).
- Frequent quick tasks: pausing mapping (`F8`), rebinding one action by pressing buttons on the physical pad, toggling DualSense touchpad gesture vs. mouse mode, switching build mode/tool groups, testing rumble/haptic channels, and emergency-stopping haptics.

## Capabilities and Constraints

- Zero external runtime dependencies or CDN fonts/libraries; must run completely offline inside both Windows PyInstaller EXE and Android APK WebView.
- Must preserve all existing DOM IDs, API routes (`/api/*`), state contracts (`window.__BOOT__`, `window.__onAndroidState`, `workbenchApi`), Android shared assets (`index.html`, `workbench.css`, `workbench-api.js`, `workbench.js`), and Windows-injected `feedback.css` / `feedback.js`.
- Must preserve all regression test contracts in `tests/test_gamepad.py`, `tests/test_feedback_engine.py`, `tests/test_feedback_device.py`, and `scripts/verify_windows_bundle.py` (including the 3 interactive SVG controller wireframes, 30+ synced action catalog entries, build-mode overrides, diagnostics tokens, and `color-scheme:light`).
- Scope confirmed by user: unified redesign of both the main controller workbench and the Windows haptics feedback view; keep every feature while streamlining copy and collapsing long explanations/advanced diagnostics into expandable sections.

## Brand Commitments

- Name: **PetitPad** (星布谷地原生手柄工作台).
- User-pinned theme and tone: **white-and-blue** (`白蓝主题`), **clean and concise** (`简洁明了`), with **crisp, responsive modern-tool dynamic button feedback** (hover micro-lift, press spring feedback, smooth sliding active indicators, subtle icon motion — never distracting during high-frequency rebinding).

## Evidence on Hand

- Existing interactive SVG wireframes for DualSense, Xbox, and Switch Pro (`ui/workbench.js`).
- 15 local haptic effect presets under `assets/haptics/`.
- Existing unit and smoke tests (`tests/test_gamepad.py`, `tests/test_feedback_engine.py`, `tests/test_feedback_device.py`, `scripts/smoke_feedback.py`).

## Product Principles

1. **Instant legibility over prose**: controller status, active inputs, and primary toggles read at a glance; verbose warnings and technical diagnostics expand on demand.
2. **One unified vocabulary across both workspaces**: main gamepad controls and Windows DualSense haptics speak the same white-and-blue visual grammar, button hierarchy, and motion language.
3. **Tactile precision**: every clickable control confirms hover, press, and active state cleanly through GPU-composited motion that stays snappy under 220 ms.
4. **Honest hardware feedback**: reflect real connection, report-mode, UIPI, and audio-endpoint state without fabricating telemetry.

## Accessibility & Inclusion

- High contrast on light white-and-blue surfaces (≥4.5:1 body text, ≥3:1 large UI/controls).
- Full keyboard focus visibility (`:focus-visible`), proper ARIA roles/pressed/selected states, touch-safe hover gating (`@media (hover: hover) and (pointer: fine)`), and `@media (prefers-reduced-motion: reduce)` fallbacks.
