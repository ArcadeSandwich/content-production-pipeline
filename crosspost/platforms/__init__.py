"""The one interface every platform has. Neither the screens nor the engine ever name a platform.

A platform has: id, label, pretend, options, can_schedule, connection(), check() and send().
Add a platform by writing a class and calling register(). Nothing else needs to change.
"""


class Problem(Exception):
    """Not posted. The text is a sentence for the person."""


class Lost(Exception):
    """No usable answer (connection lost). Sending again is safe: send() goes on where it stopped."""


class Unsure(Exception):
    """The video may be on the platform already. Only the person may send it again."""


class Platform:
    id = ""
    label = ""
    pretend = False
    can_schedule = False
    home = None    # the folder of this mode (set by all()): where a connection and its key may be kept
    options = ()   # each: {"name", "label", "kind": "select"|"check"|"text", "choices": [...], "default"}

    def connection(self):
        """None when no connection is needed, else {"connected", "name", "message"}."""
        return None

    def check(self, post, options, clip, when):
        """Raise Problem with a sentence when this platform would refuse the post."""

    def send(self, job):
        """Send the clip. Go on where job.sent says. Return the link of the posted video.
        Raise Problem, Lost or Unsure. Call job.step() often: it reports progress and stops on request."""
        raise NotImplementedError

    # Platforms that need a connection (a sign-in on the platform's own page) override these three.
    def connect_start(self, connect):
        """Returns (the platform's page to open, what to remember until the person is back)."""
        raise Problem("This platform needs no connection.")

    def connect_back(self, connect, started, args):
        """The person is back. args: the query of the way back. Returns the account's name."""
        raise Problem("This platform needs no connection.")

    def connect_end(self, connect):
        """Forget the connection here and withdraw it at the platform. False = the platform was not told."""
        raise Problem("This platform needs no connection.")

    def cancel(self):
        """The program is closing or deleting: cut any connection that waits for an answer."""

    def defaults(self):
        return {o["name"]: o.get("default", False if o["kind"] == "check" else "") for o in self.options}

    def clean(self, given):
        """The options of this platform, with only known names and sane values."""
        given, out = given if isinstance(given, dict) else {}, self.defaults()
        for o in self.options:
            v = given.get(o["name"], out[o["name"]])
            if o["kind"] == "check":
                v = bool(v)
            elif o["kind"] == "select":
                v = v if v in o["choices"] else o.get("default", o["choices"][0])
            else:
                v = str(v or "")[:500]
            out[o["name"]] = v
        return out


_registry = []


def register(cls):
    if cls not in _registry:
        _registry.append(cls)
    return cls


def unregister(cls):
    if cls in _registry:
        _registry.remove(cls)


def all(mode="pretend", home=None):
    """The platforms of one mode. Pretend mode never lists a real platform, so it can't reach a real connection."""
    from . import pretend, real   # noqa: F401  (they register themselves)
    made = [c() for c in _registry if c.pretend == (mode == "pretend")]
    for p in made:
        p.home = home
    return made


def get(platform_id, mode="pretend", home=None):
    for p in all(mode, home):
        if p.id == platform_id:
            return p
    return None
