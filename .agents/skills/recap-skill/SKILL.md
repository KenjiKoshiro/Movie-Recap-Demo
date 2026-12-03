---
name: recap-skill
description: >-
  End-to-end foreign-language video analysis, natural Burmese recap translation,
  synchronized Burmese voiceover generation, and conditional subtitle processing.
  Use this skill whenever the user supplies a source video and asks for a
  Burmese-language recap narration, voiceover alignment, subtitle blurring, or
  Burmese caption overlays in the Recap-Videos project.
---

# recap-skill — Automated Burmese Video Recap Pipeline

Transform any foreign-language source video into a chronologically synchronized
Burmese recap video while giving the user explicit control over original
subtitle obfuscation and Burmese caption overlays.

> **Project Scope:** This skill belongs exclusively to `Recap-Videos`
> (`.agents/skills/recap-skill/`).

## Core Standards (Non-Negotiable)

1. **Strict Sequential Execution:** Execute Stages 1 through 6 in exact order.
   Never skip ahead to rendering before finishing Stages 1–5.
2. **Temporal Accuracy:** Every Burmese voiceover segment MUST remain locked to
   its source `[start, end]` timestamp window so narration matches on-screen
   action from start to finish without overlapping adjacent clips.
3. **Natural Burmese Recap Tone:** Prioritize idiomatic, engaging storytelling
   Burmese suitable for movie/drama/short-form recaps (see
   [burmese-recap-style.md](./references/burmese-recap-style.md)) rather than
   stiff word-for-word literal translation. Always use **Myanmar Unicode** (UTF-8),
   never Zawgyi.
4. **Strict User Consent (Stage 5 Gate):** **NEVER** apply original subtitle
   blurring or Burmese subtitle overlays automatically. You MUST pause in
   Stage 5, ask both confirmation questions explicitly, and strictly honor each
   answer.
5. **Original Voice Removal Policy (Stage 4):** Always remove the original
   spoken voice while **preserving background music and SFX** whenever possible
   (via `separate_vocals.py` / `UVR-MDX-NET-Inst_HQ_3.onnx`). If vocal
   separation is not possible or fails, **remove the original background sound
   completely** (`--mute-bg`) rather than letting original foreign voices bleed
   underneath the Burmese narration.

---

## Pre-Flight Check

Before starting Stage 1 on a new video, verify the local environment:

```powershell
python .agents/skills/recap-skill/scripts/check_env.py
```

If required packages (`edge-tts`, `faster-whisper`, `opencv-python`, `pillow`)
or `ffmpeg`/`ffprobe` are missing, tell the user and install/configure them
inside the project's virtual environment before proceeding.

Create a per-video working directory `work/<video_slug>/` to keep intermediate
artifacts organized (`transcript.json`, `recap_script.json`, `clips/`,
`voiceover_synced.wav`, `subtitles.ass`, `preview_blur.jpg`).

---

## 6-Stage End-to-End Execution Pipeline

### Stage 1 — Video Analysis & Language Detection

Analyze the source video's audio track and visual narrative to automatically
detect the spoken source language, extract dialogue/scene events, and record
accurate `start` and `end` timestamps.

1. Run the analysis helper:
   ```powershell
   python .agents/skills/recap-skill/scripts/analyze_video.py `
     --video "<path/to/source_video>" `
     --work-dir "work/<video_slug>"
   ```
2. This outputs:
   - `work/<video_slug>/metadata.json` (resolution, fps, duration, streams)
   - `work/<video_slug>/audio_original.wav` (extracted source audio)
   - `work/<video_slug>/transcript.json` (detected ISO language code +
     timestamped speech segments following
     [pipeline-schemas.md](./references/pipeline-schemas.md))
   - `work/<video_slug>/keyframes/` (sampled scene frames for visual context
     and burned-in subtitle inspection)
3. Inspect `work/<video_slug>/keyframes/` if dialogue alone misses crucial
   visual beats (e.g., silent action scenes, on-screen text, scene transitions)
   and note any burned-in foreign subtitles present in the lower third.

