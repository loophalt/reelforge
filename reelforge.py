#!/usr/bin/env python3
"""ReelForge — one-command faceless video factory.

Input : a plain-text scene script + a JSON config.
Output: a finished vertical (9:16) MP4 with narration (voice-cloned when an
        F5-TTS reference sample is supplied), per-scene zoompan motion
        visuals, and burned-in subtitles. Subtitles are mandatory — a
        ReelForge video is never produced without them.

Pipeline
--------
1. Parse the script into scenes.
2. Synthesise per-scene narration with a pluggable TTS engine
   (f5tts -> edge-tts -> none/silent, with automatic fallback).
3. Build an SRT from the scene texts, timed to the *measured* audio
   durations.
4. Render one motion segment per scene from a single still (zoompan),
   then concatenate the segments.
5. Second pass: mux narration, burn the SRT, loudness-normalise.

Only the Python standard library is required; FFmpeg/ffprobe must be on
PATH. PIL (Pillow) is used for generated stills when available, with an
FFmpeg lavfi fallback. See README.md for the full guide.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

__version__ = "0.1.0"

# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------


def log(msg: str) -> None:
    print(f"[ReelForge] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[ReelForge] WARNING: {msg}", flush=True)


def banner(msg: str) -> None:
    line = "!" * 72
    print(f"\n{line}\n[ReelForge] {msg}\n{line}\n", flush=True)


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "engine": "auto",  # auto | f5tts | edge-tts | none
    "voice": "en-US-AriaNeural",  # edge-tts voice
    "voice_sample": None,  # path to reference audio for F5-TTS cloning
    "voice_sample_text": None,  # transcript of the reference audio
    "words_per_minute": 150,  # narration pace estimate (planning / silent)
    "min_scene_seconds": 2.5,
    "font": "DejaVu Sans",
    "subtitle_font_size": 20,
    "subtitle_margin_v": 64,
    "crf": 20,
    "preset": "medium",
}


def load_config(path: str | None) -> dict:
    """Load a JSON config file over the defaults."""
    cfg = dict(DEFAULT_CONFIG)
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            user_cfg = json.load(fh)
        if not isinstance(user_cfg, dict):
            raise ValueError(f"Config file {path} must contain a JSON object")
        cfg.update(user_cfg)
    return cfg


# --------------------------------------------------------------------------
# Script parsing
# --------------------------------------------------------------------------


@dataclass
class Scene:
    text: str
    title: str = ""
    image: str | None = None
    index: int = 0
    duration: float = 0.0  # filled in after narration synthesis
    audio_path: str | None = None
    still_path: str | None = None
    segment_path: str | None = None


def _derive_title(text: str, index: int) -> str:
    words = text.split()
    if not words:
        return f"Scene {index + 1}"
    return " ".join(words[:6]).rstrip(",.;:!?") + ("..." if len(words) > 6 else "")


def _parse_block(lines: list[str], index: int) -> Scene | None:
    text_lines: list[str] = []
    title = ""
    image = None
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith("@image:"):
            image = line.split(":", 1)[1].strip() or None
        elif low.startswith("@title:"):
            title = line.split(":", 1)[1].strip()
        elif line.startswith("#"):
            # A markdown-ish heading inside a block acts as the title.
            if not title:
                title = line.lstrip("#").strip()
        else:
            text_lines.append(line)
    text = " ".join(text_lines).strip()
    if not text and not title:
        return None
    if not title:
        title = _derive_title(text, index)
    return Scene(text=text, title=title, image=image, index=index)


def parse_script(script_text: str) -> list[Scene]:
    """Parse a script into scenes.

    Scenes are separated either by ``## Scene`` marker lines or by blank
    lines. Inside a scene, ``@image: <path-or-prompt>`` and
    ``@title: <text>`` directives may appear; every other non-empty line
    is narration text.
    """
    lines = script_text.replace("\r\n", "\n").split("\n")
    blocks: list[list[str]] = []
    current: list[str] = []
    has_markers = any(re.match(r"^##\s+", ln.strip()) for ln in lines)
    for ln in lines:
        stripped = ln.strip()
        if has_markers and re.match(r"^##\s+", stripped):
            if current:
                blocks.append(current)
            current = []
            continue
        if not has_markers and stripped == "":
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(ln)
    if current:
        blocks.append(current)

    scenes: list[Scene] = []
    for block in blocks:
        scene = _parse_block(block, len(scenes))
        if scene is not None:
            scenes.append(scene)
    for i, scene in enumerate(scenes):
        scene.index = i
    return scenes


# --------------------------------------------------------------------------
# Duration estimation + SRT
# --------------------------------------------------------------------------


def estimate_duration(text: str, words_per_minute: float) -> float:
    """Estimate narration seconds for a text at a given speaking pace."""
    words = len(text.split())
    if words == 0:
        return 0.0
    return words / max(words_per_minute, 1.0) * 60.0


def srt_timestamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    ms_total = int(round(seconds * 1000))
    ms = ms_total % 1000
    s = (ms_total // 1000) % 60
    m = (ms_total // 60000) % 60
    h = ms_total // 3600000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def split_cues(text: str, max_words: int = 9) -> list[str]:
    """Split narration text into subtitle-sized chunks.

    Sentences are kept whole when short enough; long sentences are chunked
    by word count so no cue is unreadably long.
    """
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    cues: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        words = sentence.split()
        if len(words) <= max_words:
            cues.append(sentence)
        else:
            for i in range(0, len(words), max_words):
                cues.append(" ".join(words[i : i + max_words]))
    return cues


def build_srt(scenes: list[Scene]) -> str:
    """Build an SRT timed to each scene's measured duration.

    Within a scene, its duration is distributed across cues in proportion
    to cue length, so subtitles track the narration.
    """
    out: list[str] = []
    cue_no = 1
    offset = 0.0
    for scene in scenes:
        cues = split_cues(scene.text)
        if not cues or scene.duration <= 0:
            offset += scene.duration
            continue
        total_chars = sum(max(len(c), 1) for c in cues)
        t = offset
        for cue in cues:
            share = max(len(cue), 1) / total_chars
            cue_dur = scene.duration * share
            start, end = t, min(t + cue_dur, offset + scene.duration)
            out.append(f"{cue_no}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{cue}\n")
            cue_no += 1
            t = end
        offset += scene.duration
    return "\n".join(out)


# --------------------------------------------------------------------------
# FFmpeg helpers
# --------------------------------------------------------------------------


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def probe_duration(path: str) -> float:
    result = run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "csv=p=0", path,
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {result.stderr.strip()}")
    return float(result.stdout.strip())


def make_silence(path: str, duration: float, sample_rate: int = 44100) -> None:
    result = run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i",
            f"anullsrc=r={sample_rate}:cl=stereo",
            "-t", f"{duration:.3f}", "-c:a", "pcm_s16le", path,
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg silence generation failed: {result.stderr.strip()}")


# --------------------------------------------------------------------------
# TTS engines (pluggable, with fallback)
# --------------------------------------------------------------------------

ENGINE_ORDER = ["f5tts", "edge-tts", "none"]


class EngineError(RuntimeError):
    """Raised when a TTS engine cannot synthesise."""


def engine_status(name: str, cfg: dict) -> tuple[bool, str]:
    """Return (available, reason) for an engine under the given config."""
    if name == "f5tts":
        if not cfg.get("voice_sample"):
            return False, "no voice_sample configured (F5-TTS needs a reference sample)"
        if not os.path.isfile(str(cfg["voice_sample"])):
            return False, f"voice_sample not found: {cfg['voice_sample']}"
        if not cfg.get("voice_sample_text"):
            return False, "no voice_sample_text configured (transcript of the sample)"
        if (
            importlib.util.find_spec("f5_tts") is not None
            or shutil.which("f5-tts_infer-cli")
            or shutil.which("f5-tts")
        ):
            return True, "F5-TTS present"
        return False, "f5-tts is not installed"
    if name == "edge-tts":
        if importlib.util.find_spec("edge_tts") is not None or shutil.which("edge-tts"):
            return True, "edge-tts present"
        return False, "edge-tts is not installed (pip install edge-tts)"
    if name == "none":
        return True, "silent fallback is always available"
    return False, f"unknown engine: {name}"


def engine_candidates(cfg: dict) -> list[str]:
    """Ordered engines to try, starting from the configured choice."""
    requested = str(cfg.get("engine", "auto")).lower()
    if requested == "auto":
        return list(ENGINE_ORDER)
    if requested in ENGINE_ORDER:
        return ENGINE_ORDER[ENGINE_ORDER.index(requested) :]
    warn(f"Unknown engine '{requested}' in config — falling back to auto order")
    return list(ENGINE_ORDER)


def _synth_f5tts(text: str, cfg: dict, out_wav: str) -> None:
    """Clone the configured reference voice with F5-TTS (CLI)."""
    cli = shutil.which("f5-tts_infer-cli") or shutil.which("f5-tts")
    if cli:
        cmd = [cli]
    else:
        cmd = [sys.executable, "-m", "f5_tts.infer.infer_cli"]
    out_dir = os.path.dirname(os.path.abspath(out_wav))
    stem = os.path.splitext(os.path.basename(out_wav))[0]
    cmd += [
        "--model", "F5TTS_v1_Base",
        "--ref_audio", str(cfg["voice_sample"]),
        "--ref_text", str(cfg["voice_sample_text"]),
        "--gen_text", text,
        "--output_dir", out_dir,
        "--output_file", stem,
    ]
    result = run(cmd, timeout=1800)
    if result.returncode != 0:
        raise EngineError(f"F5-TTS failed: {(result.stderr or result.stdout)[-500:]}")
    produced = os.path.join(out_dir, stem + ".wav")
    if not os.path.isfile(produced):
        # Some versions append a suffix; pick the newest wav in the dir.
        wavs = [
            os.path.join(out_dir, f)
            for f in os.listdir(out_dir)
            if f.endswith(".wav") and stem in f
        ]
        if not wavs:
            raise EngineError("F5-TTS reported success but produced no wav file")
        produced = max(wavs, key=os.path.getmtime)
    if os.path.abspath(produced) != os.path.abspath(out_wav):
        shutil.move(produced, out_wav)


def _patch_edge_tts_ssl() -> None:
    """Make edge-tts trust the OS CA store as well as certifi's bundle.

    edge-tts pins an SSL context built from certifi only; behind corporate
    proxies that intercept TLS with an internal CA (present in the OS
    store), verification fails. Loading the default certs too fixes that
    without disabling verification. Best effort — never fatal.
    """
    try:
        import ssl

        import certifi
        import edge_tts.communicate
        import edge_tts.network
        import edge_tts.voices

        ctx = ssl.create_default_context(cafile=certifi.where())
        ctx.load_default_certs()
        edge_tts.network.SSL_CTX = ctx
        edge_tts.communicate.SSL_CTX = ctx
        edge_tts.voices.SSL_CTX = ctx
    except Exception:
        pass


def _synth_edge_tts(text: str, cfg: dict, out_mp3: str) -> None:
    """Synthesise with edge-tts (Microsoft neural voices, needs internet)."""
    _patch_edge_tts_ssl()

    async def _save() -> None:
        import edge_tts

        kwargs: dict = {}
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        if proxy:
            kwargs["proxy"] = proxy
        comm = edge_tts.Communicate(text, str(cfg.get("voice", "en-US-AriaNeural")), **kwargs)
        await comm.save(out_mp3)

    try:
        asyncio.run(_save())
    except Exception as exc:  # network, service, voice errors all land here
        raise EngineError(f"edge-tts failed: {exc}") from exc
    if not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) == 0:
        raise EngineError("edge-tts produced an empty file")


def synthesize_scene(engine: str, scene: Scene, cfg: dict, workdir: str) -> float:
    """Synthesise one scene's narration; returns the measured duration.

    The normalised per-scene WAV is stored on ``scene.audio_path`` and is
    exactly ``scene.duration`` long (padded with silence if needed).
    """
    raw = os.path.join(workdir, f"scene-{scene.index:03d}-raw")
    final_wav = os.path.join(workdir, f"scene-{scene.index:03d}.wav")
    if engine == "none":
        duration = max(
            estimate_duration(scene.text, float(cfg["words_per_minute"])),
            float(cfg["min_scene_seconds"]),
        )
        make_silence(final_wav, duration)
        scene.audio_path = final_wav
        scene.duration = duration
        return duration

    if engine == "f5tts":
        _synth_f5tts(scene.text, cfg, raw + ".wav")
        raw_path = raw + ".wav"
    elif engine == "edge-tts":
        _synth_edge_tts(scene.text, cfg, raw + ".mp3")
        raw_path = raw + ".mp3"
    else:
        raise EngineError(f"unknown engine: {engine}")

    measured = probe_duration(raw_path)
    duration = max(measured, float(cfg["min_scene_seconds"]))
    result = run(
        [
            "ffmpeg", "-y", "-i", raw_path, "-af", "apad",
            "-t", f"{duration:.3f}", "-ar", "44100", "-ac", "2",
            "-c:a", "pcm_s16le", final_wav,
        ]
    )
    if result.returncode != 0:
        raise EngineError(f"audio normalisation failed: {result.stderr.strip()[-400:]}")
    scene.audio_path = final_wav
    scene.duration = duration
    return duration


def synthesize_all(scenes: list[Scene], cfg: dict, workdir: str) -> str:
    """Synthesise narration for all scenes; returns the engine that ran.

    Walks the candidate list: unavailable engines are skipped with the
    reason logged, a failing engine falls back to the next one, and the
    silent ``none`` engine is the guaranteed last resort.
    """
    candidates = engine_candidates(cfg)
    for engine in candidates:
        available, reason = engine_status(engine, cfg)
        if not available:
            log(f"Engine '{engine}' unavailable — {reason}. Trying next.")
            continue
        if engine == "none":
            banner(
                "NO TTS ENGINE AVAILABLE — narration will be a SILENT track. "
                "The video will have motion and burned-in subtitles but NO VOICE. "
                "Install edge-tts (pip install edge-tts) or configure an "
                "F5-TTS voice_sample to get narration."
            )
        log(f"Narrating with engine: {engine} ({reason})")
        try:
            for scene in scenes:
                synthesize_scene(engine, scene, cfg, workdir)
        except EngineError as exc:
            warn(f"Engine '{engine}' failed mid-run: {exc}. Falling back.")
            continue
        return engine
    # engine_candidates always ends with "none", which never fails; this is
    # only a defensive guard.
    raise EngineError("no TTS engine could run")


# --------------------------------------------------------------------------
# Visuals — stills and motion segments
# --------------------------------------------------------------------------

# (top colour, bottom colour) pairs, cycled per scene.
_PALETTES = [
    ((24, 42, 84), (10, 12, 32)),     # deep blue
    ((88, 28, 72), (24, 8, 28)),      # plum
    ((12, 84, 72), (6, 28, 30)),      # teal
    ((110, 56, 16), (36, 18, 6)),     # amber night
    ((52, 30, 96), (16, 10, 34)),     # violet
    ((16, 70, 44), (6, 26, 18)),      # emerald
]


def _pil_still(scene: Scene, cfg: dict, path: str, w: int, h: int) -> None:
    from PIL import Image, ImageDraw, ImageFont

    top, bottom = _PALETTES[scene.index % len(_PALETTES)]
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img, "RGBA")
    for y in range(h):
        t = y / max(h - 1, 1)
        draw.line(
            [(0, y), (w, y)],
            fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)),
        )
    # Soft centre glow so the zoom has something to travel through.
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w * 0.15, h * 0.18, w * 0.85, h * 0.55], fill=(38, 38, 44))
    from PIL import ImageFilter

    img = Image.blend(img, Image.composite(glow, img, glow.convert("L")), 0.35)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    draw = ImageDraw.Draw(img, "RGBA")

    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    font_path = next((p for p in font_paths if os.path.isfile(p)), None)

    def get_font(size: int):
        if font_path:
            try:
                return ImageFont.truetype(font_path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    # Big translucent scene number (drawn on an overlay so the alpha
    # actually blends — ImageDraw on an RGB image drops it).
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    num_font = get_font(int(h * 0.16))
    odraw.text(
        (w * 0.08, h * 0.06),
        f"{scene.index + 1:02d}",
        font=num_font,
        fill=(255, 255, 255, 52),
    )
    # Title, word-wrapped, centred in the upper-middle area.
    title = scene.title or f"Scene {scene.index + 1}"
    words, lines, cur = title.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if len(trial) <= 22:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    title_font = get_font(int(w * 0.075))
    y = h * 0.30
    for line in lines[:4]:
        bbox = draw.textbbox((0, 0), line, font=title_font)
        tw = bbox[2] - bbox[0]
        draw.text(((w - tw) / 2, y), line, font=title_font, fill=(245, 245, 240, 255))
        y += int(h * 0.055)
    # If the script named an image prompt (not a real file), show it
    # small and wrapped, low on the frame, clear of the subtitle band.
    if scene.image and not os.path.isfile(scene.image):
        prompt_font = get_font(int(w * 0.036))
        words, plines, cur = scene.image.split(), [], ""
        for word in words:
            trial = (cur + " " + word).strip()
            if len(trial) <= 34:
                cur = trial
            else:
                if cur:
                    plines.append(cur)
                cur = word
        if cur:
            plines.append(cur)
        py = h * 0.84
        for line in plines[:3]:
            bbox = odraw.textbbox((0, 0), line, font=prompt_font)
            odraw.text(
                ((w - (bbox[2] - bbox[0])) / 2, py),
                line,
                font=prompt_font,
                fill=(255, 255, 255, 110),
            )
            py += int(h * 0.026)
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    img.save(path, "PNG")


def _ffmpeg_still(scene: Scene, cfg: dict, path: str, w: int, h: int) -> None:
    top, _ = _PALETTES[scene.index % len(_PALETTES)]
    hexcol = "0x%02x%02x%02x" % top
    title = (scene.title or f"Scene {scene.index + 1}").replace("'", "").replace(":", " ")
    vf = (
        f"color=c={hexcol}:s={w}x{h}:d=1,"
        f"drawtext=text='{title}':fontcolor=white:fontsize={int(w * 0.07)}:"
        f"x=(w-text_w)/2:y=h*0.35,format=rgb24"
    )
    result = run(["ffmpeg", "-y", "-f", "lavfi", "-i", vf, "-frames:v", "1", path])
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg still generation failed: {result.stderr.strip()[-400:]}")


def make_still(scene: Scene, cfg: dict, workdir: str) -> str:
    """Produce the still for a scene at 1.5x output size (zoom headroom)."""
    w = int(cfg["width"]) * 3 // 2
    h = int(cfg["height"]) * 3 // 2
    out = os.path.join(workdir, f"scene-{scene.index:03d}-still.png")
    if scene.image and os.path.isfile(scene.image):
        # User-supplied image: scale/crop to the still canvas.
        result = run(
            [
                "ffmpeg", "-y", "-i", scene.image,
                "-vf",
                f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                "-frames:v", "1", out,
            ]
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"could not use image {scene.image}: {result.stderr.strip()[-300:]}"
            )
    elif importlib.util.find_spec("PIL") is not None:
        _pil_still(scene, cfg, out, w, h)
    else:
        _ffmpeg_still(scene, cfg, out, w, h)
    scene.still_path = out
    return out


def render_segment(scene: Scene, cfg: dict) -> str:
    """Render one scene's motion segment from its SINGLE still.

    Proven recipe (do not "optimise" this): the still enters ffmpeg as one
    frame — no ``-loop`` — and zoompan expands that one frame into the
    scene's frames. Feeding zoompan a looped multi-frame input makes it
    re-expand every input frame, which silently wrecks scene timing.
    """
    fps = int(cfg["fps"])
    frames = max(int(round(scene.duration * fps)), 1)
    w, h = int(cfg["width"]), int(cfg["height"])
    dur = frames / fps
    if scene.index % 2 == 0:
        z = f"1+0.40*on/{frames}"  # slow push-in
    else:
        z = f"1.40-0.40*on/{frames}"  # slow pull-out
    fade_out_start = max(dur - 0.3, 0.0)
    vf = (
        f"zoompan=z='{z}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'"
        f":d={frames}:s={w}x{h}:fps={fps},"
        f"fade=t=in:st=0:d=0.3,fade=t=out:st={fade_out_start:.3f}:d=0.3,"
        f"format=yuv420p"
    )
    out = os.path.join(
        os.path.dirname(scene.still_path), f"scene-{scene.index:03d}-seg.mp4"
    )
    result = run(
        [
            "ffmpeg", "-y", "-i", scene.still_path,
            "-vf", vf, "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-r", str(fps), out,
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"segment render failed for scene {scene.index + 1}: "
            f"{result.stderr.strip()[-500:]}"
        )
    scene.segment_path = out
    return out


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def _write_concat_list(paths: list[str], list_path: str) -> None:
    with open(list_path, "w", encoding="utf-8") as fh:
        for p in paths:
            fh.write(f"file '{os.path.abspath(p)}'\n")


def _escape_subtitles_path(path: str) -> str:
    return (
        os.path.abspath(path)
        .replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
    )


def assemble(scenes: list[Scene], srt_path: str, cfg: dict, workdir: str, out_path: str) -> str:
    video_list = os.path.join(workdir, "video-list.txt")
    _write_concat_list([s.segment_path for s in scenes], video_list)
    silent_video = os.path.join(workdir, "video.mp4")
    result = run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", video_list,
         "-c", "copy", silent_video]
    )
    if result.returncode != 0:
        raise RuntimeError(f"video concat failed: {result.stderr.strip()[-400:]}")

    audio_list = os.path.join(workdir, "audio-list.txt")
    _write_concat_list([s.audio_path for s in scenes], audio_list)
    narration = os.path.join(workdir, "narration.wav")
    result = run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", audio_list,
         "-c:a", "pcm_s16le", narration]
    )
    if result.returncode != 0:
        raise RuntimeError(f"audio concat failed: {result.stderr.strip()[-400:]}")

    # Second pass: burn subtitles + loudness-normalise + encode final MP4.
    style = (
        f"FontName={cfg['font']},FontSize={cfg['subtitle_font_size']},Bold=1,"
        f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Shadow=0,"
        f"Alignment=2,MarginV={cfg['subtitle_margin_v']}"
    )
    vf = f"subtitles=filename='{_escape_subtitles_path(srt_path)}':force_style='{style}'"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    result = run(
        [
            "ffmpeg", "-y", "-i", silent_video, "-i", narration,
            "-vf", vf, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:v", "libx264", "-preset", str(cfg["preset"]), "-crf", str(cfg["crf"]),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", "-shortest", out_path,
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(f"final encode failed: {result.stderr.strip()[-600:]}")
    return out_path


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------


def build(script_path: str, cfg: dict, out_path: str, workdir: str) -> dict:
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg/ffprobe not found on PATH — install FFmpeg first")
    with open(script_path, "r", encoding="utf-8") as fh:
        scenes = parse_script(fh.read())
    if not scenes:
        raise ValueError(f"no scenes found in script: {script_path}")
    os.makedirs(workdir, exist_ok=True)
    log(f"Parsed {len(scenes)} scene(s) from {os.path.basename(script_path)}")

    engine_used = synthesize_all(scenes, cfg, workdir)
    total = sum(s.duration for s in scenes)
    log(f"Narration ready: engine={engine_used}, total duration {total:.1f}s")

    srt_path = os.path.join(workdir, "subtitles.srt")
    with open(srt_path, "w", encoding="utf-8") as fh:
        fh.write(build_srt(scenes))
    log(f"Subtitles written: {srt_path}")

    for scene in scenes:
        make_still(scene, cfg, workdir)
        render_segment(scene, cfg)
        log(f"Scene {scene.index + 1}: segment rendered ({scene.duration:.1f}s)")

    assemble(scenes, srt_path, cfg, workdir, out_path)
    size_mb = os.path.getsize(out_path) / (1024 * 1024)
    log(f"DONE: {out_path} ({size_mb:.1f} MB, {total:.1f}s, engine={engine_used})")
    if engine_used == "none":
        banner(
            "REMINDER: this video has NO VOICE — narration fell back to the "
            "silent engine. See the warnings above for how to enable speech."
        )
    return {
        "output": out_path,
        "engine": engine_used,
        "duration": total,
        "scenes": len(scenes),
        "size_bytes": os.path.getsize(out_path),
    }


def doctor(cfg: dict) -> None:
    print(f"ReelForge {__version__} — environment check")
    print(f"  python        : {sys.version.split()[0]} ({sys.executable})")
    if ffmpeg_available():
        ver = run(["ffmpeg", "-version"]).stdout.splitlines()[0]
        print(f"  ffmpeg        : {ver}")
    else:
        print("  ffmpeg        : MISSING (required)")
    pil = importlib.util.find_spec("PIL")
    print(f"  Pillow        : {'present (rich stills)' if pil else 'absent (ffmpeg stills)'}")
    for name in ENGINE_ORDER:
        ok, reason = engine_status(name, cfg)
        print(f"  engine {name:<8}: {'AVAILABLE' if ok else 'unavailable'} — {reason}")
    chosen = engine_candidates(cfg)
    print(f"  engine order  : {' -> '.join(chosen)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reelforge",
        description="One-command faceless video factory: script -> narration "
        "-> motion visuals -> burned-in subtitles -> MP4.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="build a video from a script")
    p_build.add_argument("--script", required=True, help="scene script (plain text)")
    p_build.add_argument("--config", default=None, help="JSON config file")
    p_build.add_argument("--out", default=None, help="output MP4 path")
    p_build.add_argument("--workdir", default=None, help="intermediates directory")
    p_build.add_argument(
        "--engine", default=None, choices=ENGINE_ORDER + ["auto"],
        help="force a TTS engine (overrides config)",
    )

    p_doc = sub.add_parser("doctor", help="check environment and TTS engines")
    p_doc.add_argument("--config", default=None, help="JSON config file")

    args = parser.parse_args(argv)
    cfg = load_config(getattr(args, "config", None))

    if args.command == "doctor":
        doctor(cfg)
        return 0

    if args.engine:
        cfg["engine"] = args.engine
    out = args.out or os.path.splitext(os.path.basename(args.script))[0] + ".mp4"
    workdir = args.workdir or (os.path.splitext(os.path.abspath(out))[0] + "-work")
    try:
        build(args.script, cfg, os.path.abspath(out), os.path.abspath(workdir))
    except (RuntimeError, ValueError) as exc:
        print(f"[ReelForge] ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
