# Crosspost: scope and acceptance checks

Status: round 1 approved by the Admin on 2026-12-20 ("Yes, start round 1", passed on by Server 2).
This file is the only source for what gets built. New comments from the Admin become numbered items here.

## What it is
A program anyone can download and run on their own computer to post one clip to several platforms at once.

The Admin's words:
- 2026-12-09: "I want to create a tool within our program were creating that allows us to crosspost to all platforms of our choosing (using logins and API)."
- 2026-12-18: "we want a program you can download, and it self hosts everything necessary with as little to no setup as possible."
- 2026-12-20, passed on by Server 2: "the scope is what i said, the reason we got logins etc is for testing only. it wont be on a website, it wont require a login"

## Always true
- No account, login or profile of ours. People only sign in to the platforms they post to.
- No server of ours, and no data about the user sent to us.
- Official platform APIs only.
- Chats test in pretend mode only. Only the Admin connects real accounts or posts for real.
- No sign-ups, accepted terms, spending, installs or large downloads without the Admin's yes.
- No keys in the repository. Every library goes in THIRD-PARTY.md with its licence.

## Round 1: prototype 4.0
YouTube is the only real platform. It reuses the look of 3.2; a redesign is not part of this round. Python is still needed.

### A. Start and separation
- **A1.** One start file opens the program in the browser, straight on the main screen. There is no login, profile, client, role or approval page.
- **A2.** It listens on 127.0.0.1 only. Another device on the network cannot open it.
- **A3.** It has its own data folder and its own port. A full test run changes nothing in `prototype3_1/instance`, in `.content-pipeline` or on port 8080.
- **A4.** A second start opens the running program and does not start another copy.

### B. Crossposting
- **B1.** One screen: choose a clip, write a title and caption, tick platforms, press once.
- **B2.** Settings that only one platform has appear only when that platform is ticked.
- **B3.** Every platform shows its own progress and its own result.
- **B4.** With two pretend platforms ticked and one set to fail, the other still finishes. Trying again sends only to the one that failed.
- **B5.** All platforms, real and pretend, go through one platform interface. Adding a platform does not change the crosspost screen's code.
- **B6.** The original video file is never changed.

### C. No double posts
- **C1.** A double click, a page reload or two open tabs make one post per platform.
- **C2.** After a lost connection or a restart in the middle of an upload, the upload goes on and makes one video at most.
- **C3.** If it is unclear whether a video was made, the page says so, and the program does not send it again by itself.
- **C4.** "Post now" is never sent later by itself.

### D. YouTube
- **D1.** Connect uses Google's sign-in for desktop programs. Before testing it for real, the Admin creates a desktop-type key in the current Google app. Without that key, everything else still works in pretend mode.
- **D2.** Disconnect removes the saved connection from the computer and asks Google to end it.
- **D3.** Saved connections are encrypted on the disk.
- **D4.** Posting as private, unlisted and public works as chosen. The choice is shown before posting.
- **D5.** Scheduling works as in 3.2: the video goes up as private, and YouTube makes it public at the chosen time. The time is checked against several online clocks. Without them, or with less than 10 minutes left, nothing is scheduled.
  4.0 does not check afterwards whether the video went public. Once the time has passed, the post says that it was set to go public then, does not claim that it did, and links to the video on YouTube.
- **D6.** Before a schedule is confirmed, the page says that the video becomes public at that time, and that the computer may be off once the upload is finished.

### E. Privacy and safety
- **E1.** The program contacts only the platforms, their sign-in pages and the online clocks. Pages load nothing from outside. Pretend mode contacts no platform.
- **E2.** No log holds titles, captions, file names, web addresses, account names or keys. There is no log of page requests.
- **E3.** The post history stays on the computer.
- **E4.** One button, after one clear question, deletes the history, the connections and the program's copies of videos. The person's own original files and videos already posted stay. Unfinished uploads stop first.
- **E5.** Another website open in the same browser cannot post, change or read anything: every change needs the program's own form key, and requests with a wrong Host header are refused.

### F. Pretend mode
- **F1.** It is clearly labelled on every page and on every result.
- **F2.** It has at least two pretend platforms. Each can be set to succeed, fail, lose the connection or give an unclear answer.
- **F3.** It can never use a real connection, even if one is saved.

### Ready for the Admin when
1. Every check above has passed, with an automatic test where one is possible.
2. The reviewer has tried to break it, and real problems are fixed.
3. Content Engineer has gone through every check in the running program.
4. One page says what is new, how to test it and on which computer to open it.

D1 and real posting are marked "pretend only" until the Admin has tried them for real.

## Taken from 3.2
Keep, with their tests: `clock.py`, `locked.py`, `previews.py`, and the upload and no-double-post logic in `pieces.py`, `posting.py` and `youtube.py`.
Leave out: `profiles.py`, login and invite pages, clients, roles, reviews, approvals, comments, campaigns, the activity page, and the website's automatic update.

## Later rounds
- **Round 2, prototype 4.1:** Bluesky as the second platform, and scheduling for platforms that need the computer on, with missed times reported.
  Also the check with YouTube, after the chosen time, whether a scheduled video went public (3.2 has it).
- **Round 3, prototype 4.2:** one Windows download without Python, tested on a clean PC, with all licences included.
- **On the Admin's word:** Instagram, Facebook, Threads, TikTok, LinkedIn, Pinterest.

## Not in scope
Teams, roles, approvals, clients, campaigns, AI features, statistics, a phone app, hosting, unofficial ways of posting.

## The Admin decides
- Before testing YouTube for real: create the desktop-type key.
- Before round 3: which Google app downloaders use, what the licence lets them do, and whether to pay for a signing certificate if Windows warns about the download.
