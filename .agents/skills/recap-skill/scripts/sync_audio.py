"""Stage 4: Chronological Audio Synchronization & Background Ducking (Streaming Low-RAM)."""

from __future__ import annotations

import argparse
import json
import tempfile
import wave
from pathlib import Path

import numpy as np  # type: ignore

from _media_utils import find_ffmpeg, probe_media, run_cmd

TARGET_SR = 48000
BLOCK_SAMPLES = TARGET_SR * 60  # Stream in 60-second blocks (~23 MB peak RAM)


def _read_pcm16_mono(wav_path: Path) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as wf:
        ch = wf.getnchannels()
        sr = wf.getframerate()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw != 2:
        raise ValueError(f"Expected 16-bit PCM WAV, got {sw*8}-bit: {wav_path}")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != TARGET_SR:
        x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
        new_len = int(round(len(data) * TARGET_SR / sr))
        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return data


def _prepare_bg_wav(ffmpeg: str, bg_input: Path, out_wav: Path) -> None:
    run_cmd(
        [
            ffmpeg,
            "-y",
            "-i",
            str(bg_input),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(TARGET_SR),
            "-ac",
            "2",
            str(out_wav),
        ]
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 4: Assemble Burmese voiceover chronologically & mix audio.")
    parser.add_argument("--video", required=True, help="Source video path.")
    parser.add_argument("--manifest", required=True, help="Path to voiceover_manifest.json.")
    parser.add_argument("--out", required=True, help="Output synchronized WAV path.")
    parser.add_argument(
        "--bg-source",
        default=None,
        help="Optional pre-separated background/instrumental audio file (overrides source video audio).",
    )
    parser.add_argument(
        "--remove-original-vocals",
        action="store_true",
        default=True,
        help="Default: separate and remove original spoken vocals while preserving BGM & SFX (falls back to muting BG if unavailable).",
    )
    parser.add_argument(
        "--keep-original-bg",
        action="store_true",
        help="Keep raw original audio track (including original voices) ducked under narration.",
    )
    parser.add_argument(
        "--mute-bg",
        action="store_true",
        help="Completely remove original background audio (voiceover only).",
    )
    parser.add_argument("--bg-volume", type=float, default=0.32, help="Background volume when voiceover is active (0.0-1.0).")
    parser.add_argument("--bg-idle-volume", type=float, default=0.62, help="Background volume during silent gaps (0.0-1.0).")
    parser.add_argument("--vo-gain", type=float, default=1.05, help="Voiceover vocal gain multiplier.")
    args = parser.parse_args()

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found.")

    video_path = Path(args.video)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    segments = sorted(manifest.get("segments", []), key=lambda s: float(s["start"]))
    if not segments:
        raise ValueError("Manifest contains no voiceover segments.")

    meta = probe_media(video_path)
    duration = float(meta["duration"])
    total_samples = max(1, int(round(duration * TARGET_SR)))

    # Pre-plan non-overlapping clip intervals (start_sample, end_sample, clip_path)
    placed: list[tuple[int, int, Path]] = []
    prev_end_sample = 0
    overlaps = 0
    for seg in segments:
        clip_path = Path(seg["clip_path"])
        if not clip_path.exists():
            raise FileNotFoundError(f"Missing voiceover clip: {clip_path}")
        with wave.open(str(clip_path), "rb") as wf:
            clip_len = int(round(wf.getnframes() * TARGET_SR / float(wf.getframerate())))
        start_sample = max(0, int(round(float(seg["start"]) * TARGET_SR)))
        if start_sample < prev_end_sample:
            overlaps += 1
            start_sample = prev_end_sample
        end_sample = min(total_samples, start_sample + clip_len)
        if end_sample > start_sample:
            placed.append((start_sample, end_sample, clip_path))
            prev_end_sample = end_sample

    # Resolve background source per Original Voice Removal Policy
    bg_input: Path | None = None
    if args.mute_bg or not meta["has_audio"]:
        bg_mode = "muted"
    elif args.bg_source:
        bg_input = Path(args.bg_source)
        bg_mode = f"custom BGM ({bg_input.name})"
    elif args.keep_original_bg:
        bg_input = video_path
        bg_mode = "ducked original audio"
    elif args.remove_original_vocals:
        try:
            from separate_vocals import MODEL_FILENAME, separate_instrumental

            inst_wav = Path(args.out).parent / "bg_instrumental.wav"
            model_path = Path(__file__).resolve().parents[4] / "models" / MODEL_FILENAME
            separate_instrumental(video_path, inst_wav, model_path)
            bg_input = inst_wav
            bg_mode = "vocal-removed BGM"
        except Exception as exc:
            print(
                f"[Stage 4][WARN] Vocal removal unavailable ({exc}). "
                "Falling back to removing background sound completely so original voices do not clash.",
                flush=True,
            )
            bg_input = None
            bg_mode = "muted (vocal removal fallback)"

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pad = int(0.15 * TARGET_SR)
    smooth_win = max(1, int(0.12 * TARGET_SR))
    kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)

    with tempfile.TemporaryDirectory() as tmp:
        bg_wf = None
        bg_frames_total = 0
        if bg_input is not None:
            bg_wav_48k = Path(tmp) / "bg48k.wav"
            _prepare_bg_wav(ffmpeg, bg_input, bg_wav_48k)
            bg_wf = wave.open(str(bg_wav_48k), "rb")
            bg_frames_total = bg_wf.getnframes()

        try:
            with wave.open(str(out_path), "wb") as out_wf:
                out_wf.setnchannels(2)
                out_wf.setsampwidth(2)
                out_wf.setframerate(TARGET_SR)

                clip_cache: dict[Path, np.ndarray] = {}
                for b0 in range(0, total_samples, BLOCK_SAMPLES):
                    b1 = min(total_samples, b0 + BLOCK_SAMPLES)
                    blen = b1 - b0
                    vo_block = np.zeros(blen, dtype=np.float32)
                    duck_block = np.zeros(blen, dtype=np.float32)

                    for s0, s1, cpath in placed:
                        if s1 + pad <= b0 or s0 - pad >= b1:
                            continue
                        # Ducking region
                        d0 = max(b0, s0 - pad) - b0
                        d1 = min(b1, s1 + pad) - b0
                        if d1 > d0:
                            duck_block[d0:d1] = 1.0
                        # Voiceover audio overlap
                        o0 = max(b0, s0)
                        o1 = min(b1, s1)
                        if o1 > o0:
                            if cpath not in clip_cache:
                                clip_cache[cpath] = _read_pcm16_mono(cpath) * float(args.vo_gain)
                            clip = clip_cache[cpath]
                            c_start = o0 - s0
                            c_end = min(len(clip), c_start + (o1 - o0))
                            actual = c_end - c_start
                            if actual > 0:
                                vo_block[o0 - b0 : o0 - b0 + actual] += clip[c_start:c_end]
                        if s1 <= b1:
                            clip_cache.pop(cpath, None)

                    if bg_wf is not None:
                        bg_block = np.zeros((blen, 2), dtype=np.float32)
                        if b0 < bg_frames_total:
                            bg_wf.setpos(b0)
                            to_read = min(blen, bg_frames_total - b0)
                            raw = bg_wf.readframes(to_read)
                            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, 2) / 32768.0
                            bg_block[: len(arr)] = arr
                        smooth_mask = np.convolve(duck_block, kernel, mode="same")
                        bg_gain = args.bg_idle_volume * (1.0 - smooth_mask) + args.bg_volume * smooth_mask
                        mixed = bg_block * bg_gain[:, None] + vo_block[:, None]
                    else:
                        mixed = np.stack([vo_block, vo_block], axis=1)

                    # Soft-knee safety limiter prevents harsh digital clipping
                    mixed = np.where(np.abs(mixed) > 0.90, np.sign(mixed) * (0.90 + 0.08 * np.tanh((np.abs(mixed) - 0.90) / 0.08)), mixed)
                    pcm = (np.clip(mixed, -0.98, 0.98) * 32767.0).astype(np.int16)
                    out_wf.writeframes(pcm.tobytes())
        finally:
            if bg_wf is not None:
                bg_wf.close()

    print(
        f"[Stage 4] Exported synchronized audio: {out_path} "
        f"(duration={total_samples/TARGET_SR:.2f}s, segments={len(placed)}, "
        f"bg_mode={bg_mode}, overlaps_resolved={overlaps})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
