---
name: PetitPad
description: Azure Porcelain Precision Atelier — white-and-blue native gamepad and DualSense haptics workbench
colors:
  cobalt-primary: "#1660D6"
  cobalt-bright: "#2B82FF"
  cobalt-deep: "#104AB0"
  sky-tint: "#EAF3FF"
  sky-pill: "#DCEBFF"
  rail-azure: "#EBF3FF"
  ice-ground: "#F4F8FF"
  porcelain-surface: "#FFFFFF"
  porcelain-soft: "#EDF4FF"
  porcelain-hover: "#E2EEFF"
  hairline-soft: "#DCE8F9"
  hairline-control: "#C6DAF5"
  ink-navy: "#0F2342"
  ink-slate: "#385275"
  ink-steel: "#516C8F"
  status-ok: "#12854D"
  status-ok-bg: "#E6F8EE"
  status-warn: "#9A5B06"
  status-warn-bg: "#FFF5E2"
  status-danger: "#C22536"
  status-danger-bg: "#FFF0F2"
typography:
  headline:
    fontFamily: "\"HarmonyOS Sans SC\", \"MiSans\", \"PingFang SC\", \"Segoe UI Variable\", \"Segoe UI\", \"Microsoft YaHei\", system-ui, -apple-system, sans-serif"
    fontSize: "20px"
    fontWeight: 750
    lineHeight: 1.3
    letterSpacing: "-0.025em"
  title:
    fontFamily: "\"HarmonyOS Sans SC\", \"MiSans\", \"PingFang SC\", \"Segoe UI Variable\", \"Segoe UI\", \"Microsoft YaHei\", system-ui, -apple-system, sans-serif"
    fontSize: "15px"
    fontWeight: 700
    lineHeight: 1.35
    letterSpacing: "-0.02em"
  body:
    fontFamily: "\"HarmonyOS Sans SC\", \"MiSans\", \"PingFang SC\", \"Segoe UI Variable\", \"Segoe UI\", \"Microsoft YaHei\", system-ui, -apple-system, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0em"
  label:
    fontFamily: "\"HarmonyOS Sans SC\", \"MiSans\", \"PingFang SC\", \"Segoe UI Variable\", \"Segoe UI\", \"Microsoft YaHei\", system-ui, -apple-system, sans-serif"
    fontSize: "12.5px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0em"
  mono:
    fontFamily: "\"Cascadia Mono\", \"JetBrains Mono\", \"SFMono-Regular\", Consolas, monospace"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0em"
rounded:
  xs: "7px"
  sm: "10px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.cobalt-primary}"
    textColor: "{colors.porcelain-surface}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 16px"
    height: "34px"
  button-primary-hover:
    backgroundColor: "{colors.cobalt-bright}"
    textColor: "{colors.porcelain-surface}"
  button-ghost:
    backgroundColor: "{colors.porcelain-surface}"
    textColor: "{colors.cobalt-deep}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 13px"
    height: "34px"
  button-danger:
    backgroundColor: "{colors.porcelain-surface}"
    textColor: "{colors.status-danger}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 14px"
    height: "35px"
  card-surface:
    backgroundColor: "{colors.porcelain-surface}"
    textColor: "{colors.ink-navy}"
    rounded: "{rounded.lg}"
    padding: "16px 18px"
  pill-active:
    backgroundColor: "{colors.cobalt-primary}"
    textColor: "{colors.porcelain-surface}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    height: "36px"
---

# Design System: PetitPad

## Overview

**Creative North Star: "Azure Porcelain Precision Atelier"**

PetitPad is an offline, native desktop and Android companion workbench for *星布谷地* (*Petit Planet*). Its visual world pairs luminous porcelain white plates with a committed sky-and-cobalt blue hierarchy, eliminating dark charcoal chrome and heavy gray boxes so hardware connection state, live controller inputs, and DualSense haptic telemetry read immediately at a glance.

The interface follows Operate-mode restraint: primary controls are immediately scannable, long technical explanations and low-level HID diagnostics collapse cleanly behind inline disclosures, and every button responds with crisp, GPU-composited physical feedback—hover lift, snappy press scale, sliding active pill indicators, and subtle icon motion—without interfering with high-frequency rebinding.

**Key Characteristics:**
- Committed white-and-blue shell pairing an azure navigation rail, cool ice-white canvas, pure white work plates, and cobalt primary actions.
- Zero charcoal or pure-black controls; deep porcelain navy carries text and controller linework.
- Continuous GPU-composited sliding active pills across the model switcher, inspector tabs, and haptics view navigation.
- Progressive disclosure for build-mode instructions, hotkey warnings, trigger hysteresis tuning, and low-level HID diagnostics.
- Deliberate visual isolation for emergency stop and destructive reset/exit actions.

