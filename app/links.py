"""Your own sidebar tabs: shortcuts to other pages, opened in a new tab or inside the library.

Links live in ZIM_DIR/.links.json; each site's icon is cached in ZIM_DIR/.link-icons/.
Saving a link fetches the page once, to read its title, find its icon and check whether
the site allows being shown inside another page (X-Frame-Options / CSP frame-ancestors).
Pages are never proxied: an embedded link loads straight from its own server in a frame.
"""
import html.parser
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
import uuid

ZIM_DIR = os.environ.get("ZIM_DIR", "/zims")
FILE = os.path.join(ZIM_DIR, ".links.json")
ICONS = os.path.join(ZIM_DIR, ".link-icons")
UA = "nas-kiwix-library/1.0"
MAX_LINKS = 50
MAX_PAGE = 512 << 10
MAX_ICON = 256 << 10
IMAGE_TYPES = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif",
               b"\x00\x00\x01\x00": "image/x-icon", b"RIFF": "image/webp"}
lock = threading.Lock()

# Home-network apps often use self-signed certificates (DSM on :5001, for example). Only a
# page's headers, title and icon are read here and nothing is sent to it, so the certificate
# is not checked for these requests.
_insecure = ssl.create_default_context()
_insecure.check_hostname = False
_insecure.verify_mode = ssl.CERT_NONE


def load():
    try:
        with open(FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save(links):
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(links, f, indent=1)
    os.replace(tmp, FILE)


def public(links=None):
    return [{**l, "icon": f"/nas-library/api/links/icon/{l['id']}?v={l.get('icon_v', 0)}" if l.get("icon") else ""}
            for l in (load() if links is None else links)]


def clean_url(url):
    url = (url or "").strip()
    if url and "://" not in url:
        if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)", url):   # javascript:, data:, mailto: … (but not host:port)
            raise ValueError("Use a web address that starts with http:// or https://")
        url = "http://" + url
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Use a web address that starts with http:// or https://")
    if u.username or u.password:
        raise ValueError("Leave user names and passwords out of the address")
    if len(url) > 2000:
        raise ValueError("That address is too long")
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path or "/", u.query, u.fragment))


