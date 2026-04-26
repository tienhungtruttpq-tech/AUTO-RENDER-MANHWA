"""Tkinter GUI wrapper for the manhwa render pipeline.

Spawns `pipeline.py` as a subprocess and streams its output. The GUI
itself owns no rendering logic — pipeline.py remains the single source of
truth for behaviour.

Run from the repo root:
    python gui.py        (or use gui.bat / gui.sh)
"""
from __future__ import annotations

import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

# Reuse the pipeline's lightweight helpers for the preview pane.
import pipeline as P
import settings as cfg

REPO_DIR = Path(__file__).resolve().parent
PIPELINE_PY = REPO_DIR / "pipeline.py"
SETTINGS_PY = REPO_DIR / "settings.py"

# Hide the console window on Windows when spawning subprocesses.
if sys.platform.startswith("win"):
    CREATE_NO_WINDOW = 0x08000000
    SUBPROCESS_FLAGS = {"creationflags": CREATE_NO_WINDOW}
else:
    SUBPROCESS_FLAGS = {}


# --------------------------------------------------------------------------- #
# Settings file editor — preserves comments and layout
# --------------------------------------------------------------------------- #
SETTINGS_KEYS = ["RESOLUTION", "FPS", "SATURATION", "CONTRAST", "GAMMA",
                 "KENBURNS_ZOOM_FROM", "KENBURNS_ZOOM_TO", "CHUNK_SIZE"]


def read_settings_values() -> dict[str, str]:
    """Return a {KEY: literal_value_str} mapping by re-parsing settings.py."""
    src = SETTINGS_PY.read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for key in SETTINGS_KEYS:
        m = re.search(rf"^{key}\s*(?::\s*[^=]+)?=\s*(.+?)$", src, re.MULTILINE)
        if m:
            out[key] = m.group(1).strip()
    return out


