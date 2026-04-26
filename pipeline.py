"""Manhwa render pipeline — Phase 1, single file.

Speed-first: FFmpeg subprocess + chunked rendering with concat filter +
parallel chunks via multiprocessing. Resume at chunk granularity.

Usage:
    python pipeline.py ./project_folder
    python pipeline.py ./project_folder --clean
    python pipeline.py --detect-encoder
    python pipeline.py ./project_folder --probe-only
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

import settings as cfg

try:
    from tqdm import tqdm
except ImportError:  # graceful fallback
    def tqdm(iterable=None, total=None, desc=None, **_):
        if iterable is not None:
            return iterable

        class _Dummy:
            def __init__(self, total):
                self.total = total
                self.n = 0
                self.desc = desc

            def update(self, n=1):
                self.n += n
                logging.info("%s: %d/%s", self.desc or "progress", self.n, self.total)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Dummy(total)


log = logging.getLogger("pipeline")

ENCODER_ARGS: dict[str, list[str]] = {
    "h264_nvenc": ["-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "23",
                   "-b:v", cfg.VIDEO_BITRATE],
    "h264_qsv":   ["-preset", "medium", "-global_quality", "23",
                   "-b:v", cfg.VIDEO_BITRATE],
    "h264_amf":   ["-quality", "balanced", "-rc", "vbr_peak",
                   "-b:v", cfg.VIDEO_BITRATE],
    "h264_vaapi": ["-qp", "23", "-b:v", cfg.VIDEO_BITRATE],
    "libx264":    ["-preset", "veryfast", "-crf", "23",
                   "-b:v", cfg.VIDEO_BITRATE],
}

PARALLEL_FOR_ENCODER: dict[str, int] = {
    "h264_nvenc": cfg.PARALLEL_CHUNKS_NVENC,
    "h264_qsv":   cfg.PARALLEL_CHUNKS_QSV,
    "h264_amf":   cfg.PARALLEL_CHUNKS_QSV,
    "h264_vaapi": cfg.PARALLEL_CHUNKS_QSV,
    "libx264":    cfg.PARALLEL_CHUNKS_CPU,
}

CACHE_FILE = Path.home() / ".manhwa_pipeline_cache.json"
ID_RE = re.compile(r"^(\d+)")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
VOICE_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class Segment:
    id: int
    image: Path
    voice: Path
    duration: float


@dataclasses.dataclass
class Chunk:
    id: str
    index: int
    segments: list[Segment]
    output: Path

    @property
    def total_duration(self) -> float:
        return sum(_frame_aligned_duration(s.duration) for s in self.segments)

    def is_done(self, manifest: dict) -> bool:
        info = manifest.get("chunks", {}).get(self.id, {})
        if info.get("status") != "done":
            return False
        if not self.output.exists():
            return False
        if self.output.stat().st_size == 0:
            return False
        return True


@dataclasses.dataclass
class EncoderInfo:
    name: str
    args: list[str]
    parallel: int


# --------------------------------------------------------------------------- #
# Subprocess helper
# --------------------------------------------------------------------------- #
def _run(cmd: list[str], *, timeout: int | None = None,
         capture: bool = True) -> subprocess.CompletedProcess:
    """Run command with list args; never shell=True."""
    log.debug("RUN %s", " ".join(map(str, cmd)))
    try:
        return subprocess.run(
            cmd,
            timeout=timeout,
            check=False,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
        )
    except FileNotFoundError as e:
        raise RuntimeError(
            f"Required binary not found: {cmd[0]!r}. Install ffmpeg/ffprobe and retry."
        ) from e


# --------------------------------------------------------------------------- #
# Step 1: detect encoder
# --------------------------------------------------------------------------- #
def _settings_hash() -> str:
    src = Path(__file__).with_name("settings.py").read_bytes()
    return hashlib.sha1(src).hexdigest()


def _test_encoder(name: str) -> bool:
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i",
           "color=black:s=320x240:d=0.1:r=30",
           "-c:v", name, "-t", "0.1", "-f", "null", "-"]
    try:
        proc = _run(cmd, timeout=15)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


def detect_encoder(force: bool = False) -> EncoderInfo:
    if not force and CACHE_FILE.exists():
        try:
            data = json.loads(CACHE_FILE.read_text())
            return EncoderInfo(data["name"], data["args"], data["parallel"])
        except (json.JSONDecodeError, KeyError):
            log.warning("Encoder cache corrupted, re-detecting")

    log.info("Detecting fastest available encoder...")
    for name in cfg.ENCODER_PRIORITY:
        log.info("  trying %s", name)
        if _test_encoder(name):
            info = EncoderInfo(
                name=name,
                args=ENCODER_ARGS[name],
                parallel=PARALLEL_FOR_ENCODER.get(name, cfg.PARALLEL_CHUNKS_CPU),
            )
            CACHE_FILE.write_text(json.dumps({
                "name": info.name, "args": info.args, "parallel": info.parallel,
            }))
            log.info("Selected encoder: %s (parallel=%d)", info.name, info.parallel)
            return info
    raise RuntimeError("No working encoder found from " + ", ".join(cfg.ENCODER_PRIORITY))


# --------------------------------------------------------------------------- #
# Step 2: probe durations
# --------------------------------------------------------------------------- #
def _extract_id(path: Path) -> int:
    m = ID_RE.match(path.stem)
    if not m:
        raise ValueError(f"File name not zero-padded numeric: {path.name}")
    return int(m.group(1))


def probe_one(path: Path) -> float:
    """Sample-accurate duration via duration_ts × time_base."""
    cmd = ["ffprobe", "-v", "error",
           "-select_streams", "a:0",
           "-show_entries", "stream=duration_ts,time_base:format=duration",
           "-of", "json", str(path)]
    proc = _run(cmd, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.decode(errors='replace')}")
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    if streams:
        s = streams[0]
        dts = s.get("duration_ts")
        tb = s.get("time_base")
        if dts and tb:
            num, den = (int(x) for x in tb.split("/"))
            return int(dts) * num / den
    fmt_dur = data.get("format", {}).get("duration")
    if fmt_dur:
        return float(fmt_dur)
    raise RuntimeError(f"Cannot determine duration for {path}")


def probe_all_durations(voice_files: list[Path]) -> dict[int, float]:
    log.info("Probing %d voice files...", len(voice_files))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=16) as ex:
        durations = list(ex.map(probe_one, voice_files))
    out = {_extract_id(f): d for f, d in zip(voice_files, durations)}
    log.info("Probed %d files in %.2fs", len(out), time.time() - t0)
    return out


# --------------------------------------------------------------------------- #
# Step 2b: validate & build segments
# --------------------------------------------------------------------------- #
def _list_sorted(folder: Path, exts: tuple[str, ...]) -> list[Path]:
    return sorted([p for p in folder.iterdir() if p.suffix.lower() in exts])


def validate_inputs(project: Path) -> tuple[list[Path], list[Path]]:
    img_dir = project / "images"
    voice_dir = project / "voices"
    if not img_dir.is_dir() or not voice_dir.is_dir():
        raise FileNotFoundError(f"Expected {img_dir} and {voice_dir} to exist")

    images = _list_sorted(img_dir, IMAGE_EXTS)
    voices = _list_sorted(voice_dir, VOICE_EXTS)

    if not images or not voices:
        raise RuntimeError("No images or voices found")

    img_ids = {_extract_id(p): p for p in images}
    voice_ids = {_extract_id(p): p for p in voices}

    only_img = sorted(set(img_ids) - set(voice_ids))
    only_voice = sorted(set(voice_ids) - set(img_ids))
    if only_img or only_voice:
        msg = []
        if only_img:
            msg.append(f"images without voice: {only_img[:5]}{'...' if len(only_img) > 5 else ''}")
        if only_voice:
            msg.append(f"voices without image: {only_voice[:5]}{'...' if len(only_voice) > 5 else ''}")
        raise RuntimeError("Mismatched pairs: " + "; ".join(msg))

    paired_ids = sorted(img_ids)
    return ([img_ids[i] for i in paired_ids], [voice_ids[i] for i in paired_ids])


def build_segments(images: list[Path], voices: list[Path],
                   durations: dict[int, float]) -> list[Segment]:
    return [Segment(_extract_id(img), img, vc, durations[_extract_id(vc)])
            for img, vc in zip(images, voices)]


# --------------------------------------------------------------------------- #
# Step 3: chunking + render
# --------------------------------------------------------------------------- #
def make_chunks(segments: list[Segment], chunk_size: int, cache_dir: Path) -> list[Chunk]:
    n_chunks = math.ceil(len(segments) / chunk_size)
    return [
        Chunk(
            id=f"chunk_{i:03d}",
            index=i,
            segments=segments[i * chunk_size:(i + 1) * chunk_size],
            output=cache_dir / f"chunk_{i:03d}.mp4",
        )
        for i in range(n_chunks)
    ]


def build_kenburns_expr(segment_index: int, frames: int) -> str:
    """Linear zoom across segment. Alternate in/out by segment index."""
    zf, zt = cfg.KENBURNS_ZOOM_FROM, cfg.KENBURNS_ZOOM_TO
    direction = cfg.KENBURNS_DIRECTION
    if direction == "in":
        zoom_in = True
    elif direction == "out":
        zoom_in = False
    else:  # alternate
        zoom_in = (segment_index % 2 == 0)
    span = round(zt - zf, 6)
    denom = max(frames - 1, 1)
    if zoom_in:
        return f"{zf:.6f}+{span:.6f}*on/{denom}"
    return f"{zt:.6f}-{span:.6f}*on/{denom}"


def _frame_aligned_duration(audio_dur: float) -> float:
    """Snap to nearest video frame so v/a stay in lockstep per-segment."""
    frames = max(1, round(audio_dur * cfg.FPS))
    return frames / cfg.FPS


def build_chunk_command(chunk: Chunk, encoder: EncoderInfo) -> list[str]:
    n = len(chunk.segments)
    width, height = cfg.RESOLUTION
    # 1.5x output is plenty for an 8% Ken Burns zoom and ~50% fewer pixels
    # than full 4K upscale.
    big_w = (int(width * 1.5) + 1) & ~1   # force even
    big_h = (int(height * 1.5) + 1) & ~1
    inputs: list[str] = []

    # Image inputs: image2 demuxer reads exactly 1 frame per input.
    # zoompan then expands that single frame to `d` output frames at `fps`,
    # giving exactly duration*fps frames per segment.
    for seg in chunk.segments:
        inputs += ["-i", str(seg.image)]

    # Audio inputs
    for seg in chunk.segments:
        inputs += ["-i", str(seg.voice)]

    # Filter graph
    video_parts: list[str] = []
    audio_parts: list[str] = []
    for i, seg in enumerate(chunk.segments):
        v_dur = _frame_aligned_duration(seg.duration)
        frames = round(v_dur * cfg.FPS)
        zoom_expr = build_kenburns_expr(i, frames)
        video_parts.append(
            f"[{i}:v]"
            f"scale={big_w}:{big_h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={big_w}:{big_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,"
            f"zoompan=z='{zoom_expr}':d={frames}:s={width}x{height}:fps={cfg.FPS},"
            f"format=yuv420p,setpts=PTS-STARTPTS"
            f"[v{i}]"
        )
        # Pad with silence to v_dur and trim to v_dur so audio length is
        # exactly the frame-aligned video duration. This is what kills drift.
        audio_parts.append(
            f"[{n + i}:a]"
            f"aresample={cfg.AUDIO_SAMPLE_RATE}:resampler=soxr,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad=whole_dur={v_dur:.6f},"
            f"atrim=end={v_dur:.6f},"
            f"asetpts=PTS-STARTPTS"
            f"[a{i}]"
        )

    concat_pairs = "".join(f"[v{i}][a{i}]" for i in range(n))
    final_part = (
        f"{concat_pairs}concat=n={n}:v=1:a=1[vcat][acat];"
        f"[vcat]eq=saturation={cfg.SATURATION}:contrast={cfg.CONTRAST}:gamma={cfg.GAMMA}[final]"
    )
    filter_complex = ";".join(video_parts + audio_parts + [final_part])

    return ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stats"] + inputs + [
        "-filter_complex", filter_complex,
        "-map", "[final]", "-map", "[acat]",
        "-c:v", encoder.name, *encoder.args,
        "-c:a", "aac", "-b:a", cfg.AUDIO_BITRATE,
        "-ar", str(cfg.AUDIO_SAMPLE_RATE),
        "-ac", "2",
        "-r", str(cfg.FPS),
        "-fps_mode", "cfr",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(chunk.output),
    ]


def render_one_chunk(args: tuple[Chunk, EncoderInfo, int]) -> tuple[str, str, str]:
    """Worker entrypoint for ProcessPoolExecutor.

    Returns (chunk_id, status, error_or_empty).
    """
    chunk, encoder, retries = args
    last_err = ""
    for attempt in range(retries + 1):
        try:
            cmd = build_chunk_command(chunk, encoder)
            chunk.output.parent.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                cmd, timeout=cfg.FFMPEG_TIMEOUT_PER_CHUNK,
                check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            if proc.returncode == 0 and chunk.output.exists() and chunk.output.stat().st_size > 0:
                return chunk.id, "done", ""
            last_err = proc.stderr.decode(errors="replace")[-2000:]
        except subprocess.TimeoutExpired as e:
            last_err = f"timeout after {e.timeout}s"
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
        if chunk.output.exists():
            try:
                chunk.output.unlink()
            except OSError:
                pass
    return chunk.id, "failed", last_err


def render_all_chunks(chunks: list[Chunk], encoder: EncoderInfo, manifest: dict,
                      manifest_path: Path) -> None:
    pending = [c for c in chunks if not c.is_done(manifest)]
    if not pending:
        log.info("All chunks already rendered. Skipping render step.")
        return

    log.info("Rendering %d chunks (parallel=%d, encoder=%s)",
             len(pending), encoder.parallel, encoder.name)
    parallel = max(1, min(encoder.parallel, len(pending)))

    with ProcessPoolExecutor(max_workers=parallel) as ex:
        futures = {
            ex.submit(render_one_chunk, (c, encoder, cfg.MAX_RETRIES)): c
            for c in pending
        }
        with tqdm(total=len(pending), desc="render") as pbar:
            for fut in as_completed(futures):
                chunk = futures[fut]
                chunk_id, status, err = fut.result()
                manifest.setdefault("chunks", {})[chunk_id] = {
                    "status": status,
                    "duration": chunk.total_duration if status == "done" else None,
                    "segments": len(chunk.segments),
                    "error": err or None,
                }
                save_manifest(manifest_path, manifest)
                pbar.update(1)
                if status != "done":
                    raise RuntimeError(f"{chunk_id} failed: {err}")


# --------------------------------------------------------------------------- #
# Step 4: concat
# --------------------------------------------------------------------------- #
def concat_chunks(chunks: list[Chunk], output: Path, cache_dir: Path) -> None:
    list_file = cache_dir / "concat.txt"
    lines = [f"file '{c.output.resolve().as_posix()}'" for c in chunks]
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0",
        "-i", str(list_file),
        "-c", "copy",
        "-movflags", "+faststart",
        str(output),
    ]
    log.info("Concatenating %d chunks -> %s", len(chunks), output)
    proc = _run(cmd, timeout=cfg.FFMPEG_TIMEOUT_PER_CHUNK)
    if proc.returncode != 0:
        raise RuntimeError("Concat failed: " + proc.stderr.decode(errors="replace"))


# --------------------------------------------------------------------------- #
# Sync validation
# --------------------------------------------------------------------------- #
def probe_video_duration(path: Path) -> float:
    cmd = ["ffprobe", "-v", "error",
           "-show_entries", "format=duration",
           "-of", "json", str(path)]
    proc = _run(cmd, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError("ffprobe failed: " + proc.stderr.decode(errors="replace"))
    return float(json.loads(proc.stdout)["format"]["duration"])


def validate_sync(output: Path, expected: float) -> None:
    actual = probe_video_duration(output)
    drift = abs(actual - expected)
    threshold = 1.0 / cfg.FPS + 1e-3  # one frame
    log.info("Output duration: %.4fs (expected %.4fs, drift %.1fms)",
             actual, expected, drift * 1000)
    if drift > threshold:
        raise RuntimeError(
            f"Sync drift {drift * 1000:.1f}ms > {threshold * 1000:.1f}ms threshold"
        )
    log.info("Sync OK: drift %.1fms", drift * 1000)


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #
MANIFEST_VERSION = 2


def load_manifest(path: Path, current_hash: str) -> dict:
    if not path.exists():
        return {"version": MANIFEST_VERSION, "settings_hash": current_hash, "chunks": {}}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        log.warning("Manifest corrupted; starting fresh")
        return {"version": MANIFEST_VERSION, "settings_hash": current_hash, "chunks": {}}
    if data.get("version") != MANIFEST_VERSION or data.get("settings_hash") != current_hash:
        log.warning("Settings changed (hash mismatch); invalidating manifest")
        return {"version": MANIFEST_VERSION, "settings_hash": current_hash, "chunks": {}}
    return data


def save_manifest(path: Path, manifest: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2))
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def run_pipeline(project: Path, *, clean: bool, probe_only: bool) -> None:
    project = project.resolve()
    cache_dir = project / "_cache"
    output = project / "output.mp4"

    if clean:
        if cache_dir.exists():
            log.info("Cleaning cache: %s", cache_dir)
            shutil.rmtree(cache_dir)
        if output.exists():
            output.unlink()

    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = cache_dir / "manifest.json"

    # Validate + probe
    images, voices = validate_inputs(project)
    log.info("Found %d image/voice pairs", len(images))
    durations = probe_all_durations(voices)
    segments = build_segments(images, voices, durations)
    audio_total = sum(s.duration for s in segments)
    total = sum(_frame_aligned_duration(s.duration) for s in segments)
    log.info("Total expected duration: %.3fs frame-aligned (audio sum %.3fs, %.2f min)",
             total, audio_total, total / 60)

    if probe_only:
        log.info("Probe-only mode; exiting after probe")
        for s in segments[:10]:
            log.info("  %04d %s -> %.4fs", s.id, s.image.name, s.duration)
        return

    # Encoder + manifest
    encoder = detect_encoder()
    manifest = load_manifest(manifest_path, _settings_hash())
    save_manifest(manifest_path, manifest)

    # Chunk + render
    chunks = make_chunks(segments, cfg.CHUNK_SIZE, cache_dir)
    log.info("Built %d chunks of up to %d segments", len(chunks), cfg.CHUNK_SIZE)
    render_all_chunks(chunks, encoder, manifest, manifest_path)

    # Concat + validate
    concat_chunks(chunks, output, cache_dir)
    validate_sync(output, total)
    log.info("Done: %s", output)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manhwa render pipeline")
    parser.add_argument("project", nargs="?", type=Path,
                        help="Project folder containing images/ and voices/")
    parser.add_argument("--clean", action="store_true",
                        help="Remove _cache and output before running")
    parser.add_argument("--detect-encoder", action="store_true",
                        help="Force encoder re-detection and exit")
    parser.add_argument("--probe-only", action="store_true",
                        help="Probe inputs and exit (no render)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    try:
        if args.detect_encoder:
            if CACHE_FILE.exists():
                CACHE_FILE.unlink()
            info = detect_encoder(force=True)
            log.info("Encoder: %s args=%s parallel=%d",
                     info.name, info.args, info.parallel)
            return 0

        if args.project is None:
            parser.error("project folder is required (unless --detect-encoder)")
        if not args.project.is_dir():
            parser.error(f"Not a directory: {args.project}")

        run_pipeline(args.project, clean=args.clean, probe_only=args.probe_only)
    except Exception as e:  # noqa: BLE001
        log.error("Pipeline failed: %s", e)
        if args.verbose:
            raise
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
