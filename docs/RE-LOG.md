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

## 2026-12-10: scope change to a web app; prototype 1 built
- The Admin's Notion board "Scope" now defines the project: a hosted web app for a team serving clients. Roles are manager, editor and artist. It covers a media library with versions, a draft editor with a settings box per platform, review snapshots, approval and re-approval, comments, a calendar and save-to-phone. The Admin is a registered business, so platform app reviews (Meta, LinkedIn) are possible later.
- Decided (the Admin's yes): web interface; Python (Flask) with plain pages; SQLite plus a media folder; build on this PC first, then move to the Admin's server.
- The spreadsheet/folder plan from 2026-12-09 is replaced, and openpyxl was removed.
- **Prototype 1** (webapp/) is a clickable thin slice: sign-in, invite links, roles, clients, a library (horizontal/vertical tabs, RAW → v1…, green outline while in production, the board's sorting rule), drafts with platform boxes, review snapshots, approve or request changes, re-approval after any edit, internal comments, simulated publishing (managers only) and a save-to-phone page.
- Files are stored under their SHA-256 hash and never overwritten. Times are entered and shown in Oslo time and stored in UTC.
- **Not built yet:** real platform posting (YouTube first; needs a Google Cloud project from the Admin), automatic posting at the scheduled time, timeline marks, the "what changed" view, transcription, the calendar grid, rights/embargo, campaigns and email notifications.
- **Test:** tests/test_flow.py runs the whole workflow, including the permission checks, CSRF, re-approval and Oslo-to-UTC time. It passes. I also clicked through the library and the draft form in a browser.
- **Run it:** `.venv\Scripts\python -m webapp`, then open http://127.0.0.1:8080. The first login is in instance\first-login.txt; the instance folder is never committed.
- **Open questions:** Publishing (who publishes, and automatic at the set time?); rights/embargo; whether the two library cards are one library or two; notifications; campaigns; whether the Admin's server is the Oak World server.

## 2026-12-11: sign-in switched off for prototyping (the Admin's request)
- The prototype now starts in test mode: there is no sign-in screen. Every visitor acts as the first manager. An "Acting as" menu in the header switches to any other active user, to try the editor's or the artist's side.
- The sign-in code is kept. `python -m webapp --require-login` turns it back on. The automatic tests run with sign-in on, plus one test for the test mode.
- **Must be switched back on before real clients or real files go in.** While it is off, anyone who can open the link has full manager rights. Today that is only the Admin's own Tailscale devices.
- The same day, also: clients and Team moved to a left sidebar; one-button upload; the Prototype 1 / Prototype 2 pill; Prototype 2 (the fork's spec prototype) is hosted at :8443.

## 2026-12-11: Prototype 3 (combined), for the Admin to compare
- The Admin asked for Prototype 2 to be reviewed by two subagents, then for both prototypes to be combined into a Prototype 3.
- The reviews found:
  - Prototype 1 is better at video work: shapes, versions, revision marks, per-platform settings and save-to-phone.
  - Prototype 2 is better at running the agency: a home dashboard, campaigns, notifications, a history log, rights checks and version compare.
  - Prototype 2 has some bugs. Among them: opening the publishing packet changes data, media links expire after 5 minutes, and old "unsent" versions pile up.
- Prototype 3 is in `prototype3/`, with its own data in `prototype3/instance`. It starts from Prototype 1 and adds, written fresh:
  - Home: needs your attention, waiting for the artist, coming up this week, client cards and latest activity.
  - Campaigns.
  - Schedule as a List or a month Calendar, with a campaign filter.
  - The notification bell.
  - An Activity log, written in sentences.
  - Rights on each video (Not checked / OK to use / Don't use, plus a "not before" date). Publishing is blocked until the rights are OK.
  - "What changed" on a post, with crossed-out and highlighted words.
  - The artist gets a simple "To review / All posts" menu.
- Menu:
  - Home
  - Clients: each client opens Library, Schedule and Campaigns
  - + Add client
  - Agency: Team, Activity
  - Top bar: "+ Post", the bell and "Acting as".
- Left out on purpose:
  - Tasks, publishing packets and held handoffs (heavy for little value now).
  - Per-client team memberships with an approver tick (a bigger data change; worth doing before real clients).
- Demo data: `python -m prototype3.demo`. Shared at https://mika-pc.tailc872f1.ts.net:10000 (tailnet only).

## 2026-12-11: Prototype 3.1, a new look for Prototype 3
- Built by the fork chat. Same pages, buttons and logic as Prototype 3; only the look is new. Its own folder `prototype3_1/`, port 8110, demo data with `python -m prototype3_1.demo`.
- Style: the shadcn/ui look redone in plain CSS (no React, nothing installed), Inter font, Lucide icons, light and dark mode.
- Desktop: a left menu that can fold; top bar with + Post, bell, light/dark and "Acting as"; the P1 / P2 / P3 / 3.1 switch at the bottom of the menu.
- Phone: a bottom tab bar, the menu slides in from the left, the calendar becomes a day list, and the artist gets fixed Approve / Request changes buttons.
- The ten design repos the Admin linked were checked by subagents first: no malware and no hidden instructions found. Licences are in THIRD-PARTY.md.
- Its own sign-in cookie (`p31_session`), so switching between prototypes on one address does not mix up who you are acting as.
- Not fixed yet, on purpose: the security problems found in the Prototype 3 review (editors see every client, uploaded HTML runs in the browser, a manager can approve for the artist).

## 2026-12-18: All prototypes on one website, ready for the server
- This chat is now called Content Engineer. Older entries that say Reverse Engineer mean the same chat.
- The Admin decided that a separate chat on the server hosts the website. This chat builds, tests and pushes.
- New folder `website/`: one program that runs all four prototypes under `/prototype1`, `/prototype2`, `/prototype3` and `/prototype3.1` (the Admin's idea). The front page opens 3.1. Start it with `python -m website`.
- The switch buttons now point to those pages, so they work on any address. They only work in the combined website, not when a prototype is started alone.
- `python -m website.autoupdate` checks GitHub once a minute and restarts the website when something new loads correctly. Tested in a throwaway copy: a good update, a broken one, and the fix after it.
- Prototype 2 (`spec-prototype/`) is now in the repo, without its test data.
- The demo scripts no longer assume Windows.
- Server guide: `docs/SERVER-SETUP.md`. Nothing new was installed, and there are no new libraries.
- The four separate prototype switches are replaced by one shared bar at the top left of every page (`website/selector.html`). The website adds it, so the prototypes hold no switch code of their own.

## 2026-12-18: New goal and profiles in Prototype 3.1
- New scope from the Admin: a program people can download that runs everything itself. Until then everything is built and tested on the website on the server, in Prototype 3.1 only. No manager roles and no approval step for posting.
- First goal: scheduled posting of a short clip to YouTube. Order: profiles, connect YouTube, post now, post on a schedule with an online clock check. The Admin tests each step before the next.
- Step 1 built: `prototype3_1/profiles.py`. Each profile has its own database and video folder, so there is no shared data to mix up. Logging out ends the login on the server too. Wrong passwords are limited.
- The website now stops uploaded files from running as web pages. All prototypes share one address, so such a file could otherwise act as the person logged in to 3.1.
- Prototypes 1 to 3 and the selector are switched off on the website (`--old-prototypes` turns them on). The fork's review showed why: they have no login, and a weak spot there could reach the person logged in to 3.1. The known spot, names in the 'Remove access' question, is fixed too.
- 3.1 no longer reads uploads from people who are not logged in.
- The old roles and demo data in 3.1 are still there, but the website does not use them.
- Step 2 built: Connect YouTube on the new Settings page (`prototype3_1/youtube.py`), plus change password and log out other devices. The person signs in at Google; the website asks only to upload videos and to see the channel. No new libraries. Tested with a pretend Google; the first real connection is the Admin's test.
- The Google key and the YouTube connections are in `.content-pipeline` in the home folder, outside the project.
- Google project "YouTube API Test": the app is in test mode with one test user, so a connection ends after 7 days. Publishing is blocked until Google's Branding page is complete.

## 2026-12-19: Saved YouTube connections are encrypted
- The Admin said yes to the `cryptography` library. `prototype3_1/locked.py` encrypts each saved connection; the key is made by itself on first use, in `.content-pipeline/saved-connections.key`.
- On Windows the key is also locked to the Windows account that runs the website, so copied files do not open elsewhere. Programs running as that same account can still open them: the website has to, to post on a schedule.
- On Linux the key is guarded only by file permissions. Whoever has both the key and the `youtube` folder can open the connections.
- The Admin asked for their profile to be selectable for everyone while access is closed. Settings has a switch, "Log in without a password", off by default. It puts that profile on the login page as a button. Switch it off before anyone else gets access to the website.
- The Admin connected YouTube on the main PC for the first time, and it works.
- The first real clip (4K HEVC, 60 fps, 324 MB) uploaded fine but the browser could not show it, so the library kept "loading". `prototype3_1/previews.py` now makes a picture and a light copy (720p H.264) with FFmpeg in the background. The original is untouched and is what gets posted. Older videos get theirs the first time they are opened.
- The server's website is at https://content.arcadesandwich.com, through a Cloudflare tunnel and behind one shared password. Cloudflare refuses requests over 100 MB on its smaller plans, so a 324 MB clip could not get through. Uploads now go in pieces of 8 MB (`prototype3_1/pieces.py`), and a lost piece is sent again.
- Step 3 built: "Post to YouTube now" on a post's page (`prototype3_1/posting.py`). It sends the original file, always as a private video. The Privacy choice and the publish time on the post are not used yet.
- No double posts: YouTube gives each upload its own address, which can make one video at most. It is saved (encrypted) before the first piece goes out. After a lost connection or a restart the website asks YouTube how far it got and goes on from there. If YouTube no longer knows the address after the last piece was sent, the page says it is not sure, and only the person can choose to post again.
- With profiles, nobody has to approve a post, and "Rights not checked" no longer blocks posting. "Don't use" and the "not before" date still do.
- Tested with a pretend YouTube only. The first real upload is the Admin's to start.
- The website on the main PC stops when the desktop app stops it. The Tailscale address then gives error 502, although Tailscale itself is fine.
- The Admin said yes to starting the website on the main PC at login: the Windows task "Content pipeline website" runs `website/background.py`. The site no longer depends on the desktop app. It does not update by itself; stop and start the task after a change.

## 2026-12-19: Prototype 3.2, posting on a schedule
- The Admin's first real upload to YouTube worked (private, 324 MB in about 4 minutes).
- 3.2 is the next version of 3.1, in the same folder, with the same profiles and the same web address (`/prototype3.1`, the one registered at Google). `/prototype3.2` leads there too. The last version of 3.1 is commit 0bc56f4.
- Schedule on YouTube: the video goes up right away as private, with the time at which YouTube itself makes it public. It goes out even if the website is off or the 7-day Google connection has ended.
- `prototype3_1/clock.py` asks four time servers (Google, Cloudflare, Windows, pool.ntp.org) and two websites for the time, and believes what most agree on. It decides when a schedule is set and again just before the video is complete, because YouTube publishes at once when the time is already past. Without online clocks nothing is scheduled. The main PC's clock was 4.6 seconds slow.
- The website looks after posts by itself (`posting.keep_going`): it goes on with a cut-off upload after a restart, keeps trying a scheduled one when the connection was lost, and asks YouTube after the publish time whether the video is public. The result is in Notifications. "Post now" is never sent later by itself.
- Changing or cancelling a scheduled video is done in YouTube Studio. Doing it here needs a wider Google permission.
- Privacy now works for Post now (private, unlisted, public). YouTube's documentation says videos from unverified projects are no longer kept private.
- New on a post: "Shows realistic things made or changed with AI", which YouTube wants to know.
- Also: no more approval and artist wording for profiles, Remove from the library, empty files are refused, and the known error 500 pages are fixed.
- Tested with a pretend YouTube. The first real scheduled post is the Admin's to start.
