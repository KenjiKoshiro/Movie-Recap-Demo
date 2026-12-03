"""Stage 1: Video Analysis, Keyframe Sampling & Automatic Language Detection."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from _media_utils import find_ffmpeg, probe_media, run_cmd


def extract_audio(video_path: Path, wav_out: Path) -> None:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg not found. Install via `winget install Gyan.FFmpeg` or `pip install imageio-ffmpeg`."
        )
    run_cmd(
        [
            ffmpeg,
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav_out),
        ]
    )


def extract_keyframes(video_path: Path, keyframes_dir: Path, max_frames: int = 12) -> list[dict]:
    import cv2  # type: ignore

    keyframes_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video for keyframe sampling: {video_path}")

    fps = float(cap.get(cv2.CAP_PROP_FPS)) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total_frames / fps if fps > 0 else 0.0

    count = min(max_frames, max(1, int(duration // 5) + 1))
    saved: list[dict] = []
    for idx in range(count):
        t = (duration * (idx + 0.5)) / count if duration > 0 else 0.0
        frame_idx = min(max(0, int(t * fps)), max(0, total_frames - 1))
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok, frame = cap.read()
        if not ok:
            continue
        out_file = keyframes_dir / f"frame_{idx + 1:02d}_{t:.1f}s.jpg"
        cv2.imwrite(str(out_file), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        saved.append({"index": idx + 1, "timestamp": round(t, 2), "path": str(out_file)})

    cap.release()
    return saved


def _load_wav_16k_float32(wav_path: Path):
    import wave

    import numpy as np  # type: ignore

    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_audio(wav_path: Path, model_size: str, device: str) -> tuple[str, float, list[dict]]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper is not installed. Run `pip install faster-whisper` to enable automatic transcription and language detection."
        ) from exc

    compute_type = "int8" if device == "cpu" else "float16"
    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    audio_np = _load_wav_16k_float32(wav_path)
    segments_iter, info = model.transcribe(
        audio_np,
        vad_filter=True,
        beam_size=5,
    )

    segments: list[dict] = []
    for i, seg in enumerate(segments_iter, start=1):
        text = seg.text.strip()
        if not text:
            continue
        segments.append(
            {
                "id": i,
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": text,
                "visual_note": "",
            }
        )
        if len(segments) % 50 == 0:
            print(f"[Stage 1] Transcribed {len(segments)} segments (at {seg.end/60.0:.1f} min)...", flush=True)

    return str(info.language), round(float(info.language_probability), 4), segments


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 1: Analyze source video and detect language.")
    parser.add_argument("--video", required=True, help="Path to source video file.")
    parser.add_argument("--work-dir", required=True, help="Working directory for intermediate artifacts.")
    parser.add_argument("--whisper-model", default="small", help="faster-whisper model size (tiny/base/small/medium/large-v3).")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="Inference device for faster-whisper.")
    parser.add_argument("--max-keyframes", type=int, default=12, help="Number of visual keyframes to sample.")
    parser.add_argument("--skip-asr", action="store_true", help="Skip Whisper ASR and only extract metadata, audio, and keyframes.")
    args = parser.parse_args()

    video_path = Path(args.video)
    if not video_path.exists():
        raise FileNotFoundError(f"Source video not found: {video_path}")

    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    meta = probe_media(video_path)
    (work_dir / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Stage 1] Probed video: {meta['width']}x{meta['height']} @ {meta['fps']}fps, duration={meta['duration']}s")

    audio_wav = work_dir / "audio_original.wav"
    if meta["has_audio"]:
        extract_audio(video_path, audio_wav)
        print(f"[Stage 1] Extracted source audio: {audio_wav}")
    else:
        print("[Stage 1] Warning: Source video has no audio track.")

    keyframes = extract_keyframes(video_path, work_dir / "keyframes", max_frames=args.max_keyframes)
    print(f"[Stage 1] Sampled {len(keyframes)} keyframes into {work_dir / 'keyframes'}")

    detected_lang = "unknown"
    lang_prob = 0.0
    segments: list[dict] = []

    if meta["has_audio"] and not args.skip_asr:
        detected_lang, lang_prob, segments = transcribe_audio(audio_wav, args.whisper_model, args.device)
        print(f"[Stage 1] Detected language: {detected_lang} (confidence={lang_prob}), segments={len(segments)}")

    transcript = {
        "video_path": str(video_path),
        "duration": meta["duration"],
        "width": meta["width"],
        "height": meta["height"],
        "fps": meta["fps"],
        "detected_language": detected_lang,
        "language_probability": lang_prob,
        "keyframes": keyframes,
        "segments": segments,
    }
    transcript_path = work_dir / "transcript.json"
    transcript_path.write_text(json.dumps(transcript, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Stage 1] Wrote transcript: {transcript_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
