# Putting the prototypes on the server

For the chat that looks after the server. The Admin is not a programmer, so please explain things to them in plain English.

## How it works
- All four prototypes run as one website, one program and one port (8080).

| Page | What it is |
|---|---|
| `/` | Opens 3.1 |
| `/prototype3.1/` | Prototype 3.1, the newest |
| `/prototype3/` | Prototype 3 |
| `/prototype2/` | Prototype 2 |
| `/prototype1/` | Prototype 1 |

- The Content Engineer chat builds and tests on the Admin's PC, then pushes to the `main` branch on GitHub.
- `python -m website.autoupdate` runs the website on the server and looks at GitHub once a minute. When there is something new, it downloads it, checks that it loads, and restarts the website. The Admin then refreshes the page.

## Keep it private
**Sign-in is switched off.** Anyone who can open the site is the manager and can upload files. Do not put it on an open web address.
- **Suggested: Tailscale.** It works from anywhere on the Admin's own devices. Use `tailscale serve`, never `tailscale funnel`.
- **If the Admin wants a normal public address:** put a password in front of the whole site (in Caddy, nginx or Cloudflare Access) before it goes live.
- `--require-login` turns on the prototypes' own sign-in screens. They do not limit password guessing yet, so they are not enough on a public address.
- No real client files yet. This is for testing only.

## Before you start
- Check what else runs on the server. Use a separate folder and a free port, and leave everything else alone.
- Ask the Admin before you install anything.
- You need Git, Python 3.12 or newer, and FFmpeg (the `ffmpeg` and `ffprobe` programs). Without FFmpeg the app cannot tell vertical videos from horizontal ones.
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

## Demo posts (once, before the first start)
```
.venv/bin/python -m prototype3.demo
.venv/bin/python -m prototype3_1.demo
```
These fill Prototypes 3 and 3.1 with test videos and posts. They do nothing if there are posts already. Prototypes 1 and 2 start without posts.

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

## Put an address on it
The website only listens on the server itself (127.0.0.1), so something has to pass visitors on to it.
- **Tailscale:** `tailscale serve --bg 8080`. First run `tailscale serve status`: if the server already shares something at that address, add `--https=8443` (or another free port) instead of replacing it.
- **Caddy or nginx:** pass the whole site to `127.0.0.1:8080`, at the front of its own address, not under a subfolder. Pass on the `X-Forwarded-Proto` and `X-Forwarded-Host` headers, so invite links get the right address. Allow large uploads (nginx: `client_max_body_size 8g;` and `proxy_request_buffering off;`).

## The data
Uploads, databases and secret keys stay on the server in the four folders below. Git ignores them, and updates do not touch them. Never commit them, and back them up if the test data matters.
- `instance/` (Prototype 1)
- `spec-prototype/instance/`
- `prototype3/instance/`
- `prototype3_1/instance/`

## Good to know
- Do not edit the code on the server. Changed files block the updates. Ask the Content Engineer chat for changes.
- If a new version does not load, the old one keeps running and the reason is in the log.
- An update restarts the website, which takes a few seconds and breaks off any upload in progress.
- A change to `website/autoupdate.py` itself only counts after you restart the service.
- It runs on Flask's built-in test server. That is fine for a few people testing in private. It must be replaced before real clients use it.

## Check that it works
1. Open the address. Prototype 3.1 should appear.
2. Press each of the prototype buttons.
3. Upload a short vertical video in 3.1. It should land under Vertical.
4. Ask the Content Engineer chat to push a small change, and see it appear within about two minutes.
