"""Assemble and verify a local synthetic reel from deterministic cards and measured speech."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import wave
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial
from importlib.metadata import version
from pathlib import Path

from omemo_content_factory.application.city_news import (
    MARK,
    Beat,
    NewsScript,
    PlanError,
    canonical_json,
    fingerprint,
)
from omemo_content_factory.infrastructure.city_news_cards import HEIGHT, WIDTH, frame
from omemo_content_factory.infrastructure.city_news_speech import LocalSpeech

RENDER_REV = "city-news-local@1"
FPS = 30
SAFE_FONT = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)
_GAP_MS = 100
_MARGIN_MS = 125
_LOCALS = ("PATH", "SystemRoot", "WINDIR", "TMP", "TEMP", "TZ", "HOME", "LANG", "LC_ALL")


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str


@dataclass
class AssetCache:
    root: Path
    reused: int = 0
    created: int = 0

    def obtain(
        self, kind: str, inputs: object, suffix: str, create: Callable[[Path], object]
    ) -> Path:
        key = fingerprint(canonical_json([RENDER_REV, kind, inputs]).encode())
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{key}.{suffix}"
        receipt = self.root / f"{key}.sha256"
        if path.is_file() and receipt.is_file() and receipt.read_text() == sha(path):
            self.reused += 1
            return path
        with tempfile.TemporaryDirectory(prefix="asset-", dir=self.root) as tmp:
            work = Path(tmp) / path.name
            create(work)
            if not work.is_file() or work.stat().st_size == 0:
                raise PlanError(f"Локальный шаг {kind} не создал файл.")
            digest = sha(work)
            work.replace(path)
            stamp = Path(tmp) / "receipt"
            stamp.write_text(digest)
            stamp.replace(receipt)
        self.created += 1
        return path


def sha(path: Path) -> str:
    return fingerprint(path.read_bytes())


def find_font(explicit: Path | None) -> Path:
    if explicit and explicit.is_file():
        return explicit.resolve()
    if explicit:
        raise PlanError("Указанный файл шрифта не найден.")
    for name in SAFE_FONT:
        path = Path(name)
        if path.is_file():
            return path
    raise PlanError("Укажите --font с кириллическим TTF; например DejaVu Sans Bold.")


def profile(requested_font: Path | None) -> tuple[Path, dict[str, str]]:
    from PIL import __version__ as pillow_version

    font = find_font(requested_font)
    return font, {
        "renderer": RENDER_REV,
        "font_sha256": sha(font),
        "pillow": pillow_version,
        "speech": version("espeakng-loader"),
    }


def _ff(
    tool: str, args: list[str], cwd: Path, *, verbose: bool = False
) -> subprocess.CompletedProcess[str]:
    path = shutil.which(tool)
    if path is None:
        raise PlanError(f"Не найден {tool}; установите локальный FFmpeg с libx264 и libass.")
    flags = ["-nostdin", "-hide_banner"] if tool == "ffmpeg" else ["-hide_banner"]
    try:
        return subprocess.run(
            [path, *flags, "-v", "info" if verbose else "error", *args],
            cwd=cwd,
            env={k: os.environ[k] for k in _LOCALS if k in os.environ},
            check=True,
            text=True,
            capture_output=True,
            timeout=150,
        )
    except subprocess.CalledProcessError as error:
        raise PlanError(f"{tool}: {error.stderr.strip()[-900:]}") from error
    except subprocess.TimeoutExpired as error:
        raise PlanError(f"{tool}: локальная операция превысила 150 с.") from error


def _chunks(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?;])\s+", text)
    return [chunk for sentence in sentences for chunk in textwrap.wrap(sentence, width=65)]


def _silence(wav: wave.Wave_write, frames: int) -> None:
    if frames < 0:
        raise PlanError("Речь не помещается в сцену. Сократите текст, а не обрезайте слова.")
    wav.writeframesraw(b"\0\0" * frames)


def _write_pcm(speech: LocalSpeech, fragment: str, target: Path) -> int:
    return target.write_bytes(speech.say(fragment).samples)


def _voice(
    cache: AssetCache, speech: LocalSpeech, script: NewsScript, output: Path
) -> tuple[Cue, ...]:
    cues = []
    rate = speech.rate
    with wave.open(str(output), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for beat in script.beats:
            start, end = (t * rate // 1000 for t in beat.range_ms)
            cursor = start + rate * _MARGIN_MS // 1000
            _silence(wav, cursor - start)
            for fragment in _chunks(beat.spoken):
                item = cache.obtain(
                    "speech",
                    [speech.identity, fragment, rate],
                    "pcm",
                    partial(_write_pcm, speech, fragment),
                )
                pcm = item.read_bytes()
                frames = len(pcm) // 2
                if len(pcm) % 2 or frames <= 0 or cursor + frames > end:
                    raise PlanError(f"{beat.id}: речь не помещается в сцену; слова не обрезаны.")
                wav.writeframesraw(pcm)
                cues.append(Cue(cursor * 1000 // rate, (cursor + frames) * 1000 // rate, fragment))
                cursor += frames
                gap = min(end - cursor, rate * _GAP_MS // 1000)
                _silence(wav, gap)
                cursor += gap
            _silence(wav, end - cursor)
    _validate_cues(cues, script.planned_duration_ms)
    return tuple(cues)


def _validate_cues(cues: list[Cue], duration: int) -> None:
    previous = 0
    for cue in cues:
        if not (previous <= cue.start_ms < cue.end_ms <= duration):
            raise PlanError("Метки субтитров не монотонны или выходят за пределы ролика.")
        previous = cue.end_ms
    if not cues:
        raise PlanError("Не построен таймлайн речи.")


def _stamp(ms: int, ass: bool = False) -> str:
    seconds, millisecond = divmod(ms, 1000)
    minutes, s = divmod(seconds, 60)
    hours, m = divmod(minutes, 60)
    if ass:
        return f"{hours}:{m:02}:{s:02}.{millisecond // 10:02}"
    return f"{hours:02}:{m:02}:{s:02},{millisecond:03}"


def _captions(cues: tuple[Cue, ...], folder: Path, family: str) -> None:
    lines = []
    srt = []
    for i, cue in enumerate(cues, 1):
        content = "\n".join(textwrap.wrap(cue.text, width=34))
        srt.append(f"{i}\n{_stamp(cue.start_ms)} --> {_stamp(cue.end_ms)}\n{content}\n")
        # Strip ASS control sequences. User text is never interpolated into a filter command.
        safe = content.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
        safe = safe.replace("\n", r"\N")
        lines.append(
            f"Dialogue: 0,{_stamp(cue.start_ms, True)},{_stamp(cue.end_ms, True)},"
            f"Default,,0,0,0,,{safe}"
        )
    (folder / "preview.srt").write_text("\n".join(srt), encoding="utf-8")
    (folder / "captions.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\nWrapStyle: 2\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{family},32,&H00FFFFFF,&H00FFFFFF,&H20101B26,&H20101B26,"
        "-1,0,0,0,100,100,0,0,3,7,0,2,70,70,256,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n" + "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def _card(cache: AssetCache, script: NewsScript, beat: Beat, font: Path, font_hash: str) -> Path:
    anchor_data = asdict(script.schematic) if beat.visual.startswith("schematic:") else None
    inputs = [
        version("pillow"),
        font_hash,
        script.city.display_name,
        script.brand_version,
        anchor_data,
        beat.visual,
        beat.overlay,
        beat.range_ms[1],
        script.planned_duration_ms,
    ]
    return cache.obtain("frame", inputs, "png", partial(frame, script, beat, font))


def preview_diagrams(
    script: NewsScript, workspace: Path, requested_font: Path | None = None
) -> dict[str, str]:
    font = find_font(requested_font)
    font_hash = sha(font)
    cache = AssetCache(workspace / "assets")
    return {
        beat.id: str(_card(cache, script, beat, font, font_hash))
        for beat in script.beats
        if beat.visual.startswith("schematic:")
    }


def _frames(cache: AssetCache, script: NewsScript, font: Path, folder: Path) -> None:
    font_hash = sha(font)
    listing = ["ffconcat version 1.0"]
    for index, beat in enumerate(script.beats, 1):
        asset = _card(cache, script, beat, font, font_hash)
        name = f"card-{index:02}.png"
        shutil.copyfile(asset, folder / name)
        duration = (beat.range_ms[1] - beat.range_ms[0]) / 1000
        listing.extend([f"file {name}", f"duration {duration:.3f}"])
    listing.append(f"file card-{len(script.beats):02}.png")
    (folder / "cards.ffconcat").write_text("\n".join(listing) + "\n")


def _join(folder: Path, duration: float) -> None:
    _ff(
        "ffmpeg",
        [
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            "cards.ffconcat",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            "speech.wav",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            "fps=30,setsar=1,ass=captions.ass:fontsdir=fonts",
            "-af",
            "loudnorm=I=-16:LRA=7:TP=-1.7",
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-crf",
            "20",
            "-preset",
            "fast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            "-threads",
            "2",
            "preview.mp4",
        ],
        folder,
    )


def _measure(folder: Path, target_seconds: float) -> dict[str, object]:
    result = _ff(
        "ffprobe",
        [
            "-protocol_whitelist",
            "file,pipe",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            "preview.mp4",
        ],
        folder,
    )
    info = json.loads(result.stdout)
    streams = info.get("streams", [])
    video, audio = _stream_profiles(streams)
    av_delta = abs(float(str(video["duration"])) - float(str(audio["duration"])))
    duration = float(info["format"]["duration"])
    if not (35 <= duration <= 50 and abs(duration - target_seconds) <= 0.1 and av_delta <= 0.1):
        raise PlanError("Длительность или синхронность итогового файла вне допуска.")
    decoding = _ff(
        "ffmpeg",
        [
            "-xerror",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            "preview.mp4",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-af",
            "loudnorm=I=-16:LRA=7:TP=-1.7:print_format=json",
            "-f",
            "null",
            "-",
        ],
        folder,
        verbose=True,
    )
    matches = re.findall(r'\{\s*"input_i".*?\}', decoding.stderr, flags=re.DOTALL)
    if not matches:
        raise PlanError("FFmpeg не вернул измерение звука.")
    stats = json.loads(matches[-1])
    loudness, peak = float(stats["input_i"]), float(stats["input_tp"])
    if not (-18 <= loudness <= -14 and peak <= -1.0):
        raise PlanError(f"Громкость вне допуска: {loudness} LUFS, {peak} dBTP.")
    return {
        "duration_s": duration,
        "av_delta_s": av_delta,
        "loudness_lufs": loudness,
        "true_peak_dbtp": peak,
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
        "codecs": "H.264 yuv420p + AAC",
        "decode": "ok",
    }


def _stream_profiles(
    streams: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object]]:
    if len(streams) != 2 or [s.get("codec_type") for s in streams] != ["video", "audio"]:
        raise PlanError("Ожидаются ровно две дорожки: видео и речь.")
    video, audio = streams
    expected = {
        "codec_name": "h264",
        "width": WIDTH,
        "height": HEIGHT,
        "pix_fmt": "yuv420p",
        "sample_aspect_ratio": "1:1",
        "avg_frame_rate": "30/1",
        "r_frame_rate": "30/1",
    }
    if (
        any(video.get(key) != value for key, value in expected.items())
        or audio.get("codec_name") != "aac"
    ):
        raise PlanError("Профиль видео или звука не соответствует вертикальному пилоту.")
    return video, audio


def render(
    script: NewsScript, workspace: Path, folder: Path, requested_font: Path | None = None
) -> dict[str, object]:
    from PIL import ImageFont

    font = find_font(requested_font)
    family = (ImageFont.truetype(str(font), 32).getname()[0] or "").replace(",", " ")
    if not re.fullmatch(r"[\w .-]{1,60}", family):
        raise PlanError("Название шрифта не подходит для безопасной сборки субтитров.")
    cache = AssetCache(workspace / "assets")
    fonts = folder / "fonts"
    fonts.mkdir()
    shutil.copyfile(font, fonts / "local.ttf")
    # Approved cards and voice are content-keyed checkpoints that survive interruption.
    _frames(cache, script, font, folder)
    speech = LocalSpeech()
    speech.open()
    try:
        cues = _voice(cache, speech, script, folder / "speech.wav")
    finally:
        speech.close()
    _captions(cues, folder, family)
    seconds = script.planned_duration_ms / 1000
    _join(folder, seconds)
    report = _measure(folder, seconds)
    report.update(
        voice=speech.identity,
        cue_count=len(cues),
        external_operations=0,
        paid_operations=0,
        new_assets=cache.created,
        reused_assets=cache.reused,
        city_id=script.city.id,
        run_id=script.run_id,
        plan_sha256=script.digest,
        renderer=RENDER_REV,
        synthetic=True,
        watermark=MARK,
        public_export_allowed=False,
    )
    (folder / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report
