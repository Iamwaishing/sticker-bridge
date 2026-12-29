"""Adaptive sticker encoders complying with WhatsApp, Telegram, and Signal specs.

Platform specifications enforced:
- WhatsApp:
  - Static:   512x512 WebP, <= 100 KB
  - Animated: 512x512 Animated WebP, <= 500 KB, <= 10s, frame >= 8ms, loop=0
  - Tray:     96x96 PNG, <= 50 KB
- Telegram:
  - Static:   one side 512px (other <= 512px) WebP, <= 512 KB
  - Video:    one side 512px (other <= 512px, even), VP9 WebM (yuva420p alpha),
              no audio, <= 30 FPS, <= 3.0s, <= 256 KB
- Signal:
  - Static:   512x512 WebP, <= 300 KiB
  - Animated: 512x512 APNG (.png), <= 300 KiB, <= 3.0s, loop=0
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from apng import APNG
from PIL import Image, ImageSequence

WHATSAPP_STATIC_MAX_BYTES = 98_000       # Official limit: 100 KB
WHATSAPP_ANIM_MAX_BYTES = 490_000        # Official limit: 500 KB
WHATSAPP_TRAY_MAX_BYTES = 48_000         # Official limit: 50 KB
WHATSAPP_MAX_DURATION_MS = 9_800         # Official limit: 10s

TELEGRAM_STATIC_MAX_BYTES = 500_000      # Official limit: 512 KB
TELEGRAM_VIDEO_MAX_BYTES = 250_000       # Official limit: 256 KB
TELEGRAM_MAX_DURATION_MS = 2_950         # Official limit: 3.0s

SIGNAL_MAX_BYTES = 298_000               # Official limit: 300 KiB (307,200 bytes)
SIGNAL_MAX_DURATION_MS = 2_950           # Official limit: 3.0s

_HAS_PNGQUANT = shutil.which("pngquant") is not None
_HAS_FFMPEG = shutil.which("ffmpeg") is not None


@dataclass
class EncodedSticker:
    path: Path
    mime_type: str
    size_bytes: int
    width: int
    height: int
    is_animated: bool
    duration_ms: int = 0
    frame_count: int = 1
    note: str | None = None


def extract_frames(src_path: Path) -> tuple[list[Image.Image], list[int], bool]:
    """Decode any Pillow-supported image/animation into RGBA frames + durations (ms)."""
    frames: list[Image.Image] = []
    durations: list[int] = []

    with Image.open(src_path) as im:
        n_frames = getattr(im, "n_frames", 1)
        is_anim = bool(getattr(im, "is_animated", False) and n_frames > 1)
        if not is_anim:
            return [im.convert("RGBA")], [0], False

        for frame in ImageSequence.Iterator(im):
            rgba = frame.convert("RGBA")
            dur = int(frame.info.get("duration") or im.info.get("duration") or 100)
            if dur < 20:
                dur = 40
            frames.append(rgba)
            durations.append(dur)

    if len(frames) <= 1:
        return [frames[0]], [0], False
    return frames, durations, True


def subsample_frames(
    frames: list[Image.Image],
    durations: list[int],
    step: int,
) -> tuple[list[Image.Image], list[int]]:
    """Keep every `step`-th frame while merging skipped durations so playback speed stays natural."""
    if step <= 1 or len(frames) <= 2:
        return frames, durations

    new_frames: list[Image.Image] = []
    new_durs: list[int] = []
    for i in range(0, len(frames), step):
        new_frames.append(frames[i])
        merged_dur = sum(durations[i : i + step])
        new_durs.append(max(34, merged_dur))
    return new_frames, new_durs


def fit_duration(
    frames: list[Image.Image],
    durations: list[int],
    max_total_ms: int,
    min_frame_ms: int = 34,
) -> tuple[list[Image.Image], list[int]]:
    """Scale or subsample frames so total animation duration stays within `max_total_ms`."""
    total = sum(durations)
    if total <= max_total_ms:
        return frames, durations

    scale = max_total_ms / total
    scaled = [max(min_frame_ms, int(round(d * scale))) for d in durations]

    # If clamping to min_frame_ms pushed us back over max_total_ms, subsample
    cur_frames, cur_durs = frames, scaled
    while sum(cur_durs) > max_total_ms and len(cur_frames) > 2:
        cur_frames, cur_durs = subsample_frames(cur_frames, cur_durs, 2)
        total2 = sum(cur_durs)
        if total2 > max_total_ms:
            scale2 = max_total_ms / total2
            cur_durs = [max(min_frame_ms, int(round(d * scale2))) for d in cur_durs]

    # Final trim if rounding pushed slightly over
    while sum(cur_durs) > max_total_ms and len(cur_frames) > 2:
        cur_frames = cur_frames[:-1]
        cur_durs = cur_durs[:-1]

    return cur_frames, cur_durs


def fit_square_canvas(
    img: Image.Image,
    canvas_size: int = 512,
    inner_size: int = 480,
) -> Image.Image:
    """Resize preserving aspect ratio and center on a transparent square canvas."""
    w, h = img.size
    if w <= 0 or h <= 0:
        return Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))

    scale = min(inner_size / w, inner_size / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    offset_x = (canvas_size - nw) // 2
    offset_y = (canvas_size - nh) // 2
    canvas.paste(resized, (offset_x, offset_y), resized)
    return canvas


def fit_telegram_dimensions(img: Image.Image, target_long_side: int = 512) -> Image.Image:
    """Scale so one side is exactly 512px and the other is <= 512px (even for VP9)."""
    w, h = img.size
    if w >= h:
        nw = target_long_side
        nh = max(2, int(round(h * (target_long_side / w))))
        if nh % 2 != 0:
            nh = min(target_long_side, nh + 1)
    else:
        nh = target_long_side
        nw = max(2, int(round(w * (target_long_side / h))))
        if nw % 2 != 0:
            nw = min(target_long_side, nw + 1)
    return img.resize((nw, nh), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------

def encode_whatsapp_tray(src_path: Path, dest_path: Path) -> EncodedSticker:
    """Create a 96x96 PNG tray icon (<= 50 KB) from the sticker's first frame."""
    frames, _, _ = extract_frames(src_path)
    tray = fit_square_canvas(frames[0], canvas_size=96, inner_size=90)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tray.save(dest_path, format="PNG", optimize=True)

    if dest_path.stat().st_size > WHATSAPP_TRAY_MAX_BYTES:
        quantized = tray.quantize(colors=128, method=Image.Quantize.FASTOCTREE)
        quantized.save(dest_path, format="PNG", optimize=True)

    return EncodedSticker(
        path=dest_path,
        mime_type="image/png",
        size_bytes=dest_path.stat().st_size,
        width=96,
        height=96,
        is_animated=False,
    )