**Verify:** Confirm `transcript.json` has a detected `language`, valid monotonic
`start < end` timestamps, and full timeline coverage.

---

### Stage 2 — Burmese Recap Translation

Translate and adapt the extracted transcript + visual narrative into natural,
engaging, recap-style Burmese.

1. Read [burmese-recap-style.md](./references/burmese-recap-style.md) and
   [pipeline-schemas.md](./references/pipeline-schemas.md).
2. Convert `work/<video_slug>/transcript.json` into
   `work/<video_slug>/recap_script.json`.
3. Rules for every segment:
   - Map strictly to its corresponding source `[start, end]` timestamp window
     (merging adjacent short dialogue turns into cohesive narrative beats only
     when keeping chronological order intact and never exceeding scene
     boundaries).
   - Write idiomatic storytelling Burmese (third-person narrator voice,
     natural connectors, punchy opening hook, smooth pacing).
   - Keep each segment's spoken length proportional to `end - start`
     (target ~3.5–4.5 Burmese syllables per second) so Stage 3 voiceover fits
     cleanly without excessive speed-up.
   - Include a concise `subtitle_text` (broken cleanly into 1–2 short lines if
     needed) alongside the `burmese_narration` text.

**Verify:** Validate that `recap_script.json` is valid UTF-8 Myanmar Unicode,
all segments are strictly ordered (`seg[i].end <= seg[i+1].start`), and every
segment has non-empty `burmese_narration`.

---

### Stage 3 — Burmese Voiceover Synthesis

Generate clear Burmese voiceover audio clips for each translated segment,
pacing speech rate so narration fits cleanly within its assigned scene
boundaries without overlapping adjacent clips.

1. Run the voiceover synthesis script:
   ```powershell
   python .agents/skills/recap-skill/scripts/synthesize_voiceover.py `
     --script "work/<video_slug>/recap_script.json" `
     --out-dir "work/<video_slug>/clips" `
     --voice "my-MM-NilarNeural"
   ```
   - Available neural voices: `my-MM-NilarNeural` (female, default) or
     `my-MM-ThihaNeural` (male). Honor user voice preference if specified.
2. The script automatically:
   - Generates each clip with `edge-tts`.
   - Measures the generated clip duration against its window (`end - start`).
   - Adjusts speech rate (retry with higher TTS `rate`, then mild FFmpeg
     `atempo` up to `1.28x`) so the clip fits cleanly inside its assigned slot
     with a small safety margin (`0.08s`).
   - Flags any segment in `work/<video_slug>/voiceover_manifest.json` that
     still overflows; if flagged, tighten that segment's Burmese phrasing in
     `recap_script.json` and re-run for that clip instead of letting clips
     collide.

**Verify:** Check `voiceover_manifest.json` confirms `overflow_count == 0` and
all clip files exist with non-zero duration.

---

### Stage 4 — Chronological Audio Synchronization

Assemble and align all generated Burmese voiceover segments in exact
chronological order along the video timeline following the **Original Voice
Removal Policy**:

- **Preferred (default):** Remove original spoken vocals while **keeping
  background music and SFX** via [separate_vocals.py](./scripts/separate_vocals.py)
  (`UVR-MDX-NET-Inst_HQ_3.onnx`), then smoothly duck the instrumental BGM
  underneath the Burmese voiceover.
- **Fallback (if vocal separation is unavailable or fails):** Remove the
  original background sound completely (`--mute-bg`) and export clean Burmese
  narration only—never leave raw foreign dialogue clashing with the Burmese
  voiceover.

1. Run the audio synchronization script (defaults to `--remove-original-vocals`
   with automatic fallback to `--mute-bg` if separation cannot run):
   ```powershell
   python .agents/skills/recap-skill/scripts/sync_audio.py `
     --video "<path/to/source_video>" `
     --manifest "work/<video_slug>/voiceover_manifest.json" `
     --out "work/<video_slug>/audio_final.wav" `
     --bg-volume 0.32 `
     --bg-idle-volume 0.62
   ```
   - To force complete background removal (voiceover only), pass `--mute-bg`.
   - If you already generated `bg_instrumental.wav`, pass
     `--bg-source "work/<video_slug>/bg_instrumental.wav"` to reuse it without
     re-running separation.