## Colors

The palette commits to crisp porcelain whites and calibrated azure-to-cobalt blues, reserving emerald, amber, and crimson strictly for live hardware and safety states.

### Primary
- **Cobalt Primary** (`cobalt-primary`): Primary buttons, active sliding pills, checked toggle switches, active modifier keycaps, and left-grip haptic traces.
- **Cobalt Bright** (`cobalt-bright`): Gradient highlight stop for primary buttons and active focus rings, hover borders, and live stick vectors.
- **Cobalt Deep** (`cobalt-deep`): Ghost button text, keycap text, active status pills, and hover states for solid blue controls.

### Neutral
- **Porcelain Surface** (`porcelain-surface`): Elevated stage plate, inspector panel, cards, action rows, and form inputs.
- **Ice Ground** (`ice-ground`): Primary workspace backdrop and inset diagnostic/oscilloscope wells so white cards read cleanly without heavy shadows.
- **Rail Azure** (`rail-azure`) & **Porcelain Soft** (`porcelain-soft`): Left navigation rail, segmented track wells, and sticky table headers.
- **Hairline Soft** (`hairline-soft`) & **Hairline Control** (`hairline-control`): Crisp 1px blue-tinted panel seams and interactive control borders.
- **Ink Navy** (`ink-navy`), **Ink Slate** (`ink-slate`), **Ink Steel** (`ink-steel`): Primary headings, body copy, and secondary metadata tinted from the blue family to maintain ≥4.5:1 contrast.

### Semantic States
- **Status OK** (`status-ok` / `status-ok-bg`): Active connection, foreground delivery, and verified audio channels.
- **Status Warn** (`status-warn` / `status-warn-bg`): Game out-of-focus notice, UIPI warnings, and unverified audio channels.
- **Status Danger** (`status-danger` / `status-danger-bg`): Isolated emergency stop, shutdown hover, and validation errors.

### Named Rules
**The Zero-Charcoal Rule.** Never use dark gray or pure black (`#1D2129`, `#000000`) for buttons, active pills, keycaps, or checkboxes; primary chrome is always cobalt blue on porcelain white.
**The State-Only Chroma Rule.** Emerald, amber, and crimson appear exclusively on live status indicators, warnings, and isolated safety/destructive controls—never as decorative accents.

## Typography

**UI Sans:** `"HarmonyOS Sans SC", "MiSans", "PingFang SC", "Segoe UI Variable", "Segoe UI", "Microsoft YaHei", system-ui, -apple-system, sans-serif`
**Monospace:** `"Cascadia Mono", "JetBrains Mono", "SFMono-Regular", Consolas, monospace`

**Character:** A single crisp system-native Chinese/Latin UI sans family keeps both offline Windows EXE and Android WebView consistent and sharp, while monospace with `tabular-nums` anchors coordinates, percentages, frequencies, USB IDs, and keycap labels.

### Hierarchy
- **Headline** (`750`, `20px`, `1.3`, `-0.025em`): Haptics workspace header title.
- **Title** (`700`, `14.5px–15px`, `1.35`, `-0.02em`): Controller profile heading and card section headers.
- **Body** (`400`, `12.5px–14px`, `1.45–1.55`): Status copy, collapsible notes, and diagnostic prose.
- **Label** (`600–700`, `11px–12.5px`, `1.4`): Rail labels (`11px` floor), tabs, button text, and form labels.
- **Mono** (`600–700`, `11.5px–12px`): Live stick/trigger telemetry, keycaps, audio format readouts, and diagnostic logs.

### Named Rules
**The 11px Floor Rule.** Interactive labels never drop below `11px` and body prose stays at `12px` or above to guarantee high-DPI legibility.

## Layout

Desktop uses a fixed-viewport three-column shell: a `68px` azure navigation rail on the left, a fluid luminous central stage (`minmax(0, 1fr)`) with safely centered `654px`-max controller showcase and floating bottom switcher, and a collapsible `356px` porcelain inspector on the right. Opening the Windows Haptics view switches smoothly to a two-column layout (`68px minmax(0, 1fr)`) with a `1160px` max-width sticky-header canvas.

Below `1040px`, the shell stacks vertically and the rail transforms into a single horizontal top bar. Below `640px`, compact icon-only rail buttons fit cleanly inside `390px` viewports without clipping, inline telemetry collapses to the Telemetry tab, and two-column haptics grids stack into one column.

