"""Stage 6: Conditional Subtitle Blur, Burmese Subtitle Overlay & Final MP4 Export."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from _media_utils import (
    escape_ffmpeg_filter_path,
    find_ffmpeg,
    find_myanmar_font,
    format_ass_time,
    probe_media,
    run_cmd,
)


def detect_subtitle_region(video_path: Path, sample_count: int = 18) -> tuple[int, int, int, int]:
    """Heuristically detect burned-in subtitle bounding box in the lower 38% of frames."""
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video for subtitle detection: {video_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))

    roi_y0 = int(height * 0.62)
    roi_h = height - roi_y0
    edge_accum = np.zeros((roi_h, width), dtype=np.float32)

    used = 0
    for i in range(sample_count):
        f_idx = int((total_frames * (i + 0.5)) / sample_count)
        cap.set(cv2.CAP_PROP_POS_FRAMES, min(total_frames - 1, max(0, f_idx)))
        ok, frame = cap.read()
        if not ok:
            continue
        roi = frame[roi_y0:height, 0:width]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        # High-contrast text edges (Sobel X captures vertical letter strokes cleanly)
        grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.hypot(grad_x, grad_y)
        mask = (mag > 95.0).astype(np.float32)
        edge_accum += mask
        used += 1
    cap.release()

    # Safe fallback lower-third subtitle band if detection signal is sparse
    fallback = (
        int(width * 0.08),
        int(height * 0.78),
        int(width * 0.84),
        int(height * 0.16),
    )
    if used == 0:
        return fallback

    density = edge_accum / float(used)
    row_score = density.mean(axis=1)
    thresh_row = max(0.035, float(row_score.max()) * 0.40)
    active_rows = np.where(row_score >= thresh_row)[0]
    if len(active_rows) < 6:
        return fallback

    y_min = max(0, int(active_rows.min()) - int(height * 0.015))
    y_max = min(roi_h, int(active_rows.max()) + int(height * 0.015))
    band = density[y_min:y_max, :]
    col_score = band.mean(axis=0)
    thresh_col = max(0.025, float(col_score.max()) * 0.25)
    active_cols = np.where(col_score >= thresh_col)[0]
    if len(active_cols) < int(width * 0.12):
        return fallback

    x_min = max(0, int(active_cols.min()) - int(width * 0.03))
    x_max = min(width, int(active_cols.max()) + int(width * 0.03))

    bx = x_min
    by = roi_y0 + y_min
    bw = max(32, min(width - bx, x_max - x_min))
    bh = max(24, min(height - by, y_max - y_min))

    # Ensure even dimensions for FFmpeg filters
    bx -= bx % 2
    by -= by % 2
    bw -= bw % 2
    bh -= bh % 2
    return (bx, by, max(32, bw), max(24, bh))


def save_blur_preview(video_path: Path, box: tuple[int, int, int, int], preview_path: Path) -> None:
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(video_path))
    total = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * 0.25))
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError("Could not read preview frame from video.")

    x, y, w, h = box
    roi = frame[y : y + h, x : x + w]
    if roi.size > 0:
        frame[y : y + h, x : x + w] = cv2.GaussianBlur(roi, (31, 31), 0)
    cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 180), 2)
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(preview_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    print(f"[Stage 6] Saved blur preview: {preview_path} (box={x},{y},{w},{h})")


def write_burmese_ass(
    manifest_path: Path,
    ass_path: Path,
    width: int,
    height: int,
    font_name: str,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    segments = sorted(manifest.get("segments", []), key=lambda s: float(s["start"]))

    # Scale font cleanly to portrait (9:16) or landscape (16:9)
    min_dim = min(width, height)
    font_size = max(24, int(round(min_dim * 0.044)))
    margin_v = max(28, int(round(height * 0.065)))
    margin_lr = max(24, int(round(width * 0.05)))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: BurmeseRecap,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00101010,&H88000000,-1,0,0,0,100,100,0,0,1,2.5,1.0,2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for seg in segments:
        start_s = float(seg["start"])
        clip_dur = float(seg.get("clip_duration") or (float(seg["end"]) - start_s))
        end_s = min(float(seg["end"]), start_s + clip_dur + 0.15)
        if end_s <= start_s:
            end_s = float(seg["end"])
        text = str(seg.get("subtitle_text") or seg.get("burmese_narration") or "").strip()
        if not text:
            continue
        ass_text = text.replace("\r\n", "\n").replace("\n", r"\N")
        lines.append(
            f"Dialogue: 0,{format_ass_time(start_s)},{format_ass_time(end_s)},BurmeseRecap,,0,0,0,,{ass_text}\n"
        )

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text("".join(lines), encoding="utf-8-sig")
    print(f"[Stage 6] Wrote Burmese ASS subtitles: {ass_path} (font={font_name}, size={font_size})")


def extract_verify_frames(video_path: Path, out_dir: Path) -> None:
    import cv2  # type: ignore

    out_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video_path))
    total = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    for frac, tag in [(0.2, "20pct"), (0.6, "60pct")]:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * frac))
        ok, frame = cap.read()
        if ok:
            p = out_dir / f"verify_{tag}.jpg"
            cv2.imwrite(str(p), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            print(f"[Stage 6] Saved verification frame: {p}")
    cap.release()


def parse_yes_no(val: str) -> bool:
    norm = val.strip().lower()
    if norm in {"yes", "y", "true"}:
        return True
    if norm in {"no", "n", "false"}:
        return False
    raise argparse.ArgumentTypeError("Expected 'yes' or 'no'.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stage 6: Conditionally apply subtitle blur & Burmese captions, then export MP4."
    )
    parser.add_argument("--video", required=True, help="Source video path.")
    parser.add_argument("--audio", required=True, help="Synchronized audio_final.wav from Stage 4.")
    parser.add_argument("--manifest", required=True, help="voiceover_manifest.json from Stage 3.")
    parser.add_argument("--out", required=True, help="Output MP4 path.")
    parser.add_argument(
        "--blur-subtitles",
        type=parse_yes_no,
        required=True,
        help="Explicit Stage 5 confirmation ('yes' or 'no'): blur burned-in original subtitles?",
    )
    parser.add_argument(
        "--add-burmese-subtitles",
        type=parse_yes_no,
        default=None,
        help="Explicit Stage 5 confirmation ('yes' or 'no'): render Burmese subtitles?",
    )
    parser.add_argument("--blur-box", default=None, help="Optional manual blur box as x,y,w,h.")
    parser.add_argument("--blur-sigma", type=int, default=18, help="Gaussian blur strength for subtitle mask.")
    parser.add_argument("--preview-blur", default=None, help="If set, only write blur detection preview image and exit.")
    parser.add_argument("--font-name", default=None, help="Override Myanmar Unicode font family name.")
    parser.add_argument("--verify-frames", default=None, help="Optional directory to dump post-render check frames.")
    args = parser.parse_args()

    video_path = Path(args.video)
    audio_path = Path(args.audio)
    manifest_path = Path(args.manifest)
    out_path = Path(args.out)

    meta = probe_media(video_path)
    width, height = int(meta["width"]), int(meta["height"])

    blur_box: tuple[int, int, int, int] | None = None
    if args.blur_subtitles:
        if args.blur_box:
            parts = [int(v.strip()) for v in args.blur_box.split(",")]
            if len(parts) != 4:
                raise ValueError("--blur-box must be x,y,w,h")
            blur_box = (parts[0], parts[1], parts[2], parts[3])
        else:
            blur_box = detect_subtitle_region(video_path)
        print(f"[Stage 6] Original subtitle blur ENABLED: box={blur_box}")

        if args.preview_blur:
            save_blur_preview(video_path, blur_box, Path(args.preview_blur))
            return 0
    else:
        print("[Stage 6] Original subtitle blur DISABLED (frames remain unmodified).")

    if args.add_burmese_subtitles is None:
        raise ValueError(
            "Stage 5 consent required: pass --add-burmese-subtitles yes or --add-burmese-subtitles no."
        )

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found.")

    ass_path: Path | None = None
    if args.add_burmese_subtitles:
        detected_font, font_file = find_myanmar_font()
        font_name = args.font_name or detected_font
        ass_path = manifest_path.parent / "burmese_subtitles.ass"
        write_burmese_ass(manifest_path, ass_path, width, height, font_name)
        if font_file is None:
            print("[Stage 6][WARN] No standard Myanmar Unicode TTF detected; verify glyph rendering in preview frames.")
    else:
        print("[Stage 6] Burmese subtitles DISABLED (audio narration only).")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-y", "-i", str(video_path), "-i", str(audio_path)]

    if not args.blur_subtitles and not args.add_burmese_subtitles:
        # Leave original video stream completely untouched (zero visual re-encoding!)
        cmd.extend(
            [
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-shortest",
                str(out_path),
            ]
        )
    else:
        filter_parts: list[str] = []
        current_v = "[0:v]"

        if args.blur_subtitles and blur_box is not None:
            x, y, w, h = blur_box
            filter_parts.append(f"{current_v}split=2[v_base][v_crop]")
            filter_parts.append(
                f"[v_crop]crop={w}:{h}:{x}:{y},gblur=sigma={args.blur_sigma}[v_blurred]"
            )
            filter_parts.append(f"[v_base][v_blurred]overlay={x}:{y}[v_after_blur]")
            current_v = "[v_after_blur]"

        if args.add_burmese_subtitles and ass_path is not None:
            esc_ass = escape_ffmpeg_filter_path(ass_path)
            filter_parts.append(f"{current_v}ass='{esc_ass}'[v_final]")
            current_v = "[v_final]"

        cmd.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                current_v,
                "-map",
                "1:a:0",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-shortest",
                str(out_path),
            ]
        )

    print("[Stage 6] Rendering final Burmese recap video...")
    run_cmd(cmd)

    out_meta = probe_media(out_path)
    print(
        f"[Stage 6] Export complete: {out_path} "
        f"({out_meta['width']}x{out_meta['height']}, duration={out_meta['duration']}s, has_audio={out_meta['has_audio']})"
    )

    if args.verify_frames:
        extract_verify_frames(out_path, Path(args.verify_frames))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
