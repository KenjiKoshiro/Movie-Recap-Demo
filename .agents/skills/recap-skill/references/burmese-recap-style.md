# Burmese Recap Style Guide (`recap-skill`)

This reference defines the narration style, phrasing conventions, and subtitle
formatting for Myanmar-language video recaps (modeled on popular Burmese
movie, survival, and short-drama recap channels such as `#Recapmyanmar` and
`#recapbyhann`).

## 1. Narrative Voice & Tone

- **Perspective:** Engaging third-person storyteller narrating events as they
  unfold on screen (not robotic subtitle reading).
- **Natural Idiomatic Burmese:** Rewrite stiff literal translations into smooth
  spoken/narrated Myanmar phrasing. Use conversational storytelling endings
  (`...ခဲ့ပါတယ်`, `...လိုက်ပါတယ်`, `...သွားပါတော့တယ်`, `...ဖြစ်နေပါတယ်`,
  `...ပေါ့`) rather than overly formal literary prose unless the genre calls
  for it.
- **Opening Hook:** For the first segment (`0:00–0:08`), immediately anchor the
  viewer in the premise or conflict so the recap grabs attention right away.
- **Chronological Flow:** Use crisp Burmese transition cues that mirror scene
  cuts (`အဲဒီနောက်မှာတော့`, `ဒါပေမဲ့`, `မထင်မှတ်ဘဲ`, `တစ်ဖက်မှာတော့`,
  `အဲဒီအချိန်မှာပဲ`).
- **Character Consistency:** Keep character nicknames or roles consistent
  across the entire video (e.g., `ကောင်လေး`, `မင်းသား`, `သူဌေး`, `သူမ`)
  instead of switching labels mid-recap.

## 2. Pacing & Timing Budget

Because Burmese voiceover must stay strictly inside each source timestamp
window `[start, end]`:

| Window Duration | Target Burmese Word/Clause Length | Guidelines |
| :--- | :--- | :--- |
| `< 2.0s` | 1 short punchy phrase (4–8 syllables) | Capture only the key reaction or beat. |
| `2.0s – 5.0s` | 1 concise sentence (10–20 syllables) | Summarize the main action + emotion. |
| `5.0s – 10.0s` | 1–2 brisk sentences (20–40 syllables) | Explain cause and effect clearly. |
| `> 10.0s` | Split into aligned sub-beats | Break along visual cuts or pauses so captions stay dynamic. |

- **Never cram literal dialogue:** If two characters exchange 4 rapid lines in 3
  seconds, summarize the exchange cleanly in 1 natural Burmese narrator line
  that fits inside those 3 seconds.

## 3. Myanmar Unicode & Subtitle Rules

- **Encoding:** Strictly **UTF-8 Myanmar Unicode** (`U+1000`–`U+109F`). Never
  output Zawgyi encoding.
- **Font Selection (Windows priority):**
  1. `Pyidaungsu` (if installed)
  2. `Noto Sans Myanmar` (if installed)
  3. `Myanmar Text` (`C:\Windows\Fonts\mmrtext.ttf`, built into Windows)
- **Lower-Third Readability:**
  - Keep captions to **1–2 short lines** per beat so they never cover faces or
    key action.
  - Place in the lower third (`Alignment=2`, `MarginV` ~6–8% of video height).
  - Use white bold text (`&H00FFFFFF`) with a crisp black outline and subtle
    semi-transparent dark backing box so text stays legible over both bright
    footage and blurred original subtitles.
- **Coexistence with Blurred Source Subtitles:**
  - When both **Blur Existing Subtitles = Yes** and **Add Burmese Subtitles =
    Yes**, position the Burmese captions cleanly in the lower third right over
    or slightly aligned with the blurred band so the frame looks intentional
    and uncluttered.