## Elevation & Depth

Surfaces rely primarily on tonal contrast between the ice-blue ground and pure porcelain cards separated by `1px` blue-tinted hairlines. Soft blue-tinted offset shadows are reserved for floating chrome (the controller stage plate, top floating pills, bottom model capsule, and primary cobalt buttons) and intensify subtly on pointer hover.

### Shadow Vocabulary
- **Subtle Control Lift** (`0 2px 8px rgba(16, 74, 176, 0.07)`): Active rail tile, floating top pills, hover state on ghost buttons.
- **Stage & Capsule Elevation** (`0 8px 24px rgba(16, 74, 176, 0.09)`): White controller stage plate and bottom model switcher capsule.
- **Cobalt Action Glow** (`0 6px 18px rgba(22, 96, 214, 0.24)`): Primary cobalt button hover and active sliding pills.

### Named Rules
**The Blue-Tinted Depth Rule.** Shadows always carry cool cobalt alpha (`rgba(16, 74, 176, ...)`) with vertical offset—never muddy black shadows or zero-offset halos.

## Shapes

Corners step systematically from tactile controls to outer frames: keycaps (`7px`), standard buttons and inputs (`10px`), rail tiles and cards (`12px–16px`), controller stage frame (`20px`), and status/switcher pills (`999px`).

## Components

### Buttons
Crisp, physical response with explicit GPU-composited property transitions (`transform`, `box-shadow`, `background-color`, `border-color`) under `220ms` using `cubic-bezier(0.23, 1, 0.32, 1)`.
- **Primary:** Cobalt gradient fill (`#2B82FF` → `#1660D6`), white `600` text, `10px` radius, `34px–35px` height, subtle diagonal light sheen sweeping left-to-right on desktop pointer hover, `-1px` hover lift, and `scale(0.965)` on `:active`.
- **Ghost / Secondary:** Pure porcelain white with `1px` control hairline, deep cobalt text, soft sky hover fill + `-1px` lift, and `scale(0.96)` on `:active`.
- **Danger / Emergency:** Isolated visually by margin and hairline separator; porcelain white with crimson outline at rest, switching to crimson wash on hover/focus (`outline-color: crimson`) and emerald solid fill when paused to signal "Resume".

### Sliding Segmented Controls & Tabs
Model switcher (3 slots), inspector tabs (4 slots), and haptics sub-navigation (4 slots) each mount a dedicated indicator element animated directly via `transform: translateX(N * 100%)` over `210–230ms cubic-bezier(0.77, 0, 0.175, 1)`—preserving the DOM nodes so transitions stay fluid and interruptible.

### Toggle Switches & Sliders
Native `<input type="checkbox">` controls render as `36px × 20px` ice-blue-to-cobalt pill switches with a sliding `16px` white thumb (`180ms` ease-out). Range inputs use a `6px` sky-blue track and white cobalt-ringed thumb that scales `1.12` on hover and `0.95` while dragging.

### Collapsible Disclosures
Long explanations, trigger hysteresis controls, hotkey conflict notes, and low-level HID fields live inside hairline-bordered `<details>` blocks with an animated rotating chevron, keeping default screens calm and scannable.

### Tactile Keycap Badges
Porcelain white rounded keycaps (`7px`, circular for face buttons) with subtle bottom edge bevel (`0 1.5px 0 #CFE1FA`); modifier keys and live-pressed actions flip cleanly to solid cobalt with white glyphs.

## Do's and Don'ts

### Do:
- **Do** gate all hover lifts, icon rotations, and sheen sweeps inside `@media (hover: hover) and (pointer: fine)` so touch devices never suffer sticky hover states.
- **Do** ship `@media (prefers-reduced-motion: reduce)` fallbacks that disable pulsing rings, sweeps, and transform travel while keeping instant clarity.
- **Do** keep verbose technical guidance and low-level diagnostic fields inside collapsible `<details>` disclosures.
- **Do** animate sliding tab/segment indicators by setting `transform` directly on the indicator element without rebuilding the container DOM.

### Don't:
- **Don't** introduce dark charcoal buttons, black active pills, or un-tinted gray text on blue surfaces.
- **Don't** use `transition: all`, `ease-in` curves, or `scale(0)` entrances on interactive controls.
- **Don't** place destructive or emergency actions (`停止全部`, `恢复默认`, `退出`) directly adjacent to primary actions without clear visual separation.
- **Don't** rely on external CDNs, icon fonts, or runtime JS frameworks; all UI assets must work offline on Windows and Android.
