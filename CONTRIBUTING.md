# Contributing to ReelForge

Thanks for helping! ReelForge is a single-file Python tool
(`reelforge.py`) plus tests, examples and docs. Keep that shape.

## Ground rules

- **Standard library first.** The core pipeline must keep running with
  nothing but Python + FFmpeg. Optional engines (F5-TTS, edge-tts,
  Pillow) are detected at runtime and degrade gracefully.
- **Subtitles are mandatory.** Any change that can produce a video
  without burned-in subtitles is a regression.
- **Never fake audio.** If narration cannot be produced, the silent
  fallback must warn loudly. Do not add placeholder "voice-like" audio.
- **Respect the zoompan recipe.** Each scene renders from a *single*
  still input; do not feed `zoompan` a looped multi-frame input (see
  "Design decisions" in the README).
- **Honest logging.** The log must always state which TTS engine
  actually ran.

## Development

```bash
python3 -m unittest discover -s tests -v   # must pass before any PR
python3 reelforge.py doctor                # environment sanity check
```

Add unit tests for new logic (parsing, timing, config, engine
selection). Media rendering is verified manually with the bundled
example:

```bash
python3 reelforge.py build --script examples/sample-script.txt \
    --config examples/sample-config.json --out /tmp/demo.mp4
```

When changing rendering, extract frames from the start, middle and end
of the output and confirm motion and burned-in subtitles look right.

## Pull requests

- One topic per PR, with a clear description of the behaviour change.
- Disclose AI assistance if you used it, per the org's contribution
  norms.
- By contributing you agree your work is released under the MIT license.
