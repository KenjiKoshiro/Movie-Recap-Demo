"""Stage 3: Burmese Voiceover Synthesis with Automatic Scene-Boundary Pacing.

Supports concurrent async edge-tts synthesis + automatic resume for long videos.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from _media_utils import find_ffmpeg, probe_wav_duration, run_cmd


async def _tts_to_mp3(text: str, voice: str, rate: str, out_mp3: Path, retries: int = 4) -> None:
    import edge_tts  # type: ignore

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await communicate.save(str(out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 128:
                return
        except Exception as exc:
            last_err = exc
            await asyncio.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"edge-tts failed after {retries} attempts: {last_err}")


def _mp3_to_wav(ffmpeg: str, src_mp3: Path, dst_wav: Path, atempo: float = 1.0) -> None:
    cmd = [ffmpeg, "-y", "-i", str(src_mp3)]
    if abs(atempo - 1.0) > 0.01:
        filters: list[str] = []
        rem = atempo
        while rem > 2.0:
            filters.append("atempo=2.0")
            rem /= 2.0
        while rem < 0.5:
            filters.append("atempo=0.5")
            rem /= 0.5
        filters.append(f"atempo={rem:.4f}")
        cmd.extend(["-filter:a", ",".join(filters)])
    cmd.extend(["-acodec", "pcm_s16le", "-ar", "48000", "-ac", "1", str(dst_wav)])
    run_cmd(cmd)


def _format_rate(pct: int) -> str:
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


async def _process_segment(
    sem: asyncio.Semaphore,
    ffmpeg: str,
    seg: dict,
    idx: int,
    total: int,
    out_dir: Path,
    tmp_dir: Path,
    voice: str,
    base_rate_pct: int,
    max_tts_rate_pct: int,
    max_atempo: float,
    safety_margin: float,
    force: bool,
) -> dict:
    seg_id = int(seg.get("id", idx))
    start = float(seg["start"])
    end = float(seg["end"])
    window = max(0.2, end - start)
    target_max = max(0.15, window - safety_margin)

    narration = str(seg.get("burmese_narration", "")).strip()
    if not narration:
        raise ValueError(f"Segment {seg_id} has empty burmese_narration.")
    subtitle_text = str(seg.get("subtitle_text") or narration).strip()

    raw_mp3 = tmp_dir / f"seg_{seg_id:04d}.mp3"
    final_wav = out_dir / f"seg_{seg_id:04d}.wav"

    # Resume shortcut: skip already synthesized clips that fit their window
    if not force and final_wav.exists() and final_wav.stat().st_size > 1000:
        existing_dur = probe_wav_duration(final_wav)
        if 0.05 < existing_dur <= window:
            return {
                "id": seg_id,
                "start": round(start, 3),
                "end": round(end, 3),
                "window_duration": round(window, 3),
                "clip_path": str(final_wav),
                "clip_duration": round(existing_dur, 3),
                "tts_rate": "cached",
                "atempo_applied": 1.0,
                "fits_window": True,
                "burmese_narration": narration,
                "subtitle_text": subtitle_text,
            }

    async with sem:
        chosen_rate_pct = base_rate_pct
        await _tts_to_mp3(narration, voice, _format_rate(chosen_rate_pct), raw_mp3)
        await asyncio.to_thread(_mp3_to_wav, ffmpeg, raw_mp3, final_wav, 1.0)
        clip_dur = probe_wav_duration(final_wav)
        atempo_used = 1.0

        if clip_dur > target_max:
            needed_ratio = clip_dur / target_max
            suggested_pct = min(max_tts_rate_pct, base_rate_pct + int((needed_ratio - 1.0) * 100) + 4)
            if suggested_pct > chosen_rate_pct:
                chosen_rate_pct = suggested_pct
                await _tts_to_mp3(narration, voice, _format_rate(chosen_rate_pct), raw_mp3)
                await asyncio.to_thread(_mp3_to_wav, ffmpeg, raw_mp3, final_wav, 1.0)
                clip_dur = probe_wav_duration(final_wav)

        if clip_dur > target_max:
            needed_atempo = clip_dur / target_max
            atempo_used = min(max_atempo, needed_atempo)
            await asyncio.to_thread(_mp3_to_wav, ffmpeg, raw_mp3, final_wav, atempo_used)
            clip_dur = probe_wav_duration(final_wav)

    fits = clip_dur <= window
    if not fits:
        print(
            f"[Stage 3][WARN] Segment {seg_id}/{total}: clip={clip_dur:.2f}s > window={window:.2f}s.",
            flush=True,
        )
    elif seg_id == 1 or seg_id % 25 == 0 or seg_id == total:
        print(
            f"[Stage 3] Segment {seg_id:04d}/{total}: {start:.1f}s-{end:.1f}s "
            f"(clip={clip_dur:.2f}s, rate={_format_rate(chosen_rate_pct)}, atempo={atempo_used:.2f}x)",
            flush=True,
        )

    return {
        "id": seg_id,
        "start": round(start, 3),
        "end": round(end, 3),
        "window_duration": round(window, 3),
        "clip_path": str(final_wav),
        "clip_duration": round(clip_dur, 3),
        "tts_rate": _format_rate(chosen_rate_pct),
        "atempo_applied": round(atempo_used, 3),
        "fits_window": fits,
        "burmese_narration": narration,
        "subtitle_text": subtitle_text,
    }


def synthesize_all(
    script_path: Path,
    out_dir: Path,
    voice: str,
    base_rate_pct: int,
    max_tts_rate_pct: int,
    max_atempo: float,
    safety_margin: float,
    concurrency: int = 6,
    force: bool = False,
) -> dict:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg not found. Install via `winget install Gyan.FFmpeg` or `pip install imageio-ffmpeg`."
        )

    data = json.loads(script_path.read_text(encoding="utf-8"))
    segments = data.get("segments", [])
    if not segments:
        raise ValueError(f"No segments found in {script_path}")

    segments = sorted(segments, key=lambda s: float(s["start"]))
    for i, seg in enumerate(segments):
        start = float(seg["start"])
        end = float(seg["end"])
        if end <= start:
            raise ValueError(f"Segment {seg.get('id', i+1)} has invalid window: start={start}, end={end}")
        if i > 0 and start < float(segments[i - 1]["end"]) - 1e-3:
            raise ValueError(
                f"Overlapping timestamps between segment {segments[i-1].get('id', i)} "
                f"(end={segments[i-1]['end']}) and segment {seg.get('id', i+1)} (start={start})"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = out_dir / "_raw_mp3"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    async def _run_all() -> list[dict]:
        sem = asyncio.Semaphore(max(1, concurrency))
        tasks = [
            _process_segment(
                sem=sem,
                ffmpeg=ffmpeg,
                seg=seg,
                idx=idx,
                total=len(segments),
                out_dir=out_dir,
                tmp_dir=tmp_dir,
                voice=voice,
                base_rate_pct=base_rate_pct,
                max_tts_rate_pct=max_tts_rate_pct,
                max_atempo=max_atempo,
                safety_margin=safety_margin,
                force=force,
            )
            for idx, seg in enumerate(segments, start=1)
        ]
        results = await asyncio.gather(*tasks)
        return sorted(results, key=lambda r: float(r["start"]))

    manifest_segments = asyncio.run(_run_all())
    overflow_count = sum(1 for s in manifest_segments if not s["fits_window"])

    return {
        "video_path": data.get("video_path", ""),
        "voice": voice,
        "overflow_count": overflow_count,
        "segments": manifest_segments,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 3: Synthesize Burmese voiceover clips.")
    parser.add_argument("--script", required=True, help="Path to recap_script.json.")
    parser.add_argument("--out-dir", required=True, help="Output directory for generated WAV clips.")
    parser.add_argument("--manifest-out", default=None, help="Path to write voiceover_manifest.json.")
    parser.add_argument("--voice", default="my-MM-NilarNeural", help="Edge TTS Burmese voice (my-MM-NilarNeural or my-MM-ThihaNeural).")
    parser.add_argument("--base-rate", type=int, default=4, help="Default TTS speed boost percentage (e.g. 4 -> +4%%).")
    parser.add_argument("--max-rate", type=int, default=30, help="Max TTS rate boost percentage before atempo.")
    parser.add_argument("--max-atempo", type=float, default=1.28, help="Max FFmpeg atempo multiplier for clean vocal quality.")
    parser.add_argument("--safety-margin", type=float, default=0.08, help="Seconds of breathing room before next segment.")
    parser.add_argument("--concurrency", type=int, default=6, help="Max concurrent TTS requests.")
    parser.add_argument("--force", action="store_true", help="Re-synthesize all clips even if cached WAV exists.")
    args = parser.parse_args()

    script_path = Path(args.script)
    out_dir = Path(args.out_dir)
    manifest_path = Path(args.manifest_out) if args.manifest_out else script_path.parent / "voiceover_manifest.json"

    manifest = synthesize_all(
        script_path=script_path,
        out_dir=out_dir,
        voice=args.voice,
        base_rate_pct=args.base_rate,
        max_tts_rate_pct=args.max_rate,
        max_atempo=args.max_atempo,
        safety_margin=args.safety_margin,
        concurrency=args.concurrency,
        force=args.force,
    )
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Stage 3] Wrote manifest: {manifest_path} (overflow_count={manifest['overflow_count']})", flush=True)
    return 0 if manifest["overflow_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