def _get(url, limit, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    ctx = _insecure if url.startswith("https:") else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        if urllib.parse.urlsplit(r.url).scheme not in ("http", "https"):
            raise ValueError("bad redirect")
        return r.url, r.headers, r.read(limit + 1)[:limit]


class _Head(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.title, self.icons, self._in_title, self._seen_title = "", [], False, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title" and not self._seen_title:
            self._in_title = True
        elif tag == "link" and a.get("href"):
            rel = (a.get("rel") or "").lower().split()
            if "icon" in rel or "apple-touch-icon" in rel:
                size = max([int(n) for n in re.findall(r"(\d+)x\d+", a.get("sizes") or "")] or [0])
                # prefer apple-touch icons and bigger ones; they look better at sidebar size on a retina screen
                self.icons.append(((1 if "apple-touch-icon" in rel else 0), min(size, 256), a["href"]))

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self._in_title, self._seen_title = False, True

    def handle_data(self, data):
        if self._in_title and len(self.title) < 200:
            self.title += data


def _frame_verdict(headers, origin):
    """True if the page lets `origin` show it in a frame, False if it refuses, with the reason."""
    xfo = (headers.get("X-Frame-Options") or "").strip().lower()
    for csp in headers.get_all("Content-Security-Policy") or []:
        for part in csp.split(";"):
            bits = part.strip().split()
            if bits and bits[0].lower() == "frame-ancestors":
                srcs = [s.lower().rstrip("/") for s in bits[1:]]
                if "*" in srcs or (origin and origin.lower() in srcs):
                    return True, ""
                return False, "it only allows " + ("no other pages" if srcs in ([], ["'none'"]) else "pages it trusts") + " to show it"
    if xfo in ("deny", "sameorigin") or xfo.startswith("allow-from"):
        return False, "it refuses to be shown inside other pages"
    return True, ""


def check(url, origin=""):
    """Read a page once: its final address, title, whether it can be embedded, and its best icon."""
    url = clean_url(url)
    try:
        final, headers, body = _get(url, MAX_PAGE)
    except Exception as e:
        return {"url": url, "reachable": False, "embeddable": None, "reason": f"the NAS couldn't open it ({e.__class__.__name__})",
                "title": "", "icons": []}
    ok, reason = _frame_verdict(headers, origin)
    head = _Head()
    if "html" in (headers.get("Content-Type") or "html"):
        try:
            head.feed(body.decode(headers.get_content_charset() or "utf-8", "replace"))
        except Exception:
            pass
    icons = [urllib.parse.urljoin(final, h) for _, _, h in sorted(head.icons, reverse=True)]
    icons.append(urllib.parse.urljoin(final, "/favicon.ico"))
    return {"url": url, "reachable": True, "embeddable": ok, "reason": reason,
            "title": re.sub(r"\s+", " ", head.title).strip()[:60], "icons": icons}


def _icon_type(b):
    for magic, t in IMAGE_TYPES.items():
        if b.startswith(magic) and (t != "image/webp" or b[8:12] == b"WEBP"):
            return t
    if b.lstrip()[:5].lower() in (b"<svg ", b"<?xml") and b"<svg" in b[:500].lower():
        return "image/svg+xml"
    return None


def _fetch_icon(link_id, candidates):
    for src in candidates[:4]:
        if urllib.parse.urlsplit(src).scheme not in ("http", "https"):
            continue
        try:
            _, _, b = _get(src, MAX_ICON, timeout=5)
        except Exception:
            continue
        t = _icon_type(b)
        if t:
            os.makedirs(ICONS, exist_ok=True)
            with open(os.path.join(ICONS, link_id), "wb") as f:
                f.write(b)
            return True
    return False


def icon(link_id):
    if not re.fullmatch(r"[0-9a-f]{12}", link_id or ""):
        raise KeyError(link_id)
    b = open(os.path.join(ICONS, link_id), "rb").read()
    return b, _icon_type(b) or "application/octet-stream"


def save(body, origin=""):
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:40]
    mode = "embed" if body.get("mode") == "embed" else "tab"
    url = clean_url(body.get("url"))
    info = check(url, origin)
    if not name:
        name = info["title"] or urllib.parse.urlsplit(url).hostname
    with lock:
        links = load()
        link = next((l for l in links if l["id"] == body.get("id")), None)
        if body.get("id") and not link:
            raise ValueError("That link no longer exists")
        if not link:
            if len(links) >= MAX_LINKS:
                raise ValueError(f"You can have up to {MAX_LINKS} links")
            link = {"id": uuid.uuid4().hex[:12], "added": int(time.time())}
            links.append(link)
        changed_url = link.get("url") != url
        link.update(name=name, url=url, mode=mode, embeddable=info["embeddable"], reason=info["reason"])
        _save(links)
    if changed_url or not link.get("icon"):
        got = info["reachable"] and _fetch_icon(link["id"], info["icons"])
        with lock:
            links = load()
            for l in links:
                if l["id"] == link["id"]:
                    l["icon"], l["icon_v"] = bool(got), int(time.time())
                    link = l
            _save(links)
    return public([link])[0]


def remove(link_id):
    with lock:
        links = load()
        if not any(l["id"] == link_id for l in links):
            raise ValueError("That link no longer exists")
        _save([l for l in links if l["id"] != link_id])
    try:
        os.remove(os.path.join(ICONS, link_id))
    except OSError:
        pass


def move(link_id, step):
    with lock:
        links = load()
        i = next((i for i, l in enumerate(links) if l["id"] == link_id), None)
        if i is None:
            raise ValueError("That link no longer exists")
        j = max(0, min(len(links) - 1, i + (1 if step > 0 else -1)))
        links.insert(j, links.pop(i))
        _save(links)
    return public(links)
