"""FFmpeg + Pillow video stitching, WebVTT captioning, and annotated MP4 composition."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import textwrap
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .models import PurposeProfile

BOTTOM_BAR_HEIGHT = 148
OVERLAY_HEIGHT = 144

_FONT_REGULAR_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)
_FONT_BOLD_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)


def is_ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def is_ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def ensure_even(value: int, minimum: int = 2) -> int:
    return max(minimum, (int(value) // 2) * 2)


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int] = (16, 185, 129)) -> tuple[int, int, int]:
    cleaned = (hex_color or "").strip().lstrip("#")
    if len(cleaned) != 6:
        return fallback
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return fallback


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REGULAR_CANDIDATES
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def probe_duration_sec(media_path: Path, fallback: float = 0.0) -> float:
    """Return video duration in seconds via ffprobe, or fallback on error."""
    if not media_path.is_file() or not is_ffprobe_available():
        return fallback
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        val = float((proc.stdout or "").strip())
        if val > 0:
            return val
    except Exception:
        pass
    return fallback


def probe_video_dimensions(media_path: Path) -> tuple[int, int] | None:
    """Return (width, height) of the first video stream via ffprobe."""
    if not media_path.is_file() or not is_ffprobe_available():
        return None
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=s=x:p=0",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if "x" in raw:
            w_s, h_s = raw.split("x", 1)
            return int(w_s), int(h_s)
    except Exception:
        pass
    return None


def compute_step_video_timings(
    step_records: list[dict[str, Any]],
    segment_records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float]:
    """Map monotonic step timestamps onto cumulative recorded video timeline seconds."""
    valid_segments: list[dict[str, Any]] = []
    cumulative = 0.0
    for seg in segment_records:
        path = Path(seg["path"]) if seg.get("path") else None
        if path is None or not path.is_file() or path.stat().st_size == 0:
            continue
        opened_at = float(seg.get("opened_at", 0.0))
        closed_at = float(seg.get("closed_at", opened_at))
        wall_dur = max(0.2, closed_at - opened_at)
        dur = float(seg.get("duration_sec") or probe_duration_sec(path, fallback=wall_dur))
        dur = max(0.2, dur)
        valid_segments.append(
            {
                "path": str(path),
                "opened_at": opened_at,
                "closed_at": closed_at,
                "wall_dur": wall_dur,
                "duration_sec": dur,
                "video_offset": cumulative,
            }
        )
        cumulative += dur

    def _map_ts(ts: float) -> float:
        if not valid_segments:
            return 0.0
        for seg in valid_segments:
            if ts < seg["opened_at"]:
                return seg["video_offset"]
            if seg["opened_at"] <= ts <= seg["closed_at"]:
                frac = (ts - seg["opened_at"]) / seg["wall_dur"]
                return seg["video_offset"] + min(1.0, max(0.0, frac)) * seg["duration_sec"]
        return cumulative

    timings: list[dict[str, Any]] = []
    if valid_segments:
        for st in step_records:
            s_t = _map_ts(float(st.get("started_at", 0.0)))
            e_t = _map_ts(float(st.get("ended_at", st.get("started_at", 0.0))))
            if e_t <= s_t:
                e_t = min(cumulative, s_t + 0.5)
            timings.append(
                {
                    **st,
                    "start_sec": round(s_t, 3),
                    "end_sec": round(e_t, 3),
                }
            )
        total_duration = round(cumulative, 3)
    else:
        cursor = 0.0
        for st in step_records:
            wall = max(1.0, float(st.get("ended_at", 0.0)) - float(st.get("started_at", 0.0)))
            dur = round(min(max(wall, 1.8), 3.0), 3)
            timings.append(
                {
                    **st,
                    "start_sec": round(cursor, 3),
                    "end_sec": round(cursor + dur, 3),
                }
            )
            cursor += dur
        total_duration = round(cursor, 3)

    return timings, total_duration


def _synthesize_api_video(
    scenario_dir: Path,
    step_timings: list[dict[str, Any]],
    scenario_title: str,
    width: int,
    height: int,
) -> Path | None:
    """Create a clean dark-mode storyboard video for pure API scenarios without browser pages."""
    if not is_ffmpeg_available() or not step_timings:
        return None
    w, h = ensure_even(width, 640), ensure_even(height, 400)
    frames_dir = scenario_dir / "api_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    concat_lines: list[str] = []

    font_h = _load_font(30, bold=True)
    font_b = _load_font(22, bold=False)
    font_sm = _load_font(18, bold=True)

    for idx, st in enumerate(step_timings):
        img = Image.new("RGB", (w, h), color=(15, 23, 42))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, w, 6], fill=(56, 189, 248))
        draw.text((48, 42), "API / HEADLESS SCENARIO RECORDING", font=font_sm, fill=(148, 163, 184))
        for j, line in enumerate(textwrap.wrap(scenario_title, width=48)[:2]):
            draw.text((48, 76 + j * 40), line, font=font_h, fill=(241, 245, 249))

        status = str(st.get("status", "passed")).upper()
        badge_rgb = (16, 185, 129) if status == "PASSED" else (239, 68, 68)
        draw.rounded_rectangle([48, 196, w - 48, h - 80], radius=16, fill=(30, 41, 59), outline=badge_rgb, width=2)
        draw.text((76, 224), f"Paso {idx + 1} de {len(step_timings)}  •  {status}", font=font_sm, fill=badge_rgb)
        kw = str(st.get("keyword", ""))
        name = str(st.get("name", ""))
        for j, line in enumerate(textwrap.wrap(f"{kw} {name}", width=58)[:5]):
            draw.text((76, 272 + j * 34), line, font=font_b, fill=(226, 232, 240))
        if st.get("error"):
            err_txt = str(st["error"]).splitlines()[0]
            draw.text((76, h - 135), err_txt[:80], font=font_sm, fill=(248, 113, 113))

        frame_path = frames_dir / f"frame_{idx:03d}.png"
        img.save(frame_path, format="PNG")
        dur = max(0.8, float(st.get("end_sec", 0.0)) - float(st.get("start_sec", 0.0)))
        escaped = str(frame_path).replace("'", "'\\''")
        concat_lines.append(f"file '{escaped}'")
        concat_lines.append(f"duration {dur:.3f}")

    # Repeat last frame per ffmpeg concat demuxer rule
    last_frame = str(frames_dir / f"frame_{len(step_timings) - 1:03d}.png").replace("'", "'\\''")
    concat_lines.append(f"file '{last_frame}'")
    list_file = frames_dir / "concat.txt"
    list_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

    out_path = scenario_dir / "raw_recording.mp4"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-vsync",
            "vfr",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-movflags",
            "+faststart",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode == 0 and out_path.is_file():
        return out_path
    return None


def assemble_screencast_mp4(
    scenario_dir: Path,
    frame_records: list[dict[str, Any]],
    *,
    scenario_started_at: float,
    scenario_ended_at: float,
    width: int,
    height: int,
) -> Path | None:
    """Assemble timestamped CDP screencast JPEG frames into a smooth H.264 raw_recording.mp4."""
    if not is_ffmpeg_available():
        return None
    valid = [
        f
        for f in frame_records
        if f.get("path") and Path(f["path"]).is_file() and Path(f["path"]).stat().st_size > 0
    ]
    if not valid:
        return None
    valid.sort(key=lambda f: float(f.get("ts", 0.0)))
    w, h = ensure_even(width), ensure_even(height)
    concat_lines: list[str] = []

    for i, item in enumerate(valid):
        t_cur = float(item["ts"])
        t_next = float(valid[i + 1]["ts"]) if i + 1 < len(valid) else max(scenario_ended_at, t_cur + 0.5)
        dur = max(0.04, min(t_next - t_cur, 15.0))
        escaped = str(item["path"]).replace("'", "'\\''")
        concat_lines.append(f"file '{escaped}'")
        concat_lines.append(f"duration {dur:.3f}")

    # Repeat final frame per ffmpeg concat demuxer specification
    last_escaped = str(valid[-1]["path"]).replace("'", "'\\''")
    concat_lines.append(f"file '{last_escaped}'")

    list_file = scenario_dir / "screencast_concat.txt"
    list_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
    out_mp4 = scenario_dir / "raw_recording.mp4"

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-vf",
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,setsar=1,fps=24",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode == 0 and out_mp4.is_file():
        return out_mp4
    return None


def stitch_or_prepare_raw_video(
    scenario_dir: Path,
    segment_records: list[dict[str, Any]],
    step_timings: list[dict[str, Any]],
    *,
    scenario_title: str,
    width: int,
    height: int,
) -> Path | None:
    """Produce a single normalized raw recording from 1+ Playwright segments (or API storyboard)."""
    w, h = ensure_even(width), ensure_even(height)
    valid_paths = [
        Path(seg["path"])
        for seg in segment_records
        if seg.get("path") and Path(seg["path"]).is_file() and Path(seg["path"]).stat().st_size > 0
    ]

    if not valid_paths:
        return _synthesize_api_video(scenario_dir, step_timings, scenario_title, w, h)

    if len(valid_paths) == 1:
        out_webm = scenario_dir / "raw_recording.webm"
        shutil.copy2(valid_paths[0], out_webm)
        return out_webm

    if not is_ffmpeg_available():
        out_webm = scenario_dir / "raw_recording.webm"
        shutil.copy2(valid_paths[0], out_webm)
        return out_webm

    out_mp4 = scenario_dir / "raw_recording.mp4"
    inputs: list[str] = []
    filters: list[str] = []
    concat_refs: list[str] = []
    for idx, p in enumerate(valid_paths):
        inputs.extend(["-i", str(p)])
        filters.append(
            f"[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,setsar=1,fps=25[v{idx}]"
        )
        concat_refs.append(f"[v{idx}]")
    filters.append(f"{''.join(concat_refs)}concat=n={len(valid_paths)}:v=1:a=0[vout]")

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode == 0 and out_mp4.is_file():
        return out_mp4
    # Fallback to first segment if stitching unexpectedly fails
    out_webm = scenario_dir / "raw_recording.webm"
    shutil.copy2(valid_paths[0], out_webm)
    return out_webm


def _format_vtt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.{ms:03d}"


def write_webvtt(
    vtt_path: Path,
    timed_steps: list[dict[str, Any]],
    *,
    speed_factor: float = 1.0,
) -> Path:
    """Write WebVTT caption cues aligned to step timestamps (scaled by speed_factor)."""
    scale = 1.0 / max(0.25, speed_factor)
    lines = ["WEBVTT", ""]
    cue_num = 1
    for st in timed_steps:
        if not st.get("enabled", True):
            continue
        title = str(st.get("title") or "").strip()
        body = str(st.get("body") or "").strip()
        note = str(st.get("highlight_note") or "").strip()
        if not title and not body:
            continue
        start = float(st.get("start_sec", 0.0)) * scale
        end = float(st.get("end_sec", start + 0.5)) * scale
        if end <= start:
            end = start + 0.4
        lines.append(str(cue_num))
        lines.append(f"{_format_vtt_ts(start)} --> {_format_vtt_ts(end)}")
        cue_text = title
        if body:
            cue_text += f"\n{body}"
        if note:
            cue_text += f"\n[{note}]"
        lines.append(cue_text)
        lines.append("")
        cue_num += 1
    vtt_path.parent.mkdir(parents=True, exist_ok=True)
    vtt_path.write_text("\n".join(lines), encoding="utf-8")
    return vtt_path


def _wrap_px(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int, max_lines: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = len(" ".join(lines).split()) + len(current.split())
    if remaining_idx < len(words):
        tail = " ".join(words[remaining_idx - len(current.split()):])
        while tail and draw.textbbox((0, 0), tail + "…", font=font)[2] > max_width:
            tail = tail[:-1].rstrip()
        current = f"{tail}…" if tail else current
    lines.append(current)
    return lines[:max_lines]


def render_caption_card_png(
    out_png: Path,
    *,
    width: int,
    bar_height: int,
    purpose: PurposeProfile,
    scenario_title: str,
    tc_id: str,
    step_num: int,
    total_steps: int,
    title: str,
    body: str,
    highlight_note: str = "",
    overlay_mode: bool = False,
) -> Path:
    """Render an anti-aliased RGBA PNG caption card for ffmpeg overlay composition."""
    w = ensure_even(width, 320)
    h = ensure_even(bar_height, 80)
    accent = _hex_to_rgb(purpose.accent_color)

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if overlay_mode:
        pad_x = 22
        draw.rounded_rectangle(
            [pad_x, 8, w - pad_x, h - 10],
            radius=14,
            fill=(15, 23, 42, 228),
            outline=(*accent, 220),
            width=2,
        )
        left_x = pad_x + 22
        right_limit = w - pad_x - 22
        top_y = 20
    else:
        draw.rectangle([0, 0, w, h], fill=(15, 23, 42, 255))
        draw.rectangle([0, 0, w, 4], fill=(*accent, 255))
        left_x = 28
        right_limit = w - 28
        top_y = 14

    font_badge = _load_font(12, bold=True)
    font_meta = _load_font(13, bold=False)
    font_title = _load_font(19, bold=True)
    font_body = _load_font(15, bold=False)
    font_note = _load_font(13, bold=True)

    # Top row: purpose pill + step counter + optional TC ID + note
    badge_text = (purpose.badge_text or purpose.label).upper()
    b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
    b_w = b_box[2] - b_box[0] + 20
    draw.rounded_rectangle([left_x, top_y, left_x + b_w, top_y + 24], radius=12, fill=(*accent, 255))
    draw.text((left_x + 10, top_y + 4), badge_text, font=font_badge, fill=(15, 23, 42, 255))

    meta_x = left_x + b_w + 14
    meta_parts = [f"Paso {step_num} de {total_steps}"]
    if tc_id:
        meta_parts.append(tc_id)
    meta_text = "  •  ".join(meta_parts)
    draw.text((meta_x, top_y + 3), meta_text, font=font_meta, fill=(203, 213, 225, 255))

    if highlight_note:
        n_box = draw.textbbox((0, 0), highlight_note, font=font_note)
        n_w = min(380, n_box[2] - n_box[0] + 18)
        n_left = right_limit - n_w
        if n_left > meta_x + 180:
            draw.rounded_rectangle(
                [n_left, top_y, right_limit, top_y + 24],
                radius=6,
                fill=(30, 41, 59, 255),
                outline=(*accent, 180),
                width=1,
            )
            clipped = _wrap_px(draw, highlight_note, font_note, n_w - 14, 1)
            if clipped:
                draw.text((n_left + 8, top_y + 4), clipped[0], font=font_note, fill=(*accent, 255))

    # Title line
    max_text_w = right_limit - left_x
    title_lines = _wrap_px(draw, title or scenario_title, font_title, max_text_w, 1)
    y = top_y + 32
    if title_lines:
        draw.text((left_x, y), title_lines[0], font=font_title, fill=(248, 250, 252, 255))
        y += 28

    # Body (up to 2 lines)
    if body:
        body_lines = _wrap_px(draw, body, font_body, max_text_w, 2)
        for line in body_lines:
            draw.text((left_x, y), line, font=font_body, fill=(203, 213, 225, 255))
            y += 22

    # Subtle bottom-right progress bar
    if total_steps > 0:
        bar_y = h - 8 if not overlay_mode else h - 16
        bar_left = left_x
        bar_width = max_text_w
        fill_w = max(8, int(bar_width * (step_num / total_steps)))
        draw.rectangle([bar_left, bar_y, bar_left + bar_width, bar_y + 3], fill=(51, 65, 85, 200))
        draw.rectangle([bar_left, bar_y, bar_left + fill_w, bar_y + 3], fill=(*accent, 255))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    return out_png


def export_annotated_mp4(
    scenario_dir: Path,
    *,
    raw_video_path: Path,
    timed_steps: list[dict[str, Any]],
    purpose: PurposeProfile,
    scenario_title: str,
    tc_id: str,
    width: int,
    height: int,
    caption_layout: str = "bottom_bar",
    video_speed_factor: float = 1.0,
) -> Path | None:
    """Composite Pillow step caption cards into an H.264 MP4 video using ffmpeg."""
    if not is_ffmpeg_available() or not raw_video_path.is_file():
        return None

    w = ensure_even(width, 320)
    h = ensure_even(height, 240)
    overlay_mode = caption_layout == "overlay"
    bar_h = OVERLAY_HEIGHT if overlay_mode else BOTTOM_BAR_HEIGHT
    speed = max(0.5, min(2.0, float(video_speed_factor or 1.0)))

    enabled_steps = [st for st in timed_steps if st.get("enabled", True)]
    cards_dir = scenario_dir / f"cards_{purpose.id}"
    if cards_dir.exists():
        shutil.rmtree(cards_dir, ignore_errors=True)
    cards_dir.mkdir(parents=True, exist_ok=True)

    exports_dir = scenario_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = exports_dir / f"video_{purpose.id}.mp4"

    card_specs: list[tuple[Path, float, float]] = []
    total_cards = len(enabled_steps)
    for i, st in enumerate(enabled_steps, start=1):
        card_png = cards_dir / f"card_{i:03d}.png"
        render_caption_card_png(
            card_png,
            width=w,
            bar_height=bar_h,
            purpose=purpose,
            scenario_title=scenario_title,
            tc_id=tc_id,
            step_num=i,
            total_steps=total_cards,
            title=str(st.get("title") or st.get("gherkin_text") or ""),
            body=str(st.get("body") or ""),
            highlight_note=str(st.get("highlight_note") or ""),
            overlay_mode=overlay_mode,
        )
        start_t = max(0.0, float(st.get("start_sec", 0.0)) / speed)
        end_t = max(start_t + 0.1, float(st.get("end_sec", start_t + 0.5)) / speed)
        card_specs.append((card_png, start_t, end_t))

    # Build ffmpeg filter_complex
    inputs = ["-i", str(raw_video_path)]
    for card_png, _, _ in card_specs:
        inputs.extend(["-i", str(card_png)])

    filters: list[str] = []
    pts_prefix = f"setpts={1.0 / speed:.6f}*PTS," if abs(speed - 1.0) > 1e-3 else ""
    if overlay_mode:
        filters.append(
            f"[0:v]{pts_prefix}scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,setsar=1[base0]"
        )
        overlay_y = h - bar_h - 8
    else:
        total_h = ensure_even(h + bar_h)
        filters.append(
            f"[0:v]{pts_prefix}scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,"
            f"pad={w}:{total_h}:0:0:color=#0f172a,setsar=1[base0]"
        )
        overlay_y = h

    prev_label = "base0"
    for idx, (_, start_t, end_t) in enumerate(card_specs, start=1):
        out_label = f"base{idx}"
        # Keep the last card visible until EOF slightly beyond end_t if rounded short
        end_expr = f"{end_t + 0.5:.3f}" if idx == len(card_specs) else f"{end_t:.3f}"
        filters.append(
            f"[{prev_label}][{idx}:v]overlay=0:{overlay_y}:"
            f"enable='between(t,{start_t:.3f},{end_expr})'[{out_label}]"
        )
        prev_label = out_label

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            f"[{prev_label}]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if proc.returncode == 0 and out_mp4.is_file():
        return out_mp4
    return None
