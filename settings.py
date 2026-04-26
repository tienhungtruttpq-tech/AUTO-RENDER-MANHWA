"""Pipeline settings. Edit constants here; no JSON config."""
from __future__ import annotations

import os

RESOLUTION: tuple[int, int] = (1920, 1080)
FPS: int = 30
AUDIO_SAMPLE_RATE: int = 48000
AUDIO_BITRATE: str = "192k"
VIDEO_BITRATE: str = "8M"

CHUNK_SIZE: int = 100
PARALLEL_CHUNKS_NVENC: int = 3
PARALLEL_CHUNKS_QSV: int = 2
PARALLEL_CHUNKS_CPU: int = max(2, (os.cpu_count() or 4) // 4)

KENBURNS_ZOOM_FROM: float = 1.0
KENBURNS_ZOOM_TO: float = 1.08
KENBURNS_DIRECTION: str = "alternate"

SATURATION: float = 1.20
CONTRAST: float = 1.10
GAMMA: float = 0.97

ENCODER_PRIORITY: list[str] = [
    "h264_nvenc",
    "h264_qsv",
    "h264_amf",
    "h264_vaapi",
    "libx264",
]

FFMPEG_TIMEOUT_PER_CHUNK: int = 600
MAX_RETRIES: int = 2
