# ReelForge

**One-command faceless video factory.**

Give ReelForge a plain-text scene script and it hands you back a finished
vertical video: narrated (in a cloned voice, if you supply a reference
sample), with motion visuals and burned-in subtitles.

```bash
python3 reelforge.py build --script examples/sample-script.txt \
    --config examples/sample-config.json --out my-reel.mp4
```

ReelForge grew out of a production workflow for faceless short-form
channels, where every video was assembled by hand: record or clone the
narration, time subtitles to it, animate stills, burn captions, normalise
loudness. ReelForge is that recipe as a single tool.

## Why

Faceless channels live or die on output volume, and the bottleneck is
never ideas — it is the repetitive assembly. Existing tools either lock
you into a hosted editor, watermark the output, or skip the steps that
make a reel feel finished (real subtitles timed to the actual narration,
loudness normalisation, per-scene motion instead of a static slideshow).
ReelForge does the whole boring pipeline locally, for free, in one
command.

## Pipeline

1. **Script parsing** — scenes are separated by blank lines or
   `## Scene` markers. Optional `@title:` and `@image:` directives per
   scene.
2. **Narration** — pluggable TTS engines, tried in priority order with
   automatic fallback (see below). Per-scene audio durations are
   *measured*, never guessed, once a real engine has spoken.
3. **Subtitles** — an SRT is generated from the narration script and
   timed to the measured per-scene audio durations, then burned in.
   Subtitles are **mandatory**: ReelForge never ships a video without
   them.
4. **Visuals** — each scene gets a still (your image, or a generated
   gradient still with the scene title) and is rendered as its own
   motion segment with a slow zoom (alternating push-in / pull-out).
5. **Assembly** — segments are concatenated, narration is muxed, the
   SRT is burned in a second pass, and loudness is normalised
   (`loudnorm`, I=-16 LUFS).

## Requirements

- Python 3.10+ (standard library only)
- FFmpeg + ffprobe on PATH
- Optional: Pillow (richer generated stills), edge-tts (neural voices),
  F5-TTS (voice cloning)

Check your setup any time:

```bash
python3 reelforge.py doctor
```

## Script format

```text
@title: The City That Never Sleeps
@image: a city skyline at night, neon lights on wet streets
Every night, this city rewrites itself in light.

@title: The Quiet Hours
But just before dawn, there is a quiet hour.
```

- Scenes are separated by a blank line, or by `## Scene` marker lines.
- `@image:` — if the value is an existing file, it becomes the scene's
  still. Otherwise it is treated as an image prompt and printed on the
  generated still (a placeholder while you produce real artwork).
- `@title:` — shown on generated stills; derived from the text when
  omitted.
- Everything else is narration text.

See [`examples/`](examples/) for a complete sample script and config.

## TTS engines

Engines are tried in this order; the log always tells you which engine
actually ran.

| Engine    | What it does                                              | Needs |
|-----------|-----------------------------------------------------------|-------|
| `f5tts`   | Zero-shot **voice cloning** with F5-TTS                   | `pip install f5-tts`, a reference sample + its transcript in config |
| `edge-tts`| Microsoft neural voices (many languages, female/male)     | `pip install edge-tts`, internet |
| `none`    | Silent track, timed from word count — with loud warnings  | nothing |

Set `"engine"` in the config to `auto` (default), or pin one engine;
fallback still walks down the list if the chosen engine fails.

### Supplying a voice sample for cloning

Record or pick 5–15 seconds of clean speech in the target voice, then:

```json
{
  "engine": "f5tts",
  "voice_sample": "voice/sample.wav",
  "voice_sample_text": "The exact words spoken in sample.wav."
}
```

Only clone voices you own or have explicit permission to use.

## Configuration

Config is a JSON file; every key is optional. Defaults:

| Key                  | Default            | Meaning |
|----------------------|--------------------|---------|
| `width` / `height`   | `1080` / `1920`    | Output size. Use `1920`/`1080` for 16:9. |
| `fps`                | `30`               | Frames per second |
| `engine`             | `"auto"`           | `auto` \| `f5tts` \| `edge-tts` \| `none` |
| `voice`              | `en-US-AriaNeural` | edge-tts voice name |
| `voice_sample`       | `null`             | Reference audio for F5-TTS cloning |
| `voice_sample_text`  | `null`             | Transcript of the reference audio |
| `words_per_minute`   | `150`              | Pace estimate (planning + silent engine timing) |
| `min_scene_seconds`  | `2.5`              | Minimum scene length |
| `font`               | `DejaVu Sans`      | Subtitle font (must be visible to libass) |
| `subtitle_font_size` | `20`               | Subtitle size (libass units) |
| `subtitle_margin_v`  | `64`               | Subtitle distance from the bottom (libass units) |
| `crf` / `preset`     | `20` / `medium`    | x264 encode quality/speed |

## Design decisions

- **One segment per scene, from a single still.** Each scene's still
  enters FFmpeg as exactly one frame and `zoompan` expands it to the
  scene's frame count; segments are then concatenated. Feeding `zoompan`
  a looped, multi-frame input instead makes it re-expand *every* input
  frame — the total duration still looks right under a final `-t`, but
  the first scene silently swallows the video. This bug cost a full
  rebuild once; the recipe here is the fix, and it is verified by
  frame-checking the demo output.
- **Subtitles from the script, timed by measured audio.** The SRT is
  generated from the same text that was narrated, with each scene's real
  audio duration distributed across its cues. No separate transcription
  step, no drift.
- **Never fake audio.** If no speech engine can run, ReelForge says so
  loudly, produces a silent track timed from word count, and still
  delivers the motion + subtitles — flagged, never disguised.
- **Stdlib-first.** The pipeline core needs nothing beyond Python and
  FFmpeg, so it runs anywhere, including CI and small VMs.

## Roadmap

- Word-level subtitle timing from TTS boundary events
- Ken Burns pan directions and crossfade transitions
- Music bed mixing with ducking
- Batch mode (a folder of scripts -> a folder of reels)
- Pluggable image generation (local diffusion APIs)

## Development

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
