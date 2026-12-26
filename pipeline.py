import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = BASE_DIR / "input"
BUILD_DIR = BASE_DIR / "build"
MOTION_DIR = BASE_DIR / "motion"
OUTPUT_DIR = BASE_DIR / "output"
STYLE_DIR = BASE_DIR / "Style Reference"

DEFAULT_SCRIPT = INPUT_DIR / "script.txt"
DEFAULT_VOICE_FILE = BUILD_DIR / "voice.mp3"
DEFAULT_CAPTIONS_JSON = BUILD_DIR / "captions.json"
DEFAULT_CAPTIONS_SRT = BUILD_DIR / "captions.srt"
DEFAULT_CAPTIONS_ASS = BUILD_DIR / "captions.ass"
DEFAULT_MOTION_HTML = MOTION_DIR / "index.html"
DEFAULT_MOTION_OVERLAY = BUILD_DIR / "motion_overlay.mp4"
DEFAULT_FINAL_OUTPUT = OUTPUT_DIR / "final_reel.mp4"

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30
AUDIO_SAMPLE_RATE = 48000
TARGET_LUFS = -14.0
TARGET_TP = -1.5
TARGET_LRA = 11.0
DEFAULT_PRIMARY_COLOR = "&H00FFFFFF"
DEFAULT_HIGHLIGHT_COLOR = "&H0000FFFF"


