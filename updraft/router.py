"""Router: answer common requests instantly, with no model call.

It is deliberately conservative: when a request mentions a specific place on
screen ("in this folder", "the File menu", "into the search box"), it goes to
the model instead.
"""
import re
import time
from urllib.parse import quote_plus

from . import winapi
from .hands import looks_like_url

SITES = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "github": "https://github.com/search?q={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "google maps": "https://www.google.com/maps/search/{q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "images": "https://www.google.com/search?tbm=isch&q={q}",
}
SHORTCUTS = {
    "copy": "ctrl+c", "copy that": "ctrl+c", "paste": "ctrl+v", "paste it": "ctrl+v", "cut": "ctrl+x",
    "undo": "ctrl+z", "undo that": "ctrl+z", "redo": "ctrl+y", "save": "ctrl+s", "save it": "ctrl+s",
    "save this": "ctrl+s", "save the file": "ctrl+s", "select all": "ctrl+a", "new tab": "ctrl+t",
    "close tab": "ctrl+w", "close this tab": "ctrl+w", "close the tab": "ctrl+w", "reopen tab": "ctrl+shift+t",
    "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab", "refresh": "f5", "reload": "f5",
    "refresh the page": "f5", "reload the page": "f5", "go back": "alt+left", "back": "alt+left",
    "go forward": "alt+right", "forward": "alt+right", "zoom in": "ctrl+plus", "zoom out": "ctrl+minus",
    "reset zoom": "ctrl+0", "find": "ctrl+f", "print": "ctrl+p", "new window": "ctrl+n",
    "show desktop": "win+d", "show the desktop": "win+d", "minimize everything": "win+d",
    "lock the screen": "win+l", "lock screen": "win+l", "lock my pc": "win+l",
    "screenshot": "win+shift+s", "take a screenshot": "win+shift+s", "snip": "win+shift+s",
    "open start": "win", "start menu": "win", "task view": "win+tab", "emoji": "win+.",
    "mute": "volumemute", "unmute": "volumemute", "mute the sound": "volumemute",
    "play": "playpause", "pause": "playpause", "play pause": "playpause", "next song": "nexttrack",
    "next track": "nexttrack", "previous song": "prevtrack", "previous track": "prevtrack",
    "full screen": "f11", "fullscreen": "f11",
}
KEYWORDS = {"control": "ctrl", "ctl": "ctrl", "escape": "esc", "return": "enter", "windows": "win",
            "page up": "pageup", "page down": "pagedown", "arrow up": "up", "arrow down": "down",
            "arrow left": "left", "arrow right": "right", "del": "delete", "space bar": "space", "spacebar": "space"}
SPECIFIC = re.compile(r"\b(in|into|inside|on) (this|the|that|my) (folder|window|page|tab|app|box|field|list|"
                      r"chat|conversation|document|file|menu|sidebar)\b|\bmenu\b|\bbutton\b|\btab named\b", re.I)


MARKET = re.compile(r"^(?:search|look|find|browse)\s+(?:on\s+|in\s+)?(?:the\s+)?(?:facebook\s+|fb\s+)?marketplace\s+"
                    r"for\s+(?:an?\s+)?(.+?)(?:\s+(?:under|below|less than|for less than|max|up to)\s+"
                    r"(\d[\d,. ]*k?)\s*(?:dzd|da|dinars?|usd|\$|eur|euros?)?)?$")


def _amount(s):
    s = s.replace(",", "").replace(" ", "").lower()
    mult = 1000 if s.endswith("k") else 1
    return int(float(s.rstrip("k") or 0) * mult)


SHOP_WANT = re.compile(r"\b(?:look(?:ing)?(?:\s+on\s+\w+)?\s+for|find(?: me)?|search for|buy|get me|shop for|want)\s+(?:an?\s+|some\s+)?(.+)$", re.I)
SHOP_CUT = re.compile(r"\s+(?:under|below|less than|for less|cheaper|max|up to|with|that|which|in brave|in chrome|"
                      r"on fb|on facebook|on marketplace|in marketplace|near|around)\b.*$", re.I)
PRICE = re.compile(r"\b(?:under|below|less than|for less than|max|up to|cheaper than)\s+(\d[\d,. ]*k?)", re.I)