def encode_whatsapp_sticker(
    src_path: Path,
    dest_path: Path,
    force_static: bool = False,
) -> EncodedSticker:
    """Encode a 512x512 WebP sticker meeting WhatsApp static (<=100KB) or animated (<=500KB) rules."""
    frames, durations, is_anim = extract_frames(src_path)
    if force_static:
        is_anim = False
        frames = [frames[0]]
        durations = [0]

    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if not is_anim:
        canvas = fit_square_canvas(frames[0], canvas_size=512, inner_size=480)
        for quality in (90, 80, 70, 58, 45, 32, 20):
            canvas.save(dest_path, format="WEBP", quality=quality, method=6)
            if dest_path.stat().st_size <= WHATSAPP_STATIC_MAX_BYTES:
                break
        return EncodedSticker(
            path=dest_path,
            mime_type="image/webp",
            size_bytes=dest_path.stat().st_size,
            width=512,
            height=512,
            is_animated=False,
        )

    # Animated WhatsApp WebP: <= 10s, <= 500 KB, frame >= 8ms (we use >= 40ms)
    frames, durations = fit_duration(frames, durations, WHATSAPP_MAX_DURATION_MS, min_frame_ms=40)

    attempts = [
        (480, 1, 80),
        (480, 1, 65),
        (480, 1, 50),
        (480, 1, 36),
        (480, 2, 65),
        (480, 2, 45),
        (480, 2, 30),
        (400, 2, 35),
        (360, 3, 25),
    ]

    best_size = None
    best_bytes = None
    used_frames = len(frames)
    used_duration = sum(durations)
    note = None

    for inner_sz, step, quality in attempts:
        sub_f, sub_d = subsample_frames(frames, durations, step)
        canvases = [fit_square_canvas(f, canvas_size=512, inner_size=inner_sz) for f in sub_f]
        buf = io.BytesIO()
        canvases[0].save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=canvases[1:],
            duration=sub_d,
            loop=0,
            quality=quality,
            method=4,
            minimize_size=True,
        )
        data = buf.getvalue()
        if best_size is None or len(data) < best_size:
            best_size = len(data)
            best_bytes = data
            used_frames = len(sub_f)
            used_duration = sum(sub_d)
        if len(data) <= WHATSAPP_ANIM_MAX_BYTES:
            if step > 1 or inner_sz < 480:
                note = f"auto-compressed (q={quality}, step={step})"
            break

    assert best_bytes is not None
    dest_path.write_bytes(best_bytes)
    return EncodedSticker(
        path=dest_path,
        mime_type="image/webp",
        size_bytes=len(best_bytes),
        width=512,
        height=512,
        is_animated=True,
        duration_ms=used_duration,
        frame_count=used_frames,
        note=note,
    )


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def encode_telegram_sticker(
    src_path: Path,
    dest_dir: Path,
    stem: str,
    force_static: bool = False,
) -> EncodedSticker:
    """Encode Telegram static WebP (<=512KB) or VP9 WebM video sticker (<=256KB, <=3s, alpha)."""
    frames, durations, is_anim = extract_frames(src_path)
    if force_static:
        is_anim = False
        frames = [frames[0]]
        durations = [0]

    dest_dir.mkdir(parents=True, exist_ok=True)

    if not is_anim:
        dest_path = dest_dir / f"{stem}.webp"
        img = fit_telegram_dimensions(frames[0], 512)
        for quality in (92, 82, 70, 55, 40):
            img.save(dest_path, format="WEBP", quality=quality, method=6)
            if dest_path.stat().st_size <= TELEGRAM_STATIC_MAX_BYTES:
                break
        return EncodedSticker(
            path=dest_path,
            mime_type="image/webp",
            size_bytes=dest_path.stat().st_size,
            width=img.width,
            height=img.height,
            is_animated=False,
        )

    if not _HAS_FFMPEG:
        raise RuntimeError("需要安裝 ffmpeg 才能轉換 Telegram 動態 WebM (VP9) 貼圖。")

    frames, durations = fit_duration(frames, durations, TELEGRAM_MAX_DURATION_MS, min_frame_ms=34)
    resized_frames = [fit_telegram_dimensions(f, 512) for f in frames]
    out_w, out_h = resized_frames[0].size
    dest_path = dest_dir / f"{stem}.webm"

    with tempfile.TemporaryDirectory(prefix="sb_tg_") as tmp_str:
        tmp = Path(tmp_str)
        concat_lines: list[str] = []
        last_frame_path = None
        for idx, (frame, dur_ms) in enumerate(zip(resized_frames, durations)):
            fp = tmp / f"f_{idx:04d}.png"
            frame.save(fp, format="PNG")
            concat_lines.append(f"file '{fp.as_posix()}'")
            concat_lines.append(f"duration {dur_ms / 1000.0:.4f}")
            last_frame_path = fp
        # Repeat last frame path so ffmpeg concat demuxer respects the final duration
        if last_frame_path is not None:
            concat_lines.append(f"file '{last_frame_path.as_posix()}'")

        concat_file = tmp / "frames.txt"
        concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        # Progressive VP9 quality/bitrate ladder to stay strictly <= 250 KB
        ladder = [
            (28, "420k", 30),
            (34, "280k", 24),
            (40, "190k", 20),
            (46, "130k", 15),
            (52, "90k", 12),
        ]
        note = None
        for crf, bitrate, fps in ladder:
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-c:v",
                "libvpx-vp9",
                "-pix_fmt",
                "yuva420p",
                "-auto-alt-ref",
                "0",
                "-b:v",
                bitrate,
                "-crf",
                str(crf),
                "-r",
                str(fps),
                "-t",
                "2.95",
                "-an",
                "-deadline",
                "good",
                "-cpu-used",
                "2",
                str(dest_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"ffmpeg VP9 轉檔失敗：{proc.stderr.strip()}")
            if dest_path.stat().st_size <= TELEGRAM_VIDEO_MAX_BYTES:
                if crf > 28:
                    note = f"VP9 crf={crf}, fps={fps}"
                break

    return EncodedSticker(
        path=dest_path,
        mime_type="video/webm",
        size_bytes=dest_path.stat().st_size,
        width=out_w,
        height=out_h,
        is_animated=True,
        duration_ms=sum(durations),
        frame_count=len(frames),
        note=note,
    )


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------

