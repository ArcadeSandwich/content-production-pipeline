"""The four pages. They only show things: every change is a POST to a route in app.py.

No platform is named here or in the templates. The pages show whatever engine.info() gives.
"""
import re
from datetime import datetime

from flask import Blueprint, render_template, request

from . import engine

bp = Blueprint("pages", __name__, template_folder="templates", static_folder="static", static_url_path="/static")

STATES = {"sending": "Sending", "done": "Posted", "scheduled": "Scheduled", "stopped": "Not posted", "unsure": "Not clear"}
# Only for after "delete everything": a connection that was deleted unread can only be ended by the person, over there.
END_ACCESS = ("Google", "https://myaccount.google.com/permissions")
# What may be left after "delete everything". The words come in the address, and a link from anywhere could put its own text there.
LEFT = re.compile(r"the (history|video copies|saved connection|\w{1,20} key file)|an upload that is still stopping")
BEHAVIOURS = {"succeed": "Post without problems", "fail": "Refuse the post",
              "lose": "Lose the connection on the way", "unclear": "Give no clear answer"}


def _moment(value):
    """A date and time from the core, in this computer's own time zone. None when there is none, or none that can be read."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value).astimezone()
        return (value if isinstance(value, datetime) else datetime.fromisoformat(value)).astimezone()
    except (ValueError, OverflowError, OSError):   # a half-typed year, such as 0202
        return None


@bp.app_context_processor
def names():
    return {"END_ACCESS": END_ACCESS}


@bp.app_template_filter("moment")
def moment(value):
    """18:00 on Thursday 24 December 2026"""
    at = _moment(value)
    return f"{at:%H:%M} on {at:%A} {at.day} {at:%B %Y}" if at else ""


@bp.app_template_filter("due")
def due(value):
    """The moment in whole seconds, for app.js, as long as it is still to come. None once it has passed."""
    at = _moment(value)
    return int(at.timestamp()) if at and at > datetime.now().astimezone() else None


@bp.app_template_filter("time_field")
def time_field(value):
    """The same moment as <input type="datetime-local"> wants it."""
    at = _moment(value)
    return f"{at:%Y-%m-%dT%H:%M}" if at else ""


@bp.app_template_filter("duration")
def duration(seconds):
    """75 -> 1:15"""
    minutes, left = divmod(round(seconds or 0), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{left:02}" if hours else f"{minutes}:{left:02}"


@bp.get("/")
def crosspost():
    return render_template("crosspost.html", draft=engine.draft(), platforms=engine.info())


@bp.get("/post/<int:post_id>")
def post(post_id):
    found = engine.post(post_id)
    if not found:
        return render_template("message.html", title="This post is not here", text="It may have been deleted."), 404
    return render_template("post.html", post=found, STATES=STATES)


@bp.get("/history")
def history():
    return render_template("history.html", posts=engine.history(), STATES=STATES)


@bp.get("/settings")
def settings():
    return render_template("settings.html", platforms=engine.info(), BEHAVIOURS=BEHAVIOURS)


@bp.get("/deleted")
def deleted():
    title, text = "Everything is deleted", "The history, the connections and Crosspost's copies of your clips are gone from this computer."
    left = request.args.get("left")
    if left:
        known = [w for w in left.split(", ") if LEFT.fullmatch(w)]
        title, text = "Not everything is deleted", f"Still on this computer: {', '.join(known) or 'some files'}. Another program may be using the files."
    # A connection that is still here is mentioned once it is gone.
    end = END_ACCESS if request.args.get("real") and "the saved connection" not in (left or "") else None
    return render_template("message.html", title=title, text=text, left=left, end_access=end,
                           maybe_posted=request.args.get("maybe_posted"))


@bp.app_errorhandler(403)
def old_page(_):
    """The form key is new at every start, so a page from before it can't change anything."""
    text = "Crosspost was started again after that page was opened, so nothing was changed. Go back, reload the page and try once more."
    return render_template("message.html", title="That page was too old", text=text), 403