def ensure_dirs():
    for folder in (INPUT_DIR, BUILD_DIR, MOTION_DIR, OUTPUT_DIR, STYLE_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def run_cmd(cmd: List[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{result.stderr}")
    return result


def get_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    return float(run_cmd(cmd).stdout.strip())


def find_background_music(explicit_path: Optional[str] = None) -> Optional[Path]:
    if explicit_path:
        path = Path(explicit_path)
        if not path.is_absolute():
            path = (BASE_DIR / path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Background music file not found: {path}")
        return path

    if not STYLE_DIR.exists():
        return None

    tracks = sorted(
        f for f in STYLE_DIR.iterdir()
        if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
    )
    return tracks[0] if tracks else None


def synthesize_voiceover(
    script_path: Path,
    output_audio: Path,
    voice: str = "en-US-AndrewNeural",
    rate: str = "+0%",
    pitch: str = "+0Hz",
):
    if not script_path.exists():
        raise FileNotFoundError(f"Script file not found: {script_path}")

    script_text = script_path.read_text(encoding="utf-8").strip()
    if not script_text:
        raise ValueError(f"Script file is empty: {script_path}")

    edge_tts_bin = shutil.which("edge-tts")
    if edge_tts_bin:
        cmd = [edge_tts_bin]
    else:
        cmd = [sys.executable, "-m", "edge_tts"]

    cmd.extend([
        "--voice", voice,
        f"--rate={rate}",
        f"--pitch={pitch}",
        "--file", str(script_path),
        "--write-media", str(output_audio),
    ])
    run_cmd(cmd)


def format_srt_time(seconds: float) -> str:
    total_ms = int(round(max(0.0, seconds) * 1000))
    hrs, rem = divmod(total_ms, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    total_cs = int(round(max(0.0, seconds) * 100))
    hrs, rem = divmod(total_cs, 360_000)
    mins, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    return text.replace("{", r"\{").replace("}", r"\}")


def escape_filter_path(path: Path) -> str:
    return path.as_posix().replace(":", r"\:").replace("'", r"\'")


def build_caption_data(
    segments: Any,
    duration: float,
    chunk_size: int = 3,
    uppercase: bool = True,
    voice: str = "en-US-AndrewNeural",
) -> Dict[str, Any]:
    words_flat: List[Dict[str, Any]] = []
    chunks: List[Dict[str, Any]] = []
    cursor_end = 0.0

    def norm_text(raw: str) -> str:
        cleaned = raw.strip()
        return cleaned.upper() if uppercase else cleaned

    for seg in segments:
        seg_words = [w for w in (getattr(seg, "words", None) or []) if w.word and w.word.strip()]
        if not seg_words:
            text = norm_text(getattr(seg, "text", ""))
            if not text:
                continue
            start_t = max(cursor_end, float(seg.start))
            end_t = max(start_t + 0.1, float(seg.end))
            cursor_end = end_t
            tokens = text.split()
            span = (end_t - start_t) / max(1, len(tokens))
            fake_words = []
            for idx, tok in enumerate(tokens):
                ws = round(start_t + idx * span, 3)
                we = round(start_t + (idx + 1) * span, 3)
                entry = {"word": tok, "start": ws, "end": we}
                fake_words.append(entry)
                words_flat.append(entry)
            for i in range(0, len(fake_words), chunk_size):
                grp = fake_words[i : i + chunk_size]
                chunks.append({"start": grp[0]["start"], "end": grp[-1]["end"], "words": grp})
            continue

        normalized: List[Dict[str, Any]] = []
        for w in seg_words:
            ws = max(cursor_end, float(w.start))
            we = max(ws + 0.04, float(w.end))
            cursor_end = we
            entry = {"word": norm_text(w.word), "start": round(ws, 3), "end": round(we, 3)}
            normalized.append(entry)
            words_flat.append(entry)

        for i in range(0, len(normalized), chunk_size):
            grp = normalized[i : i + chunk_size]
            chunks.append({
                "start": grp[0]["start"],
                "end": grp[-1]["end"],
                "words": grp,
            })

    return {
        "duration": round(duration, 3),
        "width": DEFAULT_WIDTH,
        "height": DEFAULT_HEIGHT,
        "fps": DEFAULT_FPS,
        "voice": voice,
        "words": words_flat,
        "chunks": chunks,
    }


def write_srt(caption_data: Dict[str, Any], srt_path: Path):
    blocks: List[str] = []
    for idx, chunk in enumerate(caption_data["chunks"], start=1):
        start_t = format_srt_time(chunk["start"])
        end_t = format_srt_time(max(chunk["end"], chunk["start"] + 0.05))
        text = " ".join(w["word"] for w in chunk["words"]).strip()
        if not text:
            continue
        blocks.append(f"{idx}\n{start_t} --> {end_t}\n{text}\n")
    srt_path.write_text("\n".join(blocks), encoding="utf-8")


def write_ass(
    caption_data: Dict[str, Any],
    ass_path: Path,
    highlight_color: str = DEFAULT_HIGHLIGHT_COLOR,
    primary_color: str = DEFAULT_PRIMARY_COLOR,
    pop_scale: int = 112,
):
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {DEFAULT_WIDTH}
PlayResY: {DEFAULT_HEIGHT}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Viral,Arial,68,{primary_color},{highlight_color},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,60,60,340,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for chunk in caption_data["chunks"]:
        words = chunk["words"]
        tokens = [escape_ass_text(w["word"]) for w in words]
        for active_idx, active_word in enumerate(words):
            start_sec = active_word["start"]
            if active_idx < len(words) - 1:
                end_sec = max(start_sec + 0.02, words[active_idx + 1]["start"])
            else:
                end_sec = max(start_sec + 0.05, active_word["end"])

            styled: List[str] = []
            for j, tok in enumerate(tokens):
                if j == active_idx:
                    styled.append(
                        f"{{\\c{highlight_color}&\\fscx{pop_scale}\\fscy{pop_scale}}}{tok}"
                        f"{{\\c{primary_color}&\\fscx100\\fscy100}}"
                    )
                else:
                    styled.append(tok)

            lines.append(
                f"Dialogue: 0,{format_ass_time(start_sec)},{format_ass_time(end_sec)},"
                f"Viral,,0,0,0,,{' '.join(styled)}"
            )

    ass_path.write_text("\n".join(lines), encoding="utf-8")


def transcribe_voiceover(
    audio_path: Path,
    json_path: Path,
    srt_path: Path,
    ass_path: Path,
    model_name: str = "base",
    chunk_size: int = 3,
    uppercase: bool = True,
    voice: str = "en-US-AndrewNeural",
    highlight_color: str = DEFAULT_HIGHLIGHT_COLOR,
) -> Dict[str, Any]:
    import numpy as np
    from faster_whisper import WhisperModel

    duration = get_duration(audio_path)
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio_path), "-f", "f32le", "-acodec", "pcm_f32le", "-ar", "16000", "-ac", "1", "-"], stdout=subprocess.PIPE, check=True).stdout
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(np.frombuffer(pcm, dtype=np.float32), word_timestamps=True)

    caption_data = build_caption_data(
        segments,
        duration=duration,
        chunk_size=max(1, chunk_size),
        uppercase=uppercase,
        voice=voice,
    )

    json_path.write_text(json.dumps(caption_data, indent=2), encoding="utf-8")
    write_srt(caption_data, srt_path)
    write_ass(caption_data, ass_path, highlight_color=highlight_color)
    return caption_data


def derive_hook_title(script_path: Path, fallback: str = "Your Kinetic Reel") -> str:
    if not script_path.exists():
        return fallback
    raw = script_path.read_text(encoding="utf-8").strip()
    if not raw:
        return fallback
    first_sentence = re.split(r"(?<=[.!?])\s+", raw)[0].strip()
    words = first_sentence.split()
    return " ".join(words[:7]) if words else fallback


def sync_motion_html(
    motion_html: Path,
    caption_data: Dict[str, Any],
    show_captions: bool,
    title: str,
    badge: str = "Viral Reel Studio",
    kicker: str = "Automated 9:16 Pipeline",
):
    if not motion_html.exists():
        raise FileNotFoundError(f"HyperFrames composition not found: {motion_html}")

    duration_str = f"{float(caption_data['duration']):.3f}"
    html = motion_html.read_text(encoding="utf-8")

    # Sync root data-duration and timed HUD clip data-duration (compiler reads these statically)
    html, root_count = re.subn(
        r'(id="root"[^>]*?data-duration=")[^"]*(")',
        rf'\g<1>{duration_str}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )
    if root_count == 0:
        html = re.sub(
            r'(data-composition-id="[^"]+"[^>]*?data-duration=")[^"]*(")',
            rf'\g<1>{duration_str}\g<2>',
            html,
            count=1,
            flags=re.DOTALL,
        )

    html = re.sub(
        r'(id="hud"[^>]*?data-duration=")[^"]*(")',
        rf'\g<1>{duration_str}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )

    payload = {
        "duration": caption_data["duration"],
        "title": title,
        "badge": badge,
        "kicker": kicker,
        "showCaptions": show_captions,
        "chunks": caption_data["chunks"],
    }
    safe_json = json.dumps(payload, indent=2).replace("</", "<\\/")
    html, data_count = re.subn(
        r'(<script\s+id="reel-data"\s+type="application/json">).*?(</script>)',
        lambda m: f"{m.group(1)}\n{safe_json}\n  {m.group(2)}",
        html,
        count=1,
        flags=re.DOTALL,
    )
    if data_count == 0:
        raise RuntimeError(
            f'Could not find <script id="reel-data" type="application/json"> in {motion_html}'
        )

    motion_html.write_text(html, encoding="utf-8")

    # Keep a synced copy alongside index.html for inspection/live preview
    (motion_html.parent / "captions.json").write_text(
        json.dumps(caption_data, indent=2),
        encoding="utf-8",
    )


def render_hyperframes(
    motion_html: Path,
    output_video: Path,
    fps: int = DEFAULT_FPS,
    quality: str = "looks",
    run_lint: bool = False,
):
    npx_bin = shutil.which("npx")
    if not npx_bin:
        raise RuntimeError("npx was not found on PATH. Install Node.js 22+ to render HyperFrames.")

    work_dir = motion_html.parent
    if run_lint:
        print("Running HyperFrames lint...")
        run_cmd([npx_bin, "hyperframes", "lint"], cwd=work_dir)

    cmd = [
        npx_bin, "hyperframes", "render",
        "--composition", motion_html.name,
        "--output", str(output_video.resolve()),
        "--fps", str(fps),
    ]
    if quality in ("draft", "high"):
        cmd.extend(["--quality", quality])

    run_cmd(cmd, cwd=work_dir)


def mux_final_reel(
    motion_video: Path,
    voice_audio: Path,
    output_video: Path,
    caption_mode: str = "srt",
    srt_path: Optional[Path] = None,
    ass_path: Optional[Path] = None,
    normalize_audio: bool = True,
    music_track: Optional[Path] = None,
    music_volume: float = 0.22,
):
    duration = get_duration(voice_audio)

    vf_filters: List[str] = [
        f"scale={DEFAULT_WIDTH}:{DEFAULT_HEIGHT}:force_original_aspect_ratio=increase",
        f"crop={DEFAULT_WIDTH}:{DEFAULT_HEIGHT}",
        f"fps={DEFAULT_FPS}",
    ]

    if caption_mode == "srt" and srt_path and srt_path.exists():
        escaped = escape_filter_path(srt_path)
        force_style = (
            "Alignment=10,Fontsize=18,PrimaryColour=&H00FFFFFF,"
            "OutlineColour=&H00000000,Outline=2"
        )
        vf_filters.append(f"subtitles='{escaped}':force_style='{force_style}'")
    elif caption_mode == "ass" and ass_path and ass_path.exists():
        escaped = escape_filter_path(ass_path)
        vf_filters.append(f"ass='{escaped}'")

    vf_chain = ",".join(vf_filters)

    voice_chain = f"[1:a]aresample={AUDIO_SAMPLE_RATE},aformat=channel_layouts=stereo"
    if normalize_audio:
        voice_chain += f",loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
        voice_chain += f",aresample={AUDIO_SAMPLE_RATE},aformat=channel_layouts=stereo"

    cmd = [
        "ffmpeg", "-y",
        "-i", str(motion_video),
        "-i", str(voice_audio),
    ]

    if music_track is not None:
        fade_dur = min(1.5, max(0.2, duration * 0.25))
        fade_start = max(0.0, duration - fade_dur)
        cmd.extend(["-stream_loop", "-1", "-i", str(music_track)])
        filter_complex = (
            f"[0:v]{vf_chain}[outv];"
            f"{voice_chain},asplit=2[voice_mix][voice_sc];"
            f"[2:a]aresample={AUDIO_SAMPLE_RATE},aformat=channel_layouts=stereo,"
            f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,"
            f"volume={music_volume:.3f},"
            f"afade=t=out:st={fade_start:.3f}:d={fade_dur:.3f}[music_bed];"
            f"[music_bed][voice_sc]sidechaincompress="
            f"threshold=0.03:ratio=8:attack=20:release=350:makeup=1[music_ducked];"
            f"[voice_mix][music_ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[outa]"
        )
        cmd.extend([
            "-filter_complex", filter_complex,
            "-map", "[outv]", "-map", "[outa]",
        ])
    else:
        filter_complex = f"[0:v]{vf_chain}[outv];{voice_chain}[outa]"
        cmd.extend([
            "-filter_complex", filter_complex,
            "-map", "[outv]", "-map", "[outa]",
        ])

    cmd.extend([
        "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SAMPLE_RATE), "-ac", "2",
        "-shortest",
        str(output_video),
    ])
    run_cmd(cmd)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="End-to-end 9:16 Reel pipeline: Edge TTS -> faster-whisper -> HyperFrames -> FFmpeg."
    )
    parser.add_argument("--script", default=str(DEFAULT_SCRIPT), help="Input script text file (default: input/script.txt).")
    parser.add_argument("--voice", default="en-US-AndrewNeural", help="Edge TTS voice name (default: en-US-AndrewNeural).")
    parser.add_argument("--rate", default="+0%", help="Edge TTS speaking rate (e.g. +10%%, -5%%).")
    parser.add_argument("--pitch", default="+0Hz", help="Edge TTS pitch adjustment (e.g. +2Hz).")
    parser.add_argument("--model", default="base", help="faster-whisper model size (default: base).")
    parser.add_argument("--words-per-chunk", type=int, default=3, help="Words per caption chunk (default: 3).")
    parser.add_argument("--case", choices=("upper", "original"), default="upper", help="Caption letter casing.")
    parser.add_argument(
        "--caption-mode",
        choices=("srt", "ass", "hyperframes", "none"),
        default="srt",
        help="Where captions render: srt (FFmpeg SRT), ass (karaoke pop), hyperframes (HTML kinetic text), or none.",
    )
    parser.add_argument("--title", default=None, help="Override center hook title shown before captions.")
    parser.add_argument("--badge", default="Viral Reel Studio", help="Top-left badge label.")
    parser.add_argument("--kicker", default="Automated 9:16 Pipeline", help="Hook kicker label.")
    parser.add_argument("--highlight-color", default=DEFAULT_HIGHLIGHT_COLOR, help="ASS BBGGRR active word color.")
    parser.add_argument("--hf-quality", choices=("draft", "looks", "high"), default="looks", help="HyperFrames render quality.")
    parser.add_argument("--lint", action="store_true", help="Run `npx hyperframes lint` before rendering.")
    parser.add_argument("--music", default=None, help="Background music track (defaults to first audio file in Style Reference/).")
    parser.add_argument("--no-music", action="store_true", help="Disable background music ducking.")
    parser.add_argument("--music-volume", type=float, default=0.22, help="Base music level before ducking (default: 0.22).")
    parser.add_argument("--no-normalize", action="store_true", help="Disable -14 LUFS loudness normalization.")
    parser.add_argument("--skip-tts", action="store_true", help="Reuse existing build/voice.mp3.")
    parser.add_argument("--skip-transcribe", action="store_true", help="Reuse existing build/captions.json.")
    parser.add_argument("--skip-render", action="store_true", help="Reuse existing build/motion_overlay.mp4.")
    parser.add_argument("--sync-only", action="store_true", help="Run TTS, transcription, and HTML sync without rendering/muxing.")
    parser.add_argument("--output", default=str(DEFAULT_FINAL_OUTPUT), help="Output MP4 path (default: output/final_reel.mp4).")
    return parser.parse_args()


def main():
    args = parse_args()
    ensure_dirs()

    script_path = Path(args.script)
    if not script_path.is_absolute():
        script_path = (BASE_DIR / script_path).resolve()

    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = (BASE_DIR / output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Step A: Edge TTS voiceover
    if args.skip_tts:
        print(f"Step A: Reusing existing voiceover at {DEFAULT_VOICE_FILE}")
        if not DEFAULT_VOICE_FILE.exists():
            raise FileNotFoundError(f"--skip-tts set, but missing {DEFAULT_VOICE_FILE}")
    else:
        print(f"Step A: Generating voiceover ({args.voice}) from {script_path.name}...")
        synthesize_voiceover(
            script_path,
            DEFAULT_VOICE_FILE,
            voice=args.voice,
            rate=args.rate,
            pitch=args.pitch,
        )

    # Step B: Whisper word-level transcription
    if args.skip_transcribe and DEFAULT_CAPTIONS_JSON.exists():
        print(f"Step B: Reusing existing captions from {DEFAULT_CAPTIONS_JSON}")
        caption_data = json.loads(DEFAULT_CAPTIONS_JSON.read_text(encoding="utf-8"))
        write_srt(caption_data, DEFAULT_CAPTIONS_SRT)
        write_ass(caption_data, DEFAULT_CAPTIONS_ASS, highlight_color=args.highlight_color)
    else:
        print(f"Step B: Transcribing word-level timestamps with faster-whisper ({args.model})...")
        caption_data = transcribe_voiceover(
            DEFAULT_VOICE_FILE,
            DEFAULT_CAPTIONS_JSON,
            DEFAULT_CAPTIONS_SRT,
            DEFAULT_CAPTIONS_ASS,
            model_name=args.model,
            chunk_size=args.words_per_chunk,
            uppercase=(args.case == "upper"),
            voice=args.voice,
            highlight_color=args.highlight_color,
        )
    print(f"  Audio duration: {caption_data['duration']:.2f}s ({len(caption_data['words'])} words)")

    # Step C: Sync motion/index.html + render with HyperFrames
    title = args.title or derive_hook_title(script_path)
    show_html_captions = args.caption_mode == "hyperframes"
    print(f"Step C: Syncing {DEFAULT_MOTION_HTML.name} (caption mode: {args.caption_mode})...")
    sync_motion_html(
        DEFAULT_MOTION_HTML,
        caption_data,
        show_captions=show_html_captions,
        title=title,
        badge=args.badge,
        kicker=args.kicker,
    )

    if args.sync_only:
        print("Done (--sync-only). Preview motion/index.html or run without --sync-only to render.")
        return

    if args.skip_render:
        print(f"Step C: Reusing existing motion overlay at {DEFAULT_MOTION_OVERLAY}")
        if not DEFAULT_MOTION_OVERLAY.exists():
            raise FileNotFoundError(f"--skip-render set, but missing {DEFAULT_MOTION_OVERLAY}")
    else:
        print("Step C: Rendering HyperFrames composition...")
        render_hyperframes(
            DEFAULT_MOTION_HTML,
            DEFAULT_MOTION_OVERLAY,
            fps=DEFAULT_FPS,
            quality=args.hf_quality,
            run_lint=args.lint,
        )

    # Step D: FFmpeg mux + loudness normalization + optional music ducking + captions
    music_track = None if args.no_music else find_background_music(args.music)
    if music_track:
        print(f"Step D: Muxing with ducked background music ({music_track.name})...")
    else:
        print("Step D: Muxing final 9:16 Reel with FFmpeg...")

    mux_final_reel(
        DEFAULT_MOTION_OVERLAY,
        DEFAULT_VOICE_FILE,
        output_path,
        caption_mode=args.caption_mode,
        srt_path=DEFAULT_CAPTIONS_SRT,
        ass_path=DEFAULT_CAPTIONS_ASS,
        normalize_audio=not args.no_normalize,
        music_track=music_track,
        music_volume=args.music_volume,
    )
    print(f"Saved: {output_path}")


if __name__ == "__main__":
    main()
