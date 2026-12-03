"""Stage 2 Burmese Recap Translator powered by recap-skill references & Gemini API."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Callable

import httpx

from web.config import GEMINI_API_KEY, GEMINI_MODEL, REFERENCES_DIR, SKILL_DIR

MYANMAR_CHAR_RE = re.compile(r"[\u1000-\u109F]")


def load_skill_references() -> tuple[str, str]:
    """Load burmese-recap-style.md and pipeline-schemas.md directly from recap-skill."""
    style_path = REFERENCES_DIR / "burmese-recap-style.md"
    schema_path = REFERENCES_DIR / "pipeline-schemas.md"
    style_md = style_path.read_text(encoding="utf-8") if style_path.exists() else ""
    schema_md = schema_path.read_text(encoding="utf-8") if schema_path.exists() else ""
    return style_md, schema_md


def load_skill_summary() -> dict[str, Any]:
    """Read recap-skill SKILL.md metadata for display in the web UI."""
    skill_md = SKILL_DIR / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8") if skill_md.exists() else ""
    return {
        "name": "recap-skill",
        "path": str(SKILL_DIR),
        "installed": skill_md.exists(),
        "stages": [
            {"id": 1, "title": "Video Analysis & Language Detection", "script": "analyze_video.py"},
            {"id": 2, "title": "Burmese Recap Translation", "script": "Gemini API / Interactive Editor"},
            {"id": 3, "title": "Burmese Voiceover Synthesis", "script": "synthesize_voiceover.py"},
            {"id": 4, "title": "Audio Sync & Original Voice Removal", "script": "sync_audio.py + separate_vocals.py"},
            {"id": 5, "title": "Subtitle Consent Gate & Blur Preview", "script": "Mandatory User Confirmation"},
            {"id": 6, "title": "Conditional Rendering & MP4 Export", "script": "render_recap.py"},
        ],
        "has_style_guide": (REFERENCES_DIR / "burmese-recap-style.md").exists(),
        "has_schema_doc": (REFERENCES_DIR / "pipeline-schemas.md").exists(),
        "skill_length": len(text),
    }


def validate_and_normalize_script(data: dict[str, Any], default_video_path: str = "") -> tuple[dict[str, Any], list[str]]:
    """Validate recap_script.json against recap-skill pipeline-schemas.md rules."""
    warnings: list[str] = []
    if not isinstance(data, dict):
        raise ValueError("recap_script.json must be a JSON object.")

    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise ValueError("recap_script.json must contain a non-empty 'segments' list.")

    cleaned: list[dict[str, Any]] = []
    for idx, seg in enumerate(raw_segments, start=1):
        if not isinstance(seg, dict):
            raise ValueError(f"Segment #{idx} must be an object.")
        try:
            start = round(float(seg["start"]), 3)
            end = round(float(seg["end"]), 3)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Segment #{idx} has invalid start/end timestamps.") from exc

        if start < 0:
            start = 0.0
        if end <= start:
            raise ValueError(f"Segment #{idx} must have end > start (got start={start}, end={end}).")

        narration = str(seg.get("burmese_narration", "")).strip()
        if not narration:
            raise ValueError(f"Segment #{idx} has empty burmese_narration.")

        if not MYANMAR_CHAR_RE.search(narration):
            warnings.append(f"Segment #{idx} does not appear to contain Myanmar Unicode characters.")

        subtitle_text = str(seg.get("subtitle_text") or narration).strip()
        source_text = str(seg.get("source_text", "")).strip()

        cleaned.append(
            {
                "id": int(seg.get("id", idx)),
                "start": start,
                "end": end,
                "source_text": source_text,
                "burmese_narration": narration,
                "subtitle_text": subtitle_text,
            }
        )

    cleaned.sort(key=lambda s: (s["start"], s["end"]))

    # Enforce monotonic non-overlapping boundaries strictly (seg[i].end <= seg[i+1].start)
    for i in range(len(cleaned)):
        cleaned[i]["id"] = i + 1
        if i > 0 and cleaned[i]["start"] < cleaned[i - 1]["end"]:
            overlap = cleaned[i - 1]["end"] - cleaned[i]["start"]
            if overlap <= 0.5 and cleaned[i - 1]["end"] - overlap > cleaned[i - 1]["start"] + 0.15:
                cleaned[i - 1]["end"] = cleaned[i]["start"]
                warnings.append(
                    f"Auto-trimmed small {overlap:.2f}s overlap between segments {i} and {i + 1}."
                )
            else:
                raise ValueError(
                    f"Overlapping timestamps between segment {i} (end={cleaned[i - 1]['end']}) "
                    f"and segment {i + 1} (start={cleaned[i]['start']})."
                )

    normalized = {
        "video_path": str(data.get("video_path") or default_video_path),
        "source_language": str(data.get("source_language") or "unknown"),
        "target_language": "my",
        "voice": str(data.get("voice") or "my-MM-NilarNeural"),
        "segments": cleaned,
    }
    return normalized, warnings


def _build_system_instruction(style_md: str, custom_instructions: str = "") -> str:
    extra = f"\n\nAdditional User Direction:\n{custom_instructions.strip()}" if custom_instructions.strip() else ""
    return f"""You are an expert Myanmar (Burmese) movie/drama/short-form video recap narrator executing Stage 2 of `recap-skill`.

