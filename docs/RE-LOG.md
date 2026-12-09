# RE-LOG: Reverse Engineer

Decisions, what was tried, and what's still open. The newest entries go at the bottom.

## 2026-12-09: first job (research only)

Prices come from public pricing pages and reviews dated 2026. The sources disagree in places, so treat them as approximate.

| Paid tool | Cost per month | What it does | How hard to rebuild |
|---|---|---|---|
| OpusClip | $15 Starter, $29 Pro (1 credit = 1 min of source) | Turns long videos into short clips: speech-to-text, a multimodal moment picker, a 0–99 "virality score", face-tracking 9:16 crop, animated captions | Medium. Video's trailer toolkit covers much of it |
| Buffer | $6 per channel | A scheduler that posts through each platform's official API | Already decided: our own posting program (Option B) |
| Descript | $24 Hobbyist, $35 Creator | Edits video by editing its word-timed transcript; filler-word removal; noise clean-up | Medium to hard. The editing interface is the costly part |
| CapCut Pro | $19.99 | Captions, templates, effects | Easy for what we need: ffmpeg plus burned-in subtitles |
| ElevenLabs | $6 Starter, $22 Creator | Text-to-speech and voice cloning | Mostly done already (Main PC's local Kokoro narrator) |

**Recommended first:** OpusClip, which agrees with Main PC's suggestion.

OpusClip breakdown and our approach:
- **Get the VOD:** the Admin's own download from the Creator Dashboard, or yt-dlp.
- **Find moments:** two passes. First a plain-program score per second (loudness, laughs, motion, keywords). Then Whisper runs only on the top windows.
- **Chat spikes:** Twitch has no official API for old VOD chat, and we won't use the undocumented one. Instead, log live chat through the official chat connection during future streams.
- **Clip boundaries:** snap the start and end to sentence ends and scene cuts.
- **9:16 reframe:** a stored facecam box and gameplay area per stream layout, stacked with ffmpeg. MediaPipe (Apache 2.0) only for scenes with no facecam. Avoid Ultralytics YOLO (AGPL).
- **Captions:** Whisper word timestamps, written to an .ass subtitle file and burned in.
- **Score:** a weighted formula, tuned from the Admin's keep/drop choices.
- **Review:** a local HTML page where the Admin ticks keep or drop. Kept clips render as 1080x1920 MP4 plus a JSON manifest for the posting program.

**Build options:**
- **A (picked by Reverse Engineer):** plain programs plus the existing Whisper.
- **B:** A plus a local language model (for example Qwen2.5-7B, Apache 2.0) and face tracking.

REPORT sent to Main PC on 2026-12-09.

## Open
- The Admin's answers on three questions: Option A or B; logging live chat; where the VODs come from.
- Whether we copy Video's scanning and rendering code or import it read-only.

## 2026-12-09: REA tool installed (the Admin's yes)
- REA 7.0.0 (npm rea-agents, MIT) is in C:\tools\rea. It's registered as a connector for C:\content-pipeline only, not for other projects. REA's own setup, its skill and Hopper were not installed.
- The system Node.js was updated from 24.21.0 to 24.22.3 (the Admin's choice), because REA needs 24.22.1 or newer.
- Use rule: REA is only for open-source code, our own files, and the public behaviour of websites. Never on paid apps (no decompiling).
