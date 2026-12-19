# Putting the prototypes on the server

For the chat that looks after the server. The Admin is not a programmer, so please explain things to them in plain English.

## How it works
- The website is one program on one port (8080). It runs Prototype 3.1.

| Page | What it is |
|---|---|
| `/` | Opens 3.1 |
| `/prototype3.1/` | Prototype 3.1, the one we work on |

- The Content Engineer chat builds and tests on the Admin's PC, then pushes to the `main` branch on GitHub.
- `python -m website.autoupdate` runs the website on the server and looks at GitHub once a minute. When there is something new, it downloads it, checks that it loads, and restarts the website. The Admin then refreshes the page.

## Keep it private
**Prototype 3.1 has profiles:** people make their own name and password, and only see their own things. But anyone who can open the site can make a profile, and can use any profile that has "Log in without a password" switched on in Settings, including its YouTube channel. Do not put it on an open web address.
- **Suggested: Tailscale.** It works from anywhere on the Admin's own devices. Use `tailscale serve`, never `tailscale funnel`.
- **If the Admin wants a normal public address:** put a password in front of the whole site (in Caddy, nginx or Cloudflare Access) before it goes live.
- Prototypes 1 to 3 are switched off, because they have no login. Do not add `--old-prototypes` to the start command without asking the Admin: on the same address, they could be used to act as someone who is logged in to 3.1.
- No real client files yet. This is for testing only.

## Before you start
- Check what else runs on the server. Use a separate folder and a free port, and leave everything else alone.
- Ask the Admin before you install anything.
- You need Git, Python 3.12 or newer, and FFmpeg (the `ffmpeg` and `ffprobe` programs). Without FFmpeg the app cannot tell vertical videos from horizontal ones. It also makes a small copy of each video for watching; without it, many phone videos do not show in the browser.
- If FFmpeg is not on the PATH, set both `FFMPEG_DIR` (its folder) and `FFPROBE` (the full path to ffprobe).

## Set it up
Linux:
```
git clone https://github.com/ArcadeSandwich/content-production-pipeline.git
cd content-production-pipeline
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m website --check
```
On Windows, use `py -3.12 -m venv .venv` and `.venv\Scripts\python.exe` instead.

The last command should print "The website loads."

If the GitHub project is private by then, the server needs its own read-only deploy key. The Admin adds it on GitHub.

## Run it
```
.venv/bin/python -m website.autoupdate --port 8080
```
It must start by itself when the server restarts.

**Linux (systemd)**, in `/etc/systemd/system/content-pipeline.service`. Change the user and the folder:
```
[Unit]
Description=Content pipeline prototypes
After=network-online.target
Wants=network-online.target

[Service]
User=CHANGE-ME
WorkingDirectory=/CHANGE/ME/content-production-pipeline
ExecStart=/CHANGE/ME/content-production-pipeline/.venv/bin/python -m website.autoupdate --port 8080
Restart=always

[Install]
WantedBy=multi-user.target
```
Then: `sudo systemctl enable --now content-pipeline`. Read its messages with `journalctl -u content-pipeline`.

**Windows:** make a Task Scheduler task that runs at startup, with `.venv\Scripts\python.exe` as the program, `-m website.autoupdate --port 8080` as the arguments, and the project folder as "Start in".

To run it on a PC that should not update by itself, use `.venv\Scripts\pythonw.exe` with `-m website.background --port 8080` and the trigger "At log on". It has no window, starts the website again if it stops, and writes its messages to `.content-pipeline\website.log` in the home folder.

## Put an address on it
The website only listens on the server itself (127.0.0.1), so something has to pass visitors on to it.
- **Tailscale:** `tailscale serve --bg 8080`. First run `tailscale serve status`: if the server already shares something at that address, add `--https=8443` (or another free port) instead of replacing it.
- **Caddy or nginx:** pass the whole site to `127.0.0.1:8080`, at the front of its own address, not under a subfolder. Pass on the `X-Forwarded-Proto` and `X-Forwarded-Host` headers, so invite links get the right address. The page sends videos in pieces of 8 MB, so requests of up to 10 MB must be allowed (nginx: `client_max_body_size 10m;`). Cloudflare's normal limit is enough.

## The data
Uploads, databases and secret keys stay on the server in the folders below. Git ignores them, and updates do not touch them. Never commit them, and back them up if the test data matters.
- `instance/` (Prototype 1)
- `spec-prototype/instance/`
- `prototype3/instance/`
- `prototype3_1/instance/`: `accounts.db` is the list of profiles, and `profiles/` has one folder per profile. `app.db` there is old test data from before profiles.

The YouTube connections are outside the project, in the folder `.content-pipeline` in the home folder of the user that runs the website. See below.

## YouTube
Connecting YouTube only works after these steps. Until then the Settings page says the Google key is missing, and everything else works.
1. The server's https address must be registered at Google. Tell the Admin the exact address: `https://YOUR-ADDRESS/prototype3.1/youtube/callback`. The Admin or the Content Engineer chat adds it to the key "Content pipeline website" in Google Cloud. The Admin then downloads the key file again, because it lists the registered addresses.
2. The Admin puts that file on the server as `~/.content-pipeline/google-client.json`, in the home folder of the user that runs the website. It is a secret: never paste it in a chat, commit it or print it. On Linux: `chmod 700 ~/.content-pipeline` and `chmod 600 ~/.content-pipeline/google-client.json`.
3. The same folder gets a `youtube` folder with one file per connected profile. They are encrypted with the key in `saved-connections.key`, which the website makes by itself in `~/.content-pipeline`. Together, the key and those files can be used to post to the channels, so keep the whole folder as private as passwords, and never put both in the same backup.
4. If that key is lost or stops working, people just connect YouTube again. Delete a broken `saved-connections.key` first. On Windows it only works for the Windows account that made it, so always run the website as the same account.

## Good to know
- The login counts wrong passwords per visitor address, so the proxy must pass on `X-Forwarded-For`.
- Do not edit the code on the server. Changed files block the updates. Ask the Content Engineer chat for changes.
- If a new version does not load, the old one keeps running and the reason is in the log. If the log says a library is missing (`ModuleNotFoundError`), run `.venv/bin/python -m pip install -r requirements.txt` and restart the service.
- An update restarts the website, which takes a few seconds and breaks off any upload in progress.
- A change to `website/autoupdate.py` itself only counts after you restart the service.
- It runs on Flask's built-in test server. That is fine for a few people testing in private. It must be replaced before real clients use it.

## Check that it works
1. Open the address. The login page of Prototype 3.1 should appear.
2. Make a profile, log out and log in again. The log should not say "Login without X-Forwarded-For".
3. Upload a short vertical video in 3.1. It should land under Vertical.
4. Ask the Content Engineer chat to push a small change, and see it appear within about two minutes.
