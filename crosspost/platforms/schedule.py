"""The one rule about a chosen publish time, for the real YouTube and the pretend one alike."""
from datetime import datetime, timezone

from .. import clock
from . import Problem

AHEAD = 10 * 60       # a schedule must be at least this far ahead when Post is pressed
LAST_MOMENT = 60      # and this far when the video is complete


def real_time():
    try:
        return clock.now(max_age=60)
    except clock.NoClock:
        raise Problem("The clocks on the internet can't be reached, so a schedule can't be checked. "
                      "Nothing was scheduled. Try again in a few minutes.") from None


def utc(when):
    try:
        at = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    except ValueError:
        raise Problem("The publish time is not a time.") from None
    if at.tzinfo is None:
        raise Problem("The publish time has no time zone.")
    return at.astimezone(timezone.utc)


def check_ahead(when):
    """When Post is pressed."""
    if when and utc(when).timestamp() - real_time() < AHEAD:
        raise Problem("The publish time must be at least 10 minutes from now. Choose a later time.")


def check_last_moment(when):
    """Just before the last piece: nothing may go out at a moment nobody chose."""
    if when and utc(when).timestamp() - real_time() < LAST_MOMENT:
        raise Problem("The publish time came before the video was completely sent, so it was not posted. "
                      "Choose a new time.")
