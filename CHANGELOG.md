# Changelog

## 0.1.0 — 2026-12-03

First public release.

- One-command pipeline: scene script + JSON config -> finished MP4.
- Script parsing with blank-line or `## Scene` separation and
  `@title:` / `@image:` per-scene directives.
- Pluggable narration engines with automatic fallback:
  F5-TTS zero-shot voice cloning, edge-tts neural voices, and a silent
  last-resort engine that warns loudly instead of faking audio.
- Subtitles generated from the narration script, timed to measured
  per-scene audio durations, always burned in (bold white with black
  outline, bottom-third placement).
- Per-scene zoompan motion segments rendered from single stills
  (alternating push-in / pull-out) and concatenated — the recipe that
  avoids the looped-input zoompan timing bug.
- Generated stills via Pillow (gradient + scene number + title) with an
  FFmpeg lavfi fallback; user-supplied images supported.
- Loudness normalisation (loudnorm I=-16 LUFS), H.264/AAC MP4 output,
  9:16 by default and 16:9 via config.
- `doctor` command for environment and engine checks.
- Unit tests for parsing, SRT timing, duration estimation, config
  loading and engine fallback.