Follow the official Burmese Recap Style Guide below strictly:
---
{style_md}
---

STRICT OUTPUT REQUIREMENTS:
1. Return ONLY valid JSON matching this exact structure:
   {{
     "segments": [
       {{
         "id": 1,
         "start": 0.40,
         "end": 4.20,
         "source_text": "Brief source dialogue summary",
         "burmese_narration": "Natural storytelling Myanmar Unicode narration",
         "subtitle_text": "1-2 short Myanmar Unicode subtitle lines\\nwith optional newline"
       }}
     ]
   }}
2. Strictly use UTF-8 Myanmar Unicode (NEVER Zawgyi).
3. Keep timestamps strictly chronological and non-overlapping (`start >= 0`, `end > start`, `segments[i].end <= segments[i+1].start`).
4. Respect the pacing budget (~3.5 to 4.5 Burmese syllables per second inside each `end - start` window) so voiceover fits cleanly without speeding up excessively.
5. You may merge adjacent very short dialogue fragments into one cohesive narrative beat ONLY if timestamps remain strictly inside the combined `[start, end]` range and never cross scene boundaries.
6. Every segment must have a non-empty `burmese_narration` and a concise 1–2 line `subtitle_text`.{extra}
"""


def build_copy_prompt(
    transcript: dict[str, Any],
    voice: str = "my-MM-NilarNeural",
    custom_instructions: str = "",
) -> str:
    """Build a ready-to-paste prompt for users who want to translate without an API key."""
    style_md, schema_md = load_skill_references()
    compact_transcript = {
        "video_path": transcript.get("video_path", ""),
        "duration": transcript.get("duration", 0),
        "detected_language": transcript.get("detected_language", "unknown"),
        "segments": transcript.get("segments", []),
    }
    extra = f"\nAdditional style notes: {custom_instructions.strip()}\n" if custom_instructions.strip() else ""
    return (
        "Please execute Stage 2 of `recap-skill` and return ONLY a valid JSON object matching `recap_script.json`.\n\n"
        f"Target voice: `{voice}`\n"
        f"{extra}\n"
        "=== BURMESE RECAP STYLE GUIDE ===\n"
        f"{style_md}\n\n"
        "=== PIPELINE SCHEMA ===\n"
        f"{schema_md}\n\n"
        "=== STAGE 1 TRANSCRIPT (transcript.json) ===\n"
        f"```json\n{json.dumps(compact_transcript, indent=2, ensure_ascii=False)}\n```\n\n"
        "Return ONLY the complete `recap_script.json` JSON object (UTF-8 Myanmar Unicode, no markdown fences if possible)."
    )


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


def _load_keyframe_parts(work_dir: Path, max_images: int = 6) -> list[dict[str, Any]]:
    kf_dir = work_dir / "keyframes"
    if not kf_dir.exists():
        return []
    files = sorted(kf_dir.glob("*.jpg"))
    if not files:
        return []
    if len(files) > max_images:
        step = len(files) / float(max_images)
        files = [files[int(i * step)] for i in range(max_images)]

    parts: list[dict[str, Any]] = []
    for f in files:
        raw = f.read_bytes()
        parts.append(
            {
                "inlineData": {
                    "mimeType": "image/jpeg",
                    "data": base64.b64encode(raw).decode("ascii"),
                }
            }
        )
    return parts


async def translate_transcript_with_gemini(
    transcript: dict[str, Any],
    work_dir: Path,
    voice: str = "my-MM-NilarNeural",
    model: str | None = None,
    api_key: str | None = None,
    include_keyframes: bool = True,
    custom_instructions: str = "",
    batch_size: int = 40,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Translate Stage 1 transcript.json into Stage 2 recap_script.json via Gemini API."""
    resolved_key = (api_key or "").strip() or GEMINI_API_KEY
    if not resolved_key:
        raise ValueError(
            "No Gemini API key configured. Set GEMINI_API_KEY in .env or enter one in the Stage 2 panel, "
            "or use the Copy Prompt fallback."
        )

    resolved_model = (model or "").strip() or GEMINI_MODEL
    style_md, _ = load_skill_references()
    system_instruction = _build_system_instruction(style_md, custom_instructions)

    source_segments = transcript.get("segments", [])
    detected_lang = str(transcript.get("detected_language") or "unknown")
    duration = float(transcript.get("duration") or 0.0)

    if not source_segments:
        # Handle silent/music-only videos cleanly by creating a visual-beat placeholder prompt
        source_segments = [
            {
                "id": 1,
                "start": 0.0,
                "end": max(2.0, round(duration, 2)),
                "text": "[Silent or non-dialogue video scene — narrate based on keyframes]",
                "visual_note": "Describe visual events naturally in Burmese recap style.",
            }
        ]

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{resolved_model}:generateContent"
    keyframe_parts = _load_keyframe_parts(work_dir) if include_keyframes else []

    all_translated: list[dict[str, Any]] = []
    total_batches = (len(source_segments) + batch_size - 1) // batch_size

    async with httpx.AsyncClient(timeout=180.0) as client:
        for batch_idx in range(total_batches):
            chunk = source_segments[batch_idx * batch_size : (batch_idx + 1) * batch_size]
            if log_cb:
                log_cb(
                    f"[Stage 2] Translating batch {batch_idx + 1}/{total_batches} "
                    f"({len(chunk)} segments) with {resolved_model}..."
                )

            context_tail = all_translated[-3:] if all_translated else []
            user_text = (
                f"Video metadata: duration={duration}s, detected_language={detected_lang}, "
                f"batch={batch_idx + 1}/{total_batches}.\n"
            )
            if context_tail:
                user_text += (
                    "Previous translated segments (keep character names & story tone consistent):\n"
                    f"{json.dumps(context_tail, ensure_ascii=False, indent=2)}\n\n"
                )
            elif batch_idx == 0:
                user_text += "This is the opening batch — craft an engaging hook for the opening beat.\n\n"

            user_text += (
                "Translate and adapt the following source segments into natural Burmese recap narration:\n"
                f"{json.dumps(chunk, ensure_ascii=False, indent=2)}"
            )

            parts: list[dict[str, Any]] = [{"text": user_text}]
            if batch_idx == 0 and keyframe_parts:
                parts.append(
                    {
                        "text": (
                            "Below are sampled visual keyframes from the video for context "
                            "(character appearance, setting, silent action):"
                        )
                    }
                )
                parts.extend(keyframe_parts)

            payload = {
                "systemInstruction": {"parts": [{"text": system_instruction}]},
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "temperature": 0.4,
                    "responseMimeType": "application/json",
                },
            }

            resp = await client.post(url, params={"key": resolved_key}, json=payload)
            if resp.status_code >= 400:
                detail = resp.text[:500]
                raise RuntimeError(f"Gemini API error ({resp.status_code}): {detail}")

            body = resp.json()
            candidates = body.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"Gemini API returned no candidates: {json.dumps(body)[:400]}")

            content_parts = candidates[0].get("content", {}).get("parts", [])
            raw_text = "".join(str(p.get("text", "")) for p in content_parts)
            parsed = _extract_json_payload(raw_text)
            batch_segments = parsed.get("segments") if isinstance(parsed, dict) else parsed
            if not isinstance(batch_segments, list) or not batch_segments:
                raise RuntimeError(f"Gemini batch {batch_idx + 1} returned invalid segments payload.")
            all_translated.extend(batch_segments)

    script_raw = {
        "video_path": transcript.get("video_path", ""),
        "source_language": detected_lang,
        "target_language": "my",
        "voice": voice,
        "segments": all_translated,
    }
    normalized, warnings = validate_and_normalize_script(
        script_raw, default_video_path=str(transcript.get("video_path", ""))
    )
    if log_cb:
        log_cb(
            f"[Stage 2] Translation complete: {len(normalized['segments'])} Burmese segments generated."
        )
        for w in warnings:
            log_cb(f"[Stage 2][WARN] {w}")
    return normalized, warnings
