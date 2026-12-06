# Series Playbook: "What if you were born as..."

## Core Format (YouTube Shorts & Instagram Reels)
- **Aspect Ratio & Resolution:** `1080x1920` (9:16), `30 fps`, H.264 (`yuv420p`), `<= 55 seconds`.
- **Visual Style:** `growkaz-cutout-tales` 2D flat-vector cutout characters & layered mood sets (`dusk`, `night`, `day`, `gold`), optionally paired with 1 short `5s` `gemini-omni-1.2-flash` 9:16 atmospheric B-roll cutaway.
- **Voiceover:** `gemini-3.8-flash-tts` (`Kore` or persona-matched voice via `GEMINI_API_KEY`), with automatic `edge-tts` fallback if no key is configured.
- **Original Characters Only:** Always invent original names and costumes. Never depict copyrighted game, film, or TV characters.

## 5-Beat Story Arc (5 to 7 Sentences Total)
1. **0–3s Hook:** Open directly with *"What if you were born as..."* plus an atmospheric setting or silhouette, a year tag (`1855`, `110 AD`), and a bold title tag.
2. **Identity & Routine:** Introduce the original character name, outfit, daily job, and wake-up reality.
3. **The Reality Check:** Use a `stamp` (`NO DAYS OFF`, `ZERO RIGHTS`) or `qlist`/`card` (`DAILY PAY`, `SURVIVAL ODDS`) to show the harsh or surprising truth.
4. **Climax / Turning Point:** Use either a character `speech` bubble or a 5s `gemini-omni-1.2-flash` B-roll scene showing the era in motion, paired with a punchy `caption` or `bigword`.
5. **Twist & Takeaway:** Land on a surprising historical twist or reflective question that invites comments.

## 9:16 Safe Zones (`1080x1920`)
- Keep titles, tags, stamps, and speech bubbles inside:
  - `x`: `160` to `860` (avoiding right-side Like/Comment/Share buttons)
  - `y`: `260` to `1440` (avoiding top status bar and bottom caption/audio UI)
- Character feet stand at `y = 1520` (`scale = 1.45` to `1.58`), keeping heads around `y = 750–850` with clean sky/wall headroom above for bubbles, tags, and stamps.
- Always render `qc.png` first and inspect it with `read_file` before running `--mode full`.

## Daily Anti-Repetition Rule
1. Read `state/published_history.json` to see all past `slug`s and `title`s.
2. Pick the first unused topic from `config/topics_queue.json` (or generate a fresh unused historical role if fewer than 5 unused topics remain and append it to `config/topics_queue.json`).
3. Store every day's outputs inside `output/YYYY-MM-DD_<slug>/`.

## Instagram Caption & Viral Hashtag Formula
- **Line 1 (Scroll-Stopping Hook):** Punchy 1-line curiosity or shock fact with 1–2 emojis (no spoiler of the ending twist).
- **Line 2 (Story Context):** 1–2 short sentences teasing the character's struggle + surprising historical detail.
- **Line 3 (Comment Trigger CTA):** Direct question inviting viewers to debate or answer in comments (`"Would you survive...?"`, `"Yes or no?"`).
- **Hashtags (12–15 balanced tags):** Mix broad discovery (`#WhatIf #HistoryFacts #DidYouKnow #StoryTime #EducationalReels`) + era/niche tags (`#AncientHistory #RomanEmpire #UntoldHistory #MindBlown`) — avoid YouTube-specific `#shorts` inside Instagram captions.