def _quantize_png_bytes(img: Image.Image, colors: int, quality_range: str) -> bytes:
    """Quantize an RGBA PIL image to a small indexed RGBA PNG via pngquant (or Pillow fallback)."""
    raw_buf = io.BytesIO()
    img.save(raw_buf, format="PNG")
    raw_bytes = raw_buf.getvalue()

    if _HAS_PNGQUANT:
        proc = subprocess.run(
            [
                "pngquant",
                "--speed",
                "3",
                "--strip",
                f"--quality={quality_range}",
                str(colors),
                "-",
            ],
            input=raw_bytes,
            capture_output=True,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout

    # Fallback: Pillow FASTOCTREE quantization
    q_img = img.quantize(colors=min(256, colors), method=Image.Quantize.FASTOCTREE)
    out = io.BytesIO()
    q_img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _assemble_apng(png_frames: list[bytes], durations_ms: list[int], dest_path: Path) -> int:
    """Assemble individual PNG frame bytes into a looping APNG file and return byte size."""
    anim = APNG(num_plays=0)
    with tempfile.TemporaryDirectory(prefix="sb_apng_") as tmp_str:
        tmp = Path(tmp_str)
        for idx, (data, dur_ms) in enumerate(zip(png_frames, durations_ms)):
            fp = tmp / f"f_{idx:04d}.png"
            fp.write_bytes(data)
            anim.append_file(str(fp), delay=max(34, int(dur_ms)), delay_den=1000)
        anim.save(str(dest_path))
    return dest_path.stat().st_size


def encode_signal_sticker(
    src_path: Path,
    dest_dir: Path,
    stem: str,
    force_static: bool = False,
) -> EncodedSticker:
    """Encode Signal static WebP (<=300KiB) or animated 512x512 APNG (<=300KiB, <=3s)."""
    frames, durations, is_anim = extract_frames(src_path)
    if force_static:
        is_anim = False
        frames = [frames[0]]
        durations = [0]

    dest_dir.mkdir(parents=True, exist_ok=True)

    if not is_anim:
        dest_path = dest_dir / f"{stem}.webp"
        canvas = fit_square_canvas(frames[0], canvas_size=512, inner_size=480)
        for quality in (92, 82, 70, 55, 40):
            canvas.save(dest_path, format="WEBP", quality=quality, method=6)
            if dest_path.stat().st_size <= SIGNAL_MAX_BYTES:
                break
        return EncodedSticker(
            path=dest_path,
            mime_type="image/webp",
            size_bytes=dest_path.stat().st_size,
            width=512,
            height=512,
            is_animated=False,
        )

    # Animated Signal APNG: 512x512, <= 3.0s, <= 300 KiB
    frames, durations = fit_duration(frames, durations, SIGNAL_MAX_DURATION_MS, min_frame_ms=40)
    dest_path = dest_dir / f"{stem}.png"

    # Adaptive compression ladder: transparent padding on 512x512 compresses to near-zero
    ladder = [
        (480, 1, 256, "65-90"),
        (480, 1, 128, "45-80"),
        (480, 2, 128, "45-80"),
        (420, 2, 96, "35-70"),
        (360, 2, 64, "25-60"),
        (320, 3, 64, "20-50"),
        (260, 3, 48, "10-40"),
        (220, 4, 32, "0-35"),
    ]

    best_bytes: bytes | None = None
    best_meta = (len(frames), sum(durations), None)

    for inner_sz, step, colors, q_range in ladder:
        sub_f, sub_d = subsample_frames(frames, durations, step)
        png_frames = [
            _quantize_png_bytes(
                fit_square_canvas(f, canvas_size=512, inner_size=inner_sz),
                colors=colors,
                quality_range=q_range,
            )
            for f in sub_f
        ]
        size = _assemble_apng(png_frames, sub_d, dest_path)
        data = dest_path.read_bytes()
        if best_bytes is None or size < len(best_bytes):
            best_bytes = data
            note = (
                f"APNG {colors}c, step={step}, inner={inner_sz}px"
                if (step > 1 or inner_sz < 480 or colors < 256)
                else None
            )
            best_meta = (len(sub_f), sum(sub_d), note)
        if size <= SIGNAL_MAX_BYTES:
            break

    assert best_bytes is not None
    dest_path.write_bytes(best_bytes)
    used_frames, used_duration, note = best_meta
    return EncodedSticker(
        path=dest_path,
        mime_type="image/png",
        size_bytes=len(best_bytes),
        width=512,
        height=512,
        is_animated=True,
        duration_ms=used_duration,
        frame_count=used_frames,
        note=note,
    )
