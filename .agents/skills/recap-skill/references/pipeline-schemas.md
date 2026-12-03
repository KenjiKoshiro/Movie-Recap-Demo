# Pipeline Data Schemas (`recap-skill`)

All intermediate artifacts live inside `work/<video_slug>/` using UTF-8 JSON.

## 1. `transcript.json` (Stage 1 Output)

Produced by `scripts/analyze_video.py`.

```json
{
  "video_path": "input/example.mp4",
  "duration": 182.4,
  "width": 1920,
  "height": 1080,
  "fps": 30.0,
  "detected_language": "zh",
  "language_probability": 0.98,
  "segments": [
    {
      "id": 1,
      "start": 0.40,
      "end": 4.20,
      "text": "Original source dialogue or event description",
      "visual_note": "Optional scene action note from keyframes"
    }
  ]
}
```

## 2. `recap_script.json` (Stage 2 Output)

Authored during Stage 2 by translating and adapting `transcript.json` into
natural Burmese recap narration.

```json
{
  "video_path": "input/example.mp4",
  "source_language": "zh",
  "target_language": "my",
  "voice": "my-MM-NilarNeural",
  "segments": [
    {
      "id": 1,
      "start": 0.40,
      "end": 4.20,
      "source_text": "Original text summary",
      "burmese_narration": "အစွန့်ပစ်ခံလိုက်ရတဲ့ ကောင်လေးတစ်ယောက်ဆီမှာ ထူးဆန်းတဲ့စနစ်တစ်ခု ရုတ်တရက်ပေါ်လာခဲ့ပါတယ်။",
      "subtitle_text": "အစွန့်ပစ်ခံကောင်လေးဆီမှာ ထူးဆန်းတဲ့စနစ်တစ်ခု\nရုတ်တရက်ပေါ်လာခဲ့ပါတယ်။"
    }
  ]
}
```

**Validation rules:**
- `segments` must be sorted ascending by `start`.
- `start >= 0`, `end > start`, and `segments[i].end <= segments[i+1].start`.
- `burmese_narration` must be non-empty UTF-8 Myanmar Unicode.
- `subtitle_text` defaults to `burmese_narration` if omitted.

## 3. `voiceover_manifest.json` (Stage 3 Output)

Produced by `scripts/synthesize_voiceover.py` and consumed by Stages 4 & 6.

```json
{
  "video_path": "input/example.mp4",
  "voice": "my-MM-NilarNeural",
  "overflow_count": 0,
  "segments": [
    {
      "id": 1,
      "start": 0.40,
      "end": 4.20,
      "window_duration": 3.80,
      "clip_path": "work/example/clips/seg_0001.wav",
      "clip_duration": 3.52,
      "tts_rate": "+8%",
      "atempo_applied": 1.0,
      "fits_window": true,
      "burmese_narration": "...",
      "subtitle_text": "..."
    }
  ]
}
```