def _shop(t):
    """'open my fb account and look for a laptop under 50000dzd with good battery life':
    open the Marketplace search at once (no model), then the model only has to read the
    results and judge them. Measured: letting the model find its way there took 8 steps
    and 65 s, clicking through filters it didn't need."""
    if not re.search(r"\b(fb|facebook|marketplace)\b", t, re.I):
        return None
    m = SHOP_WANT.search(t)
    if not m:
        return None
    item = SHOP_CUT.sub("", m.group(1)).strip(" ,.")
    if not item or len(item.split()) > 5:
        return None
    url = "https://www.facebook.com/marketplace/search/?query=" + quote_plus(item)
    p = PRICE.search(t)
    top = _amount(p.group(1)) if p else None
    if top:
        url += "&maxPrice=%d" % top
    # "look for / find / buy" always means judging the results (the pure "search
    # marketplace for X" is MARKET below)
    then = (
        'The Facebook Marketplace search for "%s" is open in the browser. From its listings, pick the ones that best '
        'fit what the user wants: "%s". Answer with one say of at most 30 words: the 2 or 3 best listings '
        'with their prices and why, then done.' % (item, t[m.start(1):].strip(' .')))  # not "open my fb...": that part is done
    return Route([("url", url)], "search marketplace for " + item, then=then,
                 text_filter=lambda text: listings_only(text, top), ready=lambda text: bool(MONEY.search(text)))


MONEY = re.compile(r"(?:DZD|DA\b|\$|€|USD|EUR)\s?(\d[\d,.]*\d|\d)", re.I)


def listings_only(text, top=None):
    """Keep the lines of a results page that look like listings, and drop the ones a
    small model gets wrong: placeholder prices (sellers list at DZD0 or DZD1 to be
    contacted) and prices over the budget (Marketplace shows "DZD0, reduced from
    DZD57,000" under a 50,000 filter). Measured: without this MyGemma recommended a
    DZD42 'MSI GL72' and a DZD0 Dell."""
    out = []
    for line in text.splitlines():
        prices = [_amount(a) for a in MONEY.findall(line)]
        if not prices:
            continue
        floor = top / 100 if top else 100  # under a 50,000 budget, DZD123 is a placeholder too
        if any(p <= floor for p in prices) or (top and any(p > top for p in prices)):
            continue
        out.append(line)
    return "\n".join(out) if out else text


class Route:
    """A ready-made plan: a list of (op, arg) steps for Session to run."""

    def __init__(self, steps, label, then=None, text_filter=None, answer_only=None, ready=None):
        self.steps, self.label, self.then, self.text_filter = steps, label, then, text_filter
        self.ready = ready  # page text -> True once what the model needs has loaded
        # only read and answer (no clicking) after the route opened the page
        self.answer_only = bool(then) if answer_only is None else answer_only


def _clean(task):
    t = task.strip().strip(".!?").strip()
    t = re.sub(r"^(hey |ok |okay )?(updraft[, ]+)?", "", t, flags=re.I)
    t = re.sub(r"^(please |can you |could you |would you |i want you to |i want to |let's |lets )+", "", t, flags=re.I)
    t = re.sub(r"\s+(please|for me|now|thanks|thank you)$", "", t, flags=re.I)
    return t.strip()


def _combo(words):
    s = words.lower().strip()
    for k, v in KEYWORDS.items():
        s = re.sub(r"\b%s\b" % k, v, s)
    s = re.sub(r"\s*(\+|plus|and| )\s*", "+", s).strip("+")
    parts = s.split("+")
    if s in ("plus",):
        return None
    try:
        winapi.parse_combo(s)
    except ValueError:
        return None
    return s if len(parts) <= 4 else None


THEN = re.compile(r"^(.+?),?\s+(?:and then|and|then)\s+((?:tell|show|play|click|open|read|find|write|type|summari[sz]e|give|list|"
                  r"check|look|pick|choose|select|scroll|watch|say|what|which|how|who|when|where|is|are|get|"
                  r"compare|recommend)\b.*)$", re.I)
ANSWER = re.compile(r"^(tell|what|which|how|who|when|where|is|are|read|summari[sz]e|find|give|list|check|compare|"
                    r"recommend|say|look)\b", re.I)


def route(task, apps, own_pid=None):
    """-> Route or None. 'X and Y' where X is a page or app to open: X runs at once,
    and the model is given only Y (Route.then) with X already on screen."""
    t = _clean(task)
    m = THEN.match(t)
    if m:
        first = _route(m.group(1), apps, own_pid)
        if first and first.steps and all(op in ("url", "open") for op, _ in first.steps) and not first.then:
            rest = m.group(2)
            return Route(first.steps, first.label, then='%s is done and on screen. Now: %s. (The whole request was: "%s")'
                         % (first.label[0].upper() + first.label[1:], rest, t),
                         answer_only=bool(ANSWER.match(rest)))
    return _route(t, apps, own_pid)


