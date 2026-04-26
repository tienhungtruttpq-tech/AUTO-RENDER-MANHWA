# auto-render-manhwa

Speed-first FFmpeg pipeline that renders manhwa videos from paired
image + voice inputs. One FFmpeg command per chunk of 100 segments,
chunks rendered in parallel, frame-locked audio/video sync.

---

## Cài đặt 1 lệnh

### Linux / macOS

```bash
git clone https://github.com/tienhungtruttpq-tech/auto-render-manhwa.git
cd auto-render-manhwa
git checkout claude/python-video-pipeline-IGLOm
chmod +x install.sh run.sh
./install.sh
```

### Windows (PowerShell)

```powershell
git clone https://github.com/tienhungtruttpq-tech/auto-render-manhwa.git
cd auto-render-manhwa
git checkout claude/python-video-pipeline-IGLOm
.\install.ps1
```

Installer sẽ tự:

1. Cài FFmpeg (apt / brew / dnf / pacman / winget) nếu thiếu.
2. Kiểm tra Python ≥ 3.9, cài nếu thiếu (Windows).
3. Tạo `.venv` và cài dependencies (`tqdm`).
4. Auto-detect GPU encoder nhanh nhất, cache vào `~/.manhwa_pipeline_cache.json`.

Idempotent — chạy lại nhiều lần OK.

---

## Chuẩn bị data

Tạo folder dự án theo cấu trúc cố định, tên file zero-padded 4 chữ số,
ảnh và voice cùng số sẽ được khớp 1-1:

```
my_project/
├── images/
│   ├── 0001.png   # png / jpg / jpeg / webp
│   ├── 0002.jpg
│   └── 0003.png
└── voices/
    ├── 0001.mp3   # mp3 / wav / m4a / aac / flac / ogg
    ├── 0002.mp3
    └── 0003.wav
```

---

## Chạy — GUI (khuyến nghị)

### Windows

Double-click `gui.bat` hoặc trong PowerShell/cmd:

```powershell
.\gui.bat
```

### Linux / macOS

```bash
./gui.sh
```

GUI có:
- Folder picker chọn dự án (native Windows / macOS / Linux dialog).
- Preview số cặp tìm được + tổng thời lượng dự kiến.
- Nút **Auto-rename** đổi tên file thành `0001`/`0002`/… nếu chưa zero-pad.
- Dropdown chọn encoder (auto / nvenc / qsv / amf / vaapi / libx264).
- Editor settings nhanh (saturation / contrast / gamma / Ken Burns / chunk size) — bấm **Save** ghi vào `settings.py`.
- Nút **▶ RENDER** + log realtime + progress bar; **■ Stop** dừng giữa chừng.
- Nút **📂 Open output.mp4** mở video xong ngay trong player mặc định.

## Chạy — CLI

### Linux / macOS

```bash
./run.sh ./my_project              # render bình thường (auto-resume nếu cache còn)
./run.sh ./my_project --clean      # xoá cache + render lại từ đầu
./run.sh ./my_project --probe-only # debug input: chỉ probe duration
./run.sh --detect-encoder          # test lại GPU encoder (sau khi cài driver mới)
./run.sh ./my_project -v           # verbose
```

### Windows

```powershell
.\run.bat .\my_project
.\run.bat .\my_project --clean
.\run.bat --detect-encoder
```

Output: `my_project\output.mp4`. Cache trung gian: `my_project\_cache\`.
Resume mức chunk — kill giữa chừng, chạy lại sẽ skip những chunk đã xong.

---

## Tinh chỉnh

Sửa `settings.py`. Đổi 1 hằng số bất kỳ → SHA1 hash đổi → manifest tự
invalidate → render lại từ đầu lần kế tiếp.

```python
RESOLUTION = (1920, 1080)
FPS = 30
CHUNK_SIZE = 100              # giảm nếu RAM yếu (mỗi chunk ngốn ~1-2GB RAM)
PARALLEL_CHUNKS_NVENC = 3     # consumer GPU NVIDIA giới hạn 3 NVENC sessions
KENBURNS_ZOOM_TO = 1.08       # tăng cho hiệu ứng zoom mạnh hơn
SATURATION = 1.20
CONTRAST = 1.10
GAMMA = 0.97
```

---

## Encoder priority

Pipeline tự thử theo thứ tự và chọn cái nhanh nhất khả dụng:

| Encoder | Hardware | Yêu cầu |
|---|---|---|
| h264_nvenc | NVIDIA GTX 10xx+ / RTX | NVIDIA driver mới |
| h264_qsv   | Intel iGPU / Arc       | Intel media driver |
| h264_amf   | AMD GPU                | AMD driver mới |
| h264_vaapi | Intel/AMD trên Linux   | `intel-media-va-driver` / `mesa-va-drivers` |
| libx264    | CPU (fallback)         | Luôn có sẵn |

---

## Benchmark mong đợi (1500 cặp ≈ 3 giờ video)

| Encoder | Thời gian render |
|---|---|
| h264_nvenc (RTX 3060) | ~12-15 phút |
| h264_qsv (Intel Arc / iGPU) | ~20-30 phút |
| libx264 (CPU 8-core) | ~60-90 phút |

Drift sync luôn ≤ 33 ms (1 frame @ 30fps), không tích luỹ theo số segment
nhờ frame-aligned audio/video lockstep.

---

## Khi gặp lỗi

| Triệu chứng | Cách xử lý |
|---|---|
| `Required binary not found: 'ffmpeg'` | Chạy lại `./install.sh` (Linux/macOS) hoặc `.\install.ps1` (Windows). |
| `Mismatched pairs: images without voice: [...]` | Số ảnh và voice không khớp. Check tên 4-digit zero-padded. |
| `No working encoder found` | FFmpeg build thiếu codec h264. Cài bản FFmpeg mới hơn. |
| Drift > 33ms | Voice file format lạ. Chạy `--probe-only -v` xem duration probe. |
| Render rất chậm | Xoá `~/.manhwa_pipeline_cache.json` rồi `--detect-encoder` lại sau khi cài driver GPU. |
| OOM khi parallel | Giảm `PARALLEL_CHUNKS_*` hoặc `CHUNK_SIZE` trong `settings.py`. |

---

## Phase tiếp theo

- **Phase 2** — Marker-based effects (`0042_shake.png`, `_parallax`, `_static`).
- **Phase 3** — Particle / light leak overlays, SFX layer.
- **Phase 4** — AI auto-detect cảnh cao trào, auto-pick effect.

Phase 1 (`pipeline.py`, single file) hoạt động hoàn chỉnh và đã test với
fixtures 5 / 200 / 300 cặp; xem `pull/1` để biết chi tiết verification.
