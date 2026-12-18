"""End-to-end and acceptance tests for the P0 prototype.

Runs the spec's first-sprint path and acceptance tests against a throwaway database:
  python spec-prototype/test_flow.py
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as appmod  # noqa: E402

FF = appmod.ff_tool("ffmpeg")
RESULTS = []


def check(name, cond):
    RESULTS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)


def make_clip(path, color, w=1080, h=1920):
    subprocess.run([str(FF), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:d=2:r=25",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)


class User:
    def __init__(self, app, email, pw):
        self.c = app.test_client()
        self.login(email, pw)

    def login(self, email, pw):
        self._csrf()
        r = self.c.post("/login", data={"email": email, "password": pw, "csrf": "t"})
        assert r.status_code == 302, r.data
        self._csrf()

    def _csrf(self):
        with self.c.session_transaction() as s:
            s["csrf"] = "t"

    def get(self, url):
        return self.c.get(url)

    def post(self, url, data=None, **kw):
        d = dict(data or {})
        d["csrf"] = "t"
        r = self.c.post(url, data=d, **kw)
        self._csrf()
        return r


def media_links(html):
    return re.findall(r'(/media/[A-Za-z0-9_.\-]+)', html)


def main():
    keep = "--keep" in sys.argv   # leave the data in spec-prototype/instance-demo to click through
    tmp = Path(__file__).resolve().parent / "instance-demo-work" if keep else Path(tempfile.mkdtemp(prefix="acw-test-"))
    if keep:
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
    clips = tmp / "clips"
    clips.mkdir()
    make_clip(clips / "release_v1.mp4", "red")
    make_clip(clips / "release_v2.mp4", "blue")
    make_clip(clips / "release_v3.mp4", "green")
    make_clip(clips / "artistb.mp4", "yellow")
    app = appmod.create_app(tmp / "instance")
    app.config["TESTING"] = True
    pw = re.search(r"Password: (\S+)", (tmp / "instance" / "first-login.txt").read_text()).group(1)
    mgr = User(app, "manager@local", pw)
    A, B = 1, 2

    # ---- invites: artist (client approver) and editor in workspace A
    mgr.post(f"/w/{A}/team", {"action": "invite", "email": "artist@a.no", "role": "client", "can_approve": "on"})
    mgr.post(f"/w/{A}/team", {"action": "invite", "email": "editor@a.no", "role": "editor"})
    team = mgr.get(f"/w/{A}/team").data.decode()
    tokens = re.findall(r"/invite/([A-Za-z0-9_\-]+)", team)
    check("Manager can create invite links", len(tokens) == 2)
    users = {}
    names = {"editor@a.no": "Eddie Editor", "artist@a.no": "Ada Artist"}
    for tok in tokens:
        u = app.test_client()
        with u.session_transaction() as s:
            s["csrf"] = "t"
        inv_page = u.get(f"/invite/{tok}").data.decode()
        real_email = re.search(r"using <b>([^<]+)</b>", inv_page).group(1)
        u.post(f"/invite/{tok}", data={"name": names[real_email], "password": "longpassword1", "csrf": "t"})
        users[real_email] = User(app, real_email, "longpassword1")
    artist, editor = users["artist@a.no"], users["editor@a.no"]

    # ---- library: upload a clip, then a replacement as a new file version
    with open(clips / "release_v1.mp4", "rb") as f:
        r = editor.post(f"/w/{A}/library/upload", {"file": (f, "release.mp4"), "tags": "release"},
                        content_type="multipart/form-data")
    check("Editor can upload a clip", r.status_code == 200 and r.json["ok"])
    asset_id = int(re.search(r"/asset/(\d+)", r.json["url"]).group(1))
    with app.app_context():
        con = appmod.sqlite3.connect(app.config["DB"])
        av1 = con.execute("SELECT id, has_thumb, width, height FROM asset_versions WHERE asset_id = ?",
                          (asset_id,)).fetchone()
    check("Thumbnail and size were generated", av1[1] == 1 and av1[2] == 1080 and av1[3] == 1920)
    av1 = av1[0]

    # Manager clears the asset; editor cannot change clearance
    editor.post(f"/w/{A}/asset/{asset_id}", {"action": "clearance", "clearance": "cleared"})
    con = appmod.sqlite3.connect(app.config["DB"])
    check("Editor cannot change rights clearance",
          con.execute("SELECT clearance FROM assets WHERE id = ?", (asset_id,)).fetchone()[0] == "unreviewed")
    mgr.post(f"/w/{A}/asset/{asset_id}", {"action": "clearance", "clearance": "cleared"})

    # ---- campaign + post
    r = mgr.post(f"/w/{A}/campaigns", {"title": "Single release: Nordlys", "starts": "2026-12-15",
                                       "verified_facts": "Release date 2026-12-18 (label confirmed)"})
    cid = int(re.search(r"/campaign/(\d+)", r.headers["Location"]).group(1))
    r = editor.post(f"/w/{A}/post/new", {"title": "Release teaser IG", "channel": "Instagram", "campaign_id": cid})
    pid = int(re.search(r"/post/(\d+)", r.headers["Location"]).group(1))
    base_edit = {"title": "Release teaser IG", "channel": "Instagram", "account": "@ada", "campaign_id": cid,
                 "caption": "Ny singel ute fredag!", "media": [str(av1)], f"order_{av1}": "1",
                 "planned_publish": "2026-12-18T18:00", "review_deadline": "2026-12-16T12:00",
                 "internal_notes": "Label wants this out before 19:00"}
    editor.post(f"/w/{A}/post/{pid}/edit", base_edit)
    check("Artist cannot see an unshared draft", artist.get(f"/w/{A}/post/{pid}").status_code == 404)

    # ---- send for review -> v1
    editor.post(f"/w/{A}/post/{pid}/send")
    con = appmod.sqlite3.connect(app.config["DB"])
    v1 = con.execute("SELECT id FROM post_versions WHERE post_id = ? AND number = 1", (pid,)).fetchone()[0]
    home = artist.get(f"/w/{A}/").data.decode()
    check("Artist home lists the post waiting for review", "Release teaser IG" in home)
    notes = con.execute("SELECT COUNT(*) FROM notifications WHERE kind = 'review_request'").fetchone()[0]
    check("Review request notifies the approver once", notes == 1)
    # Review link from the email opens the exact version after sign-in
    anon = app.test_client()
    r = anon.get(f"/w/{A}/review/{v1}")
    check("Review link sends a signed-out user to sign-in and back",
          r.status_code == 302 and f"next=/w/{A}/review/{v1}" in r.headers["Location"])
    page = artist.get(f"/w/{A}/review/{v1}").data.decode()
    check("Artist review page shows the caption and media", "Ny singel ute fredag!" in page and media_links(page))
    check("Artist does not see internal notes", "Label wants this out" not in page)
    check("Mobile viewport is set", 'name="viewport"' in page)
    check("Editor cannot approve", editor.post(f"/w/{A}/review/{v1}/decide",
                                               {"decision": "approved"}).status_code == 403)
    check("Manager without explicit approval permission cannot approve",
          mgr.post(f"/w/{A}/review/{v1}/decide", {"decision": "approved"}).status_code == 403)

    # Internal comment stays hidden from the artist
    mgr.post(f"/w/{A}/post/{pid}/comment", {"body": "INTERNAL: check label deadline", "visibility": "internal",
                                            "version_id": v1})
    check("Internal comments are hidden from the artist",
          "INTERNAL: check label" not in artist.get(f"/w/{A}/review/{v1}").data.decode())

    # ---- artist requests changes
    artist.post(f"/w/{A}/review/{v1}/decide", {"decision": "changes_requested",
                                                "reason": "Make the caption less formal"})
    st = con.execute("SELECT editorial_status FROM posts WHERE id = ?", (pid,)).fetchone()[0]
    check("Change request sets status 'Changes requested'", st == "changes_requested")

    # ---- version 2
    editor.post(f"/w/{A}/post/{pid}/edit", {**base_edit, "caption": "Ny singel ute fredag 🔥 sjekk den ut!"})
    editor.post(f"/w/{A}/post/{pid}/send")
    v2 = con.execute("SELECT id FROM post_versions WHERE post_id = ? AND number = 2", (pid,)).fetchone()[0]
    old = artist.get(f"/w/{A}/review/{v1}").data.decode()
    check("Old review link shows 'outdated' and no approve button",
          "outdated" in old and "Approve version" not in old)
    artist.post(f"/w/{A}/review/{v1}/decide", {"decision": "approved"})
    check("Approving an outdated version is refused",
          con.execute("SELECT COUNT(*) FROM approvals WHERE version_id = ? AND decision = 'approved'",
                      (v1,)).fetchone()[0] == 0)
    check("v1 discussion is kept after v2", "Make the caption less formal" in artist.get(
        f"/w/{A}/review/{v2}").data.decode())
    comp = mgr.get(f"/w/{A}/post/{pid}/compare").data.decode()
    check("Revision comparison shows the text change", "<ins>" in comp)

    artist.post(f"/w/{A}/review/{v2}/decide", {"decision": "approved"})
    row = con.execute("SELECT user_id, decision FROM approvals WHERE version_id = ?", (v2,)).fetchone()
    check("Approval of v2 recorded with who and which version", row and row[1] == "approved")

    # ---- library acceptance: replacing the default file must not change the approved post
    with open(clips / "release_v2.mp4", "rb") as f:
        mgr.post(f"/w/{A}/library/upload", {"file": (f, "release_v2.mp4"), "asset_id": asset_id},
                 content_type="multipart/form-data")
    av2 = con.execute("SELECT id FROM asset_versions WHERE asset_id = ? AND number = 2", (asset_id,)).fetchone()[0]
    v2_content = json.loads(con.execute("SELECT content FROM post_versions WHERE id = ?", (v2,)).fetchone()[0])
    st = con.execute("SELECT editorial_status, draft_media FROM posts WHERE id = ?", (pid,)).fetchone()
    check("ACCEPT library: new file version does not replace the clip in the approved post",
          v2_content["media"] == [av1] and json.loads(st[1]) == [av1] and st[0] == "approved")

    # ---- handoff + packet
    r = mgr.post(f"/w/{A}/post/{pid}/handoff", {"action": "schedule"})
    ds = con.execute("SELECT delivery_status FROM posts WHERE id = ?", (pid,)).fetchone()[0]
    check("Approved, cleared post can be scheduled for handoff", ds == "handoff_scheduled")
    check("Editor cannot open the publishing packet",
          editor.get(f"/w/{A}/post/{pid}/packet").status_code == 404)
    packet = mgr.get(f"/w/{A}/post/{pid}/packet").data.decode()
    links = media_links(packet)
    dl = mgr.get(links[0])
    check("Packet downloads the exact approved file (v1 clip)",
          dl.status_code == 200 and dl.data == (clips / "release_v1.mp4").read_bytes())
    check("Packet has caption to copy and target account", "sjekk den ut" in packet and "@ada" in packet)
    ds = con.execute("SELECT delivery_status FROM posts WHERE id = ?", (pid,)).fetchone()[0]
    check("Opening the packet changes nothing (plain page view)", ds == "handoff_scheduled")
    mgr.post(f"/w/{A}/post/{pid}/packet", {"action": "start"})
    ds = con.execute("SELECT delivery_status FROM posts WHERE id = ?", (pid,)).fetchone()[0]
    check("'I'm posting this now' sets Awaiting confirmation, not Published", ds == "awaiting_confirmation")

    # ---- post-editor acceptance: approved v2 (stand-in for 'v3'), manager swaps the video
    mgr.post(f"/w/{A}/post/{pid}/edit", {**base_edit, "caption": "Ny singel ute fredag 🔥 sjekk den ut!",
                                          "media": [str(av2)], f"order_{av2}": "1"})
    p = con.execute("SELECT editorial_status, handoff_held FROM posts WHERE id = ?", (pid,)).fetchone()
    nv = con.execute("SELECT MAX(number) FROM post_versions WHERE post_id = ?", (pid,)).fetchone()[0]
    check("ACCEPT editor: swapping the video creates a new version needing approval", nv == 3 and p[0] == "draft")
    check("ACCEPT editor: the existing handoff is held, not sent", p[1] == 1)
    held = mgr.get(f"/w/{A}/post/{pid}/packet").data.decode()
    check("ACCEPT editor: packet is blocked while held", "not available" in held and not media_links(held))
    mgr.post(f"/w/{A}/post/{pid}/handoff", {"action": "schedule"})
    check("ACCEPT editor: new version cannot be scheduled as approved",
          con.execute("SELECT handoff_held FROM posts WHERE id = ?", (pid,)).fetchone()[0] == 1)

    # ---- rights: an unreviewed asset blocks the handoff and names the asset
    with open(clips / "release_v3.mp4", "rb") as f:
        r = mgr.post(f"/w/{A}/library/upload", {"file": (f, "bts.mp4"), "title": "Studio BTS"},
                     content_type="multipart/form-data")
    bts_asset = int(re.search(r"/asset/(\d+)", r.json["url"]).group(1))
    bts = con.execute("SELECT id FROM asset_versions WHERE asset_id = ?", (bts_asset,)).fetchone()[0]
    mgr.post(f"/w/{A}/post/{pid}/edit", {**base_edit, "media": [str(av2), str(bts)], f"order_{av2}": "1",
                                          f"order_{bts}": "2"})
    check("A second edit before sending reuses the unsent version (no pile-up)",
          con.execute("SELECT COUNT(*) FROM post_versions WHERE post_id = ?", (pid,)).fetchone()[0] == 3)
    mgr.post(f"/w/{A}/post/{pid}/send")
    v4 = con.execute("SELECT id FROM post_versions WHERE post_id = ? ORDER BY number DESC", (pid,)).fetchone()[0]
    artist.post(f"/w/{A}/review/{v4}/decide", {"decision": "approved"})
    mgr.post(f"/w/{A}/post/{pid}/handoff", {"action": "cancel"})
    page = mgr.get(f"/w/{A}/post/{pid}").data.decode()
    check("Unreviewed asset blocks the handoff and is named", "Studio BTS" in page and "Handoff blocked" in page)
    mgr.post(f"/w/{A}/asset/{bts_asset}", {"action": "clearance", "clearance": "cleared"})
    mgr.post(f"/w/{A}/asset/{bts_asset}", {"action": "details", "title": "Studio BTS",
                                           "embargo_until": "2026-12-20T00:00"})
    page = mgr.get(f"/w/{A}/post/{pid}").data.decode()
    check("Embargo after the publish time blocks the handoff", "under embargo" in page)
    mgr.post(f"/w/{A}/asset/{bts_asset}", {"action": "details", "title": "Studio BTS", "embargo_until": ""})

    # ---- P0 gate: publish from the packet and record the live URL
    mgr.post(f"/w/{A}/post/{pid}/handoff", {"action": "schedule"})
    mgr.get(f"/w/{A}/post/{pid}/packet")
    mgr.post(f"/w/{A}/post/{pid}/packet", {"live_url": "https://instagram.com/p/EXAMPLE",
                                           "published_at": "2026-12-18T18:02"})
    p = con.execute("SELECT delivery_status, live_url FROM posts WHERE id = ?", (pid,)).fetchone()
    check("Manager records live URL; post is Published", p[0] == "published" and p[1].endswith("EXAMPLE"))
    kinds = {r[0] for r in con.execute("SELECT kind FROM audit_events")}
    check("Audit history has invite, review, version, approval, cancel and publish events",
          {"invite_created", "review_requested", "version_created", "approved", "changes_requested",
           "handoff_cancelled", "publish_confirmed"} <= kinds)

    # ---- calendar acceptance: release posts waiting on the artist, review deadline before publish
    r = editor.post(f"/w/{A}/post/new", {"title": "Release TikTok", "channel": "TikTok", "campaign_id": cid})
    pid2 = int(re.search(r"/post/(\d+)", r.headers["Location"]).group(1))
    editor.post(f"/w/{A}/post/{pid2}/edit", {**base_edit, "title": "Release TikTok", "channel": "TikTok",
                                              "review_deadline": "2026-12-19T12:00"})
    editor.post(f"/w/{A}/post/{pid2}/send")
    plan = mgr.get(f"/w/{A}/plan?campaign={cid}&status=in_review").data.decode()
    check("ACCEPT calendar: filter shows release posts waiting on the artist",
          "Release TikTok" in plan and "Release teaser IG" not in plan)
    check("ACCEPT calendar: flags a review deadline after the publish time", "after publish time" in plan)
    editor.post(f"/w/{A}/post/new", {"title": "Idea: acoustic version", "channel": "YouTube"})
    cal = mgr.get(f"/w/{A}/plan?view=calendar").data.decode()
    check("Posts without a date stay visible in the plan", "Idea: acoustic version" in cal and "No date yet" in cal)

    # ---- isolation: workspace B content
    with open(clips / "artistb.mp4", "rb") as f:
        r = mgr.post(f"/w/{B}/library/upload", {"file": (f, "b.mp4")}, content_type="multipart/form-data")
    b_asset = int(re.search(r"/asset/(\d+)", r.json["url"]).group(1))
    r = mgr.post(f"/w/{B}/post/new", {"title": "B draft", "channel": "YouTube"})
    b_post = int(re.search(r"/post/(\d+)", r.headers["Location"]).group(1))
    b_av = con.execute("SELECT id FROM asset_versions WHERE asset_id = ?", (b_asset,)).fetchone()[0]
    mgr.post(f"/w/{B}/post/{b_post}/edit", {"title": "B draft", "channel": "YouTube", "caption": "B secret",
                                            "media": [str(b_av)], f"order_{b_av}": "1"})
    mgr.post(f"/w/{B}/post/{b_post}/send")
    b_v = con.execute("SELECT id FROM post_versions WHERE post_id = ?", (b_post,)).fetchone()[0]
    b_page = mgr.get(f"/w/{B}/asset/{b_asset}").data.decode()
    b_link = media_links(b_page)[0]
    check("ACCEPT access: Artist A cannot open Artist B's draft",
          artist.get(f"/w/{B}/post/{b_post}").status_code == 404)
    check("ACCEPT access: Artist A cannot open Artist B's asset",
          artist.get(f"/w/{B}/asset/{b_asset}").status_code == 404)
    check("ACCEPT access: Artist A cannot open B's version through A's workspace URL",
          artist.get(f"/w/{A}/review/{b_v}").status_code == 404)
    check("ACCEPT access: a copied media link from B does not work for Artist A",
          artist.get(b_link).status_code == 404)
    # Post editor ignores a cross-workspace file id
    mgr.post(f"/w/{A}/post/{pid2}/edit", {**base_edit, "title": "Release TikTok", "channel": "TikTok",
                                           "media": [str(av1), str(b_av)], f"order_{av1}": "1", f"order_{b_av}": "2"})
    m = json.loads(con.execute("SELECT draft_media FROM posts WHERE id = ?", (pid2,)).fetchone()[0])
    check("Post editor refuses a file from another workspace", b_av not in m)

    # ---- revocation and link expiry
    art_page = artist.get(f"/w/{A}/review/{v4}").data.decode()
    art_link = media_links(art_page)[0]
    check("Artist media link works before revocation", artist.get(art_link).status_code == 200)
    mid = con.execute("SELECT m.id FROM memberships m JOIN users u ON u.id = m.user_id "
                      "WHERE u.email = 'artist@a.no' AND m.workspace_id = ?", (A,)).fetchone()[0]
    mgr.post(f"/w/{A}/team", {"action": "revoke", "membership_id": mid})
    check("ACCEPT access: revoked user can no longer open posts", artist.get(f"/w/{A}/review/{v4}").status_code == 404)
    check("ACCEPT access: revoked user's earlier media link stops working", artist.get(art_link).status_code == 404)
    appmod.MEDIA_LINK_SECONDS = 1
    fresh = media_links(mgr.get(f"/w/{A}/asset/{asset_id}").data.decode())[0]
    time.sleep(2.2)
    check("ACCEPT access: temporary media links expire", mgr.get(fresh).status_code == 410)
    appmod.MEDIA_LINK_SECONDS = 300
    check("Invite form does not grant approval by default",
          'name="can_approve">' in mgr.get(f"/w/{A}/team").data.decode())
    check("A bad campaign filter value does not crash the library",
          mgr.get(f"/w/{A}/library?campaign=abc").status_code == 200)
    r = mgr.get(f"/w/{A}/media-link/{av1}")
    check("A paused video can get a fresh link", r.status_code == 200 and mgr.get(r.json["url"]).status_code == 200)
    check("Fresh links are refused for another workspace's file",
          mgr.get(f"/w/{A}/media-link/{b_av}").status_code == 404)
    check("Editor cannot open the Team page", editor.get(f"/w/{A}/team").status_code == 404)

    con.close()
    if not keep:
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