def write_settings_value(key: str, new_literal: str) -> None:
    """In-place edit of settings.py preserving everything else."""
    src = SETTINGS_PY.read_text(encoding="utf-8")
    pattern = rf"(^{key}\s*(?::\s*[^=]+)?=\s*).+?$"
    new_src, n = re.subn(pattern, lambda m: m.group(1) + new_literal, src,
                         count=1, flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError(f"Could not locate {key} in settings.py")
    SETTINGS_PY.write_text(new_src, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Background worker that runs pipeline.py and streams output via queue
# --------------------------------------------------------------------------- #
class RenderWorker(threading.Thread):
    """Runs `python pipeline.py ...` and streams stdout lines through a queue."""

    def __init__(self, args: list[str], log_q: "queue.Queue[tuple[str, str]]"):
        super().__init__(daemon=True)
        self.args = args
        self.log_q = log_q
        self.proc: subprocess.Popen | None = None
        self._stop_requested = False

    def run(self) -> None:
        cmd = [sys.executable, "-u", str(PIPELINE_PY)] + self.args
        self.log_q.put(("cmd", " ".join(shlex.quote(c) for c in cmd)))
        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
                text=True,
                encoding="utf-8",
                errors="replace",
                **SUBPROCESS_FLAGS,
            )
        except Exception as e:  # noqa: BLE001
            self.log_q.put(("error", f"failed to launch pipeline.py: {e}"))
            self.log_q.put(("done", "1"))
            return

        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.log_q.put(("log", line.rstrip("\n")))
            if self._stop_requested:
                break
        rc = self.proc.wait()
        self.log_q.put(("done", str(rc)))

    def request_stop(self) -> None:
        self._stop_requested = True
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
PROGRESS_RE = re.compile(r"render:\s*(\d+)/(\d+)")
DRIFT_RE = re.compile(r"Sync OK: drift ([\d.]+)ms")


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Manhwa Render Pipeline")
        self.geometry("960x720")
        self.minsize(800, 600)

        self.project_path = tk.StringVar()
        self.encoder_choice = tk.StringVar(value="auto")
        self.clean_var = tk.BooleanVar(value=False)
        self.probe_only_var = tk.BooleanVar(value=False)
        self.verbose_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Pick a project folder to start.")
        self.progress_var = tk.DoubleVar(value=0.0)

        self.settings_vars: dict[str, tk.StringVar] = {}
        self.worker: RenderWorker | None = None
        self.log_q: "queue.Queue[tuple[str, str]]" = queue.Queue()

        self._build_ui()
        self._refresh_settings_inputs()
        self._reset_buttons(rendering=False)
        self.after(50, self._drain_log_queue)

    # ----- UI construction -----
    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}
        root = ttk.Frame(self)
        root.pack(fill="both", expand=True)

        # Project picker
        proj_frame = ttk.LabelFrame(root, text="Project")
        proj_frame.pack(fill="x", **pad)
        proj_inner = ttk.Frame(proj_frame)
        proj_inner.pack(fill="x", **pad)
        ttk.Entry(proj_inner, textvariable=self.project_path).pack(
            side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(proj_inner, text="Browse…", command=self._on_browse).pack(side="left")
        ttk.Button(proj_inner, text="Open folder",
                   command=self._on_open_project_folder).pack(side="left", padx=(6, 0))

        status_inner = ttk.Frame(proj_frame)
        status_inner.pack(fill="x", **pad)
        ttk.Label(status_inner, textvariable=self.status_var,
                  foreground="#444").pack(side="left")
        ttk.Button(status_inner, text="Refresh / Probe",
                   command=self._on_probe).pack(side="right")
        ttk.Button(status_inner, text="Auto-rename to 0001/0002/…",
                   command=self._on_rename).pack(side="right", padx=(0, 6))

        # Encoder + flags row
        opt_frame = ttk.LabelFrame(root, text="Options")
        opt_frame.pack(fill="x", **pad)
        opt_row = ttk.Frame(opt_frame)
        opt_row.pack(fill="x", **pad)
        ttk.Label(opt_row, text="Encoder:").pack(side="left")
        encoder_box = ttk.Combobox(
            opt_row, textvariable=self.encoder_choice, state="readonly", width=14,
            values=["auto", "h264_nvenc", "h264_qsv", "h264_amf",
                    "h264_vaapi", "libx264"])
        encoder_box.pack(side="left", padx=(4, 16))
        ttk.Button(opt_row, text="Re-detect",
                   command=self._on_redetect_encoder).pack(side="left")
        ttk.Checkbutton(opt_row, text="Force re-render (--clean)",
                        variable=self.clean_var).pack(side="left", padx=(20, 0))
        ttk.Checkbutton(opt_row, text="Probe only (no render)",
                        variable=self.probe_only_var).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(opt_row, text="Verbose", variable=self.verbose_var).pack(
            side="left", padx=(12, 0))

        # Quick settings
        s_frame = ttk.LabelFrame(root, text="Quick settings (writes settings.py)")
        s_frame.pack(fill="x", **pad)
        s_grid = ttk.Frame(s_frame)
        s_grid.pack(fill="x", **pad)
        labels = [
            ("RESOLUTION", "Resolution"),
            ("FPS", "FPS"),
            ("SATURATION", "Saturation"),
            ("CONTRAST", "Contrast"),
            ("GAMMA", "Gamma"),
            ("KENBURNS_ZOOM_FROM", "KB zoom from"),
            ("KENBURNS_ZOOM_TO", "KB zoom to"),
            ("CHUNK_SIZE", "Chunk size"),
        ]
        for i, (key, label) in enumerate(labels):
            r, c = divmod(i, 4)
            cell = ttk.Frame(s_grid)
            cell.grid(row=r, column=c, padx=6, pady=2, sticky="w")
            ttk.Label(cell, text=label + ":").pack(side="left")
            var = tk.StringVar()
            self.settings_vars[key] = var
            ttk.Entry(cell, textvariable=var, width=14).pack(side="left", padx=(4, 0))

        s_btn_row = ttk.Frame(s_frame)
        s_btn_row.pack(fill="x", **pad)
        ttk.Button(s_btn_row, text="Reload from settings.py",
                   command=self._refresh_settings_inputs).pack(side="left")
        ttk.Button(s_btn_row, text="Save to settings.py",
                   command=self._on_save_settings).pack(side="left", padx=(6, 0))

        # Render controls
        ctrl_frame = ttk.Frame(root)
        ctrl_frame.pack(fill="x", **pad)
        self.btn_render = ttk.Button(
            ctrl_frame, text="▶  RENDER", command=self._on_render)
        self.btn_render.pack(side="left", ipadx=10, ipady=4)
        self.btn_stop = ttk.Button(
            ctrl_frame, text="■  Stop", command=self._on_stop)
        self.btn_stop.pack(side="left", padx=(6, 0), ipadx=4, ipady=4)
        self.btn_open = ttk.Button(
            ctrl_frame, text="📂 Open output.mp4", command=self._on_open_output)
        self.btn_open.pack(side="left", padx=(20, 0), ipadx=4, ipady=4)

        prog_frame = ttk.Frame(root)
        prog_frame.pack(fill="x", **pad)
        self.progress_bar = ttk.Progressbar(
            prog_frame, mode="determinate", maximum=100, variable=self.progress_var)
        self.progress_bar.pack(fill="x", side="left", expand=True)
        self.progress_label = ttk.Label(prog_frame, text="idle", width=20, anchor="e")
        self.progress_label.pack(side="left", padx=(6, 0))

        # Log area
        log_frame = ttk.LabelFrame(root, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_frame, height=18, wrap="none",
                                font=("Consolas", 10) if sys.platform.startswith("win")
                                else ("Menlo", 10))
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        log_scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=log_scroll.set, state="disabled")

        self.log_text.tag_configure("err", foreground="#b00")
        self.log_text.tag_configure("warn", foreground="#a60")
        self.log_text.tag_configure("ok", foreground="#0a6")
        self.log_text.tag_configure("cmd", foreground="#06a")

    # ----- Helpers -----
    def _append_log(self, text: str, tag: str | None = None) -> None:
        self.log_text.configure(state="normal")
        if tag:
            self.log_text.insert("end", text + "\n", tag)
        else:
            self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _reset_buttons(self, *, rendering: bool) -> None:
        out = self._project() / "output.mp4" if self.project_path.get() else None
        self.btn_render.configure(state="disabled" if rendering else "normal")
        self.btn_stop.configure(state="normal" if rendering else "disabled")
        self.btn_open.configure(
            state="normal" if (out and out.exists()) else "disabled")

    def _project(self) -> Path:
        return Path(self.project_path.get()).resolve()

    # ----- Event handlers -----
    def _on_browse(self) -> None:
        path = filedialog.askdirectory(title="Pick project folder")
        if path:
            self.project_path.set(path)
            self._on_probe()

    def _on_open_project_folder(self) -> None:
        if not self.project_path.get():
            return
        self._open_path(self._project())

    def _on_open_output(self) -> None:
        out = self._project() / "output.mp4"
        if out.exists():
            self._open_path(out)

    @staticmethod
    def _open_path(path: Path) -> None:
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Open failed", str(e))

    def _on_probe(self) -> None:
        if not self.project_path.get():
            self.status_var.set("Pick a project folder to start.")
            return
        proj = self._project()
        try:
            images, voices = P.validate_inputs(proj)
        except Exception as e:  # noqa: BLE001
            self.status_var.set(f"⚠ {e}")
            self._reset_buttons(rendering=False)
            return
        self.status_var.set(
            f"{len(images)} pairs found • probing durations…")
        self.update_idletasks()
        try:
            durations = P.probe_all_durations(voices)
            total = sum(P._frame_aligned_duration(d) for d in durations.values())
            mins = int(total // 60)
            secs = total - mins * 60
            self.status_var.set(
                f"✓ {len(images)} pairs found • expected output ≈ "
                f"{mins:d}m {secs:0.1f}s ({total:.2f}s)")
        except Exception as e:  # noqa: BLE001
            self.status_var.set(f"⚠ probe failed: {e}")
        self._reset_buttons(rendering=False)

    def _on_rename(self) -> None:
        if not self.project_path.get():
            messagebox.showwarning("No project", "Pick a project folder first.")
            return
        proj = self._project()
        img_dir = proj / "images"
        voice_dir = proj / "voices"
        if not img_dir.is_dir() or not voice_dir.is_dir():
            messagebox.showerror(
                "Bad folder",
                f"Expected both '{img_dir}' and '{voice_dir}' to exist.")
            return
        images = sorted([p for p in img_dir.iterdir()
                         if p.suffix.lower() in P.IMAGE_EXTS])
        voices = sorted([p for p in voice_dir.iterdir()
                         if p.suffix.lower() in P.VOICE_EXTS])
        if len(images) != len(voices):
            messagebox.showerror(
                "Mismatched counts",
                f"Found {len(images)} images and {len(voices)} voices. "
                f"They must match before renaming.")
            return
        if not images:
            messagebox.showinfo("Empty", "No images/voices to rename.")
            return
        if not messagebox.askyesno(
            "Auto-rename",
            f"Rename {len(images)} pairs to 0001 / 0002 / … using the current "
            f"sort order?\n\nThis modifies files on disk and cannot be undone."):
            return
        try:
            self._rename_pairs(images, voices)
            messagebox.showinfo(
                "Renamed", f"Renamed {len(images)} pairs.")
            self._on_probe()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Rename failed", str(e))

    def _rename_pairs(self, images: list[Path], voices: list[Path]) -> None:
        # Two-phase rename via temporary names to avoid collisions.
        tmp_pairs: list[tuple[Path, Path, Path, Path]] = []
        for i, (img, voi) in enumerate(zip(images, voices), start=1):
            new_id = f"{i:04d}"
            tmp_img = img.with_name(f".__tmp_{new_id}{img.suffix.lower()}")
            tmp_voi = voi.with_name(f".__tmp_{new_id}{voi.suffix.lower()}")
            final_img = img.with_name(f"{new_id}{img.suffix.lower()}")
            final_voi = voi.with_name(f"{new_id}{voi.suffix.lower()}")
            img.rename(tmp_img)
            voi.rename(tmp_voi)
            tmp_pairs.append((tmp_img, tmp_voi, final_img, final_voi))
        for tmp_img, tmp_voi, final_img, final_voi in tmp_pairs:
            tmp_img.rename(final_img)
            tmp_voi.rename(final_voi)

    def _refresh_settings_inputs(self) -> None:
        try:
            values = read_settings_values()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("settings.py", f"Could not read: {e}")
            return
        for key, var in self.settings_vars.items():
            var.set(values.get(key, ""))

    def _on_save_settings(self) -> None:
        try:
            for key, var in self.settings_vars.items():
                write_settings_value(key, var.get().strip())
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Save failed", str(e))
            return
        self._append_log("settings.py saved (manifest hash will invalidate).",
                         tag="ok")

    def _on_redetect_encoder(self) -> None:
        # Wipe cache and re-run --detect-encoder asynchronously.
        cache = Path.home() / ".manhwa_pipeline_cache.json"
        if cache.exists():
            cache.unlink()
        self._spawn_pipeline(["--detect-encoder"], detect_only=True)

    def _on_render(self) -> None:
        if not self.project_path.get():
            messagebox.showwarning("No project", "Pick a project folder first.")
            return
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("Busy", "A render is already in progress.")
            return
        # Honour encoder choice by overriding the cache file.
        choice = self.encoder_choice.get()
        cache = Path.home() / ".manhwa_pipeline_cache.json"
        if choice == "auto":
            if cache.exists():
                cache.unlink()  # let pipeline auto-detect
        else:
            import json
            from pipeline import ENCODER_ARGS, PARALLEL_FOR_ENCODER  # local import OK
            cache.write_text(json.dumps({
                "name": choice,
                "args": ENCODER_ARGS[choice],
                "parallel": PARALLEL_FOR_ENCODER.get(choice, 2),
            }))

        args = [str(self._project())]
        if self.clean_var.get():
            args.append("--clean")
        if self.probe_only_var.get():
            args.append("--probe-only")
        if self.verbose_var.get():
            args.append("-v")
        self._spawn_pipeline(args, detect_only=False)

    def _spawn_pipeline(self, args: list[str], *, detect_only: bool) -> None:
        # Clear previous progress
        self.progress_var.set(0.0)
        self.progress_label.configure(text="0 / ?")
        self._reset_buttons(rendering=True)
        self.worker = RenderWorker(args, self.log_q)
        self.worker.start()
        self._render_t0 = time.time()
        self._detect_only = detect_only

    def _on_stop(self) -> None:
        if not self.worker or not self.worker.is_alive():
            return
        if not messagebox.askyesno(
            "Stop render",
            "Stop the running pipeline?\n\nIn-progress chunks will be lost; "
            "already-finished chunks remain in _cache and will be skipped on "
            "the next run."):
            return
        self.worker.request_stop()
        self._append_log("⏹ Stop requested…", tag="warn")

    # ----- log queue drainer -----
    def _drain_log_queue(self) -> None:
        try:
            while True:
                kind, payload = self.log_q.get_nowait()
                self._handle_log_event(kind, payload)
        except queue.Empty:
            pass
        self.after(50, self._drain_log_queue)

    def _handle_log_event(self, kind: str, payload: str) -> None:
        if kind == "cmd":
            self._append_log(f"$ {payload}", tag="cmd")
        elif kind == "log":
            line = payload
            tag = None
            lower = line.lower()
            if "error" in lower or "traceback" in lower or "failed" in lower:
                tag = "err"
            elif "warning" in lower:
                tag = "warn"
            elif "sync ok" in lower or "Done:" in line:
                tag = "ok"
            self._append_log(line, tag=tag)

            m = PROGRESS_RE.search(line)
            if m:
                done, total = int(m.group(1)), int(m.group(2))
                self.progress_var.set(100.0 * done / max(total, 1))
                self.progress_label.configure(text=f"{done} / {total}")
            elif DRIFT_RE.search(line):
                self.progress_var.set(100.0)
                self.progress_label.configure(text="done")
        elif kind == "error":
            self._append_log(payload, tag="err")
        elif kind == "done":
            rc = int(payload)
            elapsed = time.time() - getattr(self, "_render_t0", time.time())
            tag = "ok" if rc == 0 else "err"
            kind_label = "encoder detection" if getattr(self, "_detect_only", False) else "render"
            self._append_log(
                f"— {kind_label} finished (exit {rc}) in {elapsed:.1f}s —",
                tag=tag)
            self.worker = None
            self._reset_buttons(rendering=False)


def main() -> int:
    if not PIPELINE_PY.exists():
        print(f"pipeline.py not found at {PIPELINE_PY}", file=sys.stderr)
        return 1
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