2. The script:
   - Strips original spoken dialogue via UVR MDX-Net ONNX while preserving BGM
     and ambient sound effects (or falls back cleanly to muted background if
     vocal removal is unavailable).
   - Places every clip at its exact `start` timestamp in chronological order on
     a timeline matching the source video duration.
   - Verifies zero overlap between consecutive narration clips and smoothly
     ducks the instrumental BGM during narration for crisp vocal clarity.

**Verify:** Confirm `audio_final.wav` exists, matches the source video duration
within `0.2s`, and has no clipping or overlap warnings.

---

### Stage 5 — Interactive User Prompts (MANDATORY PAUSE)

**STOP HERE before rendering the final video.**

You MUST pause and ask the user both explicit configuration questions below
(use `ask_question` or clear direct prompts) and wait for their explicit
responses before proceeding to Stage 6:

1. **Original Subtitle Blur:** *"Blur existing subtitles in the video?"*
   - **Yes:** Detect the bounding region of hardcoded/burned-in source
     subtitles and apply a clean Gaussian or box blur mask across those frames.
   - **No:** Leave original video frames completely unblurred and visually
     unmodified.
2. **Burmese Subtitles:** *"Add Burmese subtitles to the video?"*
   - **Yes:** Generate time-synced Burmese captions matching the recap
     voiceover and render them legibly onto the lower third of the video.
   - **No:** Omit all Burmese text overlays and export the video with audio
     narration only.

Do **not** assume defaults for either toggle. Proceed to Stage 6 only after the
user explicitly confirms both answers.

---

### Stage 6 — Conditional Rendering & Export

Apply ONLY the user's confirmed choices from Stage 5, composite the
synchronized Burmese voiceover onto the video, and export the final MP4.

1. If the user confirmed **Original Subtitle Blur = Yes**, optionally generate a
   blur-region detection preview first:
   ```powershell
   python .agents/skills/recap-skill/scripts/render_recap.py `
     --video "<path/to/source_video>" `
     --audio "work/<video_slug>/audio_final.wav" `
     --manifest "work/<video_slug>/voiceover_manifest.json" `
     --out "output/<video_slug>_burmese_recap.mp4" `
     --blur-subtitles yes `
     --preview-blur "work/<video_slug>/preview_blur.jpg"
   ```
   Inspect `preview_blur.jpg` to verify the detected blur box cleanly covers
   the burned-in subtitles without obscuring faces or key action. Pass
   `--blur-box x,y,w,h` to refine if needed.

2. Run final rendering matching the user's exact Stage 5 answers:
   ```powershell
   python .agents/skills/recap-skill/scripts/render_recap.py `
     --video "<path/to/source_video>" `
     --audio "work/<video_slug>/audio_final.wav" `
     --manifest "work/<video_slug>/voiceover_manifest.json" `
     --out "output/<video_slug>_burmese_recap.mp4" `
     --blur-subtitles <yes|no> `
     --add-burmese-subtitles <yes|no>
   ```

3. **Verification before finishing:**
   - Confirm `output/<video_slug>_burmese_recap.mp4` exists and is playable.
   - Confirm video + audio streams and duration match the source video via
     `ffprobe` output printed by `render_recap.py`.
   - Extract 1–2 verification frames (using `--verify-frames`) and inspect them
     to confirm:
     - If blur = Yes: original subtitles are cleanly blurred.
     - If blur = No: original frames are completely untouched.
     - If Burmese subtitles = Yes: Myanmar Unicode glyphs render cleanly and
       legibly in the lower third (no broken shaping or boxes).
     - If Burmese subtitles = No: zero text overlays were added.
   - Report the output path and summary of applied options to the user.