def _route(t, apps, own_pid=None):
    t = _clean(t)
    low = t.lower()
    if not low:
        return None

    if low in SHORTCUTS:
        return Route([("key", SHORTCUTS[low])], SHORTCUTS[low])

    m = re.match(r"^(?:turn (?:the )?)?volume (up|down)(?: (\d+))?$|^turn (?:it|the (?:sound|volume)) (up|down)$", low)
    if m:
        d = m.group(1) or m.group(3)
        n = min(int(m.group(2) or 5), 25)
        return Route([("key", "volumeup" if d == "up" else "volumedown")] * n, "volume %s" % d)

    m = re.match(r"^(?:press|hit|push|tap)\s+(?:the\s+)?(.+?)(?:\s+key)?$", low)
    if m:
        c = _combo(m.group(1))
        if c:
            return Route([("key", c)], c)

    m = re.match(r"^(?:go to|visit|navigate to|open|browse to)\s+(\S+)$", low)
    if m and looks_like_url(m.group(1)):
        url = t[m.start(1):m.end(1)]  # keep the case: sites read ?maxPrice=, not ?maxprice=
        return Route([("open", url)], "open " + url)

    r = _shop(t)
    if r:
        return r

    m = MARKET.match(low)
    if m:
        query = t[m.start(1):m.end(1)].strip()
        url = "https://www.facebook.com/marketplace/search/?query=" + quote_plus(query)
        if m.group(2):
            url += "&maxPrice=%d" % _amount(m.group(2))
        return Route([("url", url)], "search marketplace for " + query)

    sites = "|".join(map(re.escape, sorted(SITES, key=len, reverse=True)))
    m = re.match(r"^(?:search|look up)\s+(%s)\s+for\s+(.+)$" % sites, low)
    if m:
        query = t[m.start(2):m.end(2)]  # keep the user's casing
        return Route([("url", SITES[m.group(1)].format(q=quote_plus(query)))], "search %s for %s" % (m.group(1), query))
    m = re.match(r"^(?:search|google|look up|find)\s+(?:for\s+)?(.+?)(?:\s+on\s+(%s))?$" % sites, low)
    if m and not SPECIFIC.search(low) and not re.search(r"\b(file|folder|email|message|chat)s?\b", low):
        site = m.group(2) or "google"
        query = t[m.start(1):m.end(1)]
        return Route([("url", SITES[site].format(q=quote_plus(query)))], "search %s for %s" % (site, query))

    m = re.match(r"^(?:type|write)\s+(.+)$", t, re.I)
    if m and not re.search(r"\b(in|into|inside|on|to)\b\s+(the|this|that|my|a)\b", m.group(1), re.I) \
            and not re.search(r"\s(into|inside|in|on)\s+\S+(\s+\S+)?$", m.group(1), re.I):  # "... into notepad"
        text = m.group(1).strip()
        then_key = re.match(r"^(.*?)\s+(?:and|then|and then)\s+(?:press|hit)\s+(\S+)$", text, re.I)
        keys = []
        if then_key and _combo(then_key.group(2)):  # "type hello and press enter"
            text, keys = then_key.group(1).strip(), [("key", _combo(then_key.group(2)))]
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1]
        return Route([("type", text)] + keys, "type")

    m = re.match(r"^(close|minimize|minimise|maximize|maximise|restore)(?:\s+(?:this|the|that|current))?(?:\s+window)?$", low)
    if m:
        op = {"minimise": "minimize", "maximise": "maximize"}.get(m.group(1), m.group(1))
        return Route([("window", op)], op + " window")

    m = re.match(r"^(?:switch to|go to|show me|show|focus|bring up)\s+(?:the\s+)?(.+?)(?:\s+window)?$", low)
    if m:
        want = m.group(1)
        for h in winapi.app_windows(skip_pid=own_pid):
            if want in winapi.title(h).lower() or want == winapi.process_name(winapi.pid_of(h)).lower().replace(".exe", ""):
                return Route([("focus", h)], "switch to " + winapi.title(h))

    m = re.match(r"^(open|launch|start|run)\s+(?:up\s+)?(.+)$", low)
    if m and not SPECIFIC.search(low) and len(m.group(2).split()) <= 4:
        if looks_like_url(m.group(2)):
            url = t[m.start(2):m.end(2)]
            return Route([("open", url)], "open " + url)
        if apps.find(m.group(2)):
            return Route([("open", m.group(2))], "open " + m.group(2))

    m = re.match(r"^scroll (up|down)(?: a bit| a lot| more)?$", low)
    if m:
        return Route([("scroll", m.group(1))], "scroll " + m.group(1))

    if re.match(r"^(what time is it|what's the time|whats the time|what is the time|time)$", low):
        return Route([("say", time.strftime("It's %H:%M."))], "time")
    if re.match(r"^(what's the date|whats the date|what is the date|what day is it|what's today|today's date)$", low):
        return Route([("say", time.strftime("Today is %A %d %B %Y."))], "date")
    return None
