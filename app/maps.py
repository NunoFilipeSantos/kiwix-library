"""
Map Store: offline OpenStreetMap ZIMs from StreetZim (https://streetzim.web.app).

StreetZim publishes one ZIM per region (vector tiles drawn in the browser
with MapLibre, place search, routing). Its site lists the maps; the files
live on the Internet Archive as streetzim-<slug>/osm-<slug>-<YYYY-MM-DD>.zim,
and archive.org's metadata API gives each file's size and SHA-1.
"""
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request

SITE = "https://streetzim.web.app/"
ARCHIVE = "https://archive.org"
UA = "kiwix-library-maps/1.0"
TTL = 6 * 3600
FILE_RE = re.compile(r"^osm-(?P<slug>[a-z0-9-]+?)-(?P<date>\d{4}-\d{2}-\d{2})(?P<rev>[a-z]?)\.zim$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
# Download hosts: archive.org and the storage nodes it redirects to.
ALLOWED = re.compile(r"^([a-z0-9-]+\.)*archive\.org$")

_cache = {"at": 0, "data": None}
_lock = threading.Lock()


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _bytes(label):
    m = re.match(r"([\d.]+)\s*(KB|MB|GB|TB)", label or "")
    if not m:
        return 0
    return int(float(m.group(1)) * {"KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}[m.group(2)])


def parse_site(page):
    """The map cards on streetzim.web.app, grouped by its tiers."""
    tiers, cur = [], None
    for m in re.finditer(r'<h[1-6] class="maps-tier-header[^"]*">(.*?)</h[1-6]>|<div class="map-card">(.*?)\n      </div>\n', page, re.S):
        if m.group(1) is not None:
            cur = {"name": _text(m.group(1)), "maps": []}
            tiers.append(cur)
            continue
        card = m.group(2)
        slug = re.search(r'href="/maps/([a-z0-9-]+)/"', card)
        fb = re.search(r'data-fallback="(https://archive\.org/download/[^"]+\.zim)"', card) or \
            re.search(r'href="(https://archive\.org/download/[^"]+\.zim)"', card)
        if not slug:
            continue
        size = _text((re.search(r'class="map-card-size">(.*?)<', card) or [None, ""])[1])
        url = html.unescape(fb.group(1)) if fb else ""
        fname = url.rsplit("/", 1)[-1] if url else ""
        if cur is None:
            cur = {"name": "Maps", "maps": []}
            tiers.append(cur)
        cur["maps"].append({
            "slug": slug.group(1),
            "title": _text((re.search(r'class="map-card-title">(.*?)</div>', card, re.S) or [None, ""])[1]),
            "size": _bytes(size), "size_label": size,
            "date": (re.search(r'<time datetime="([\d-]+)"', card) or [None, ""])[1],
            "desc": _text((re.search(r'class="map-card-desc">(.*?)</p>', card, re.S) or [None, ""])[1]),
            "badges": [_text(b) for b in re.findall(r'class="map-badge[^"]*">(.*?)</span>', card)],
            "file": fname if FILE_RE.match(fname) else "",
            "url": url,
            "preview": SITE + "drive/?zim=" + url if url else "",
        })
    return [t for t in tiers if t["maps"]]


def catalog():
    with _lock:
        if _cache["data"] and time.time() - _cache["at"] < TTL:
            return _cache["data"]
    data = parse_site(_get(SITE).decode("utf-8", "replace"))
    if not data:
        raise RuntimeError("could not read the StreetZim map list")
    with _lock:
        _cache.update(at=time.time(), data=data)
    return data


def find(slug):
    for t in catalog():
        for m in t["maps"]:
            if m["slug"] == slug:
                return m
    raise ValueError("No such map")


def version(fname):
    """(slug, 'YYYY-MM-DDr') of a StreetZim file name, or None."""
    m = FILE_RE.match(fname)
    return (m["slug"], m["date"] + m["rev"]) if m else None


def on_nas(files):
    """slug -> newest StreetZim file on the NAS."""
    out = {}
    for f in files:
        v = version(f)
        if v and (v[0] not in out or version(out[v[0]])[1] < v[1]):
            out[v[0]] = f
    return out


def resolve(slug):
    """(file name, size, 'sha1:<hex>', [url]) of a map's current ZIM, from archive.org."""
    if not SLUG_RE.match(slug or ""):
        raise ValueError("No such map")
    m = find(slug)
    ident = "streetzim-" + slug
    meta = json.loads(_get(f"{ARCHIVE}/metadata/{urllib.parse.quote(ident)}"))
    zims = [f for f in meta.get("files", []) if FILE_RE.match(f.get("name", "")) and version(f["name"])[0] == slug]
    if m["file"]:
        zims = [f for f in zims if f["name"] == m["file"]] or zims
    if not zims:
        raise RuntimeError("archive.org lists no ZIM for this map yet")
    f = max(zims, key=lambda f: version(f["name"])[1])
    url = f"{ARCHIVE}/download/{urllib.parse.quote(ident)}/{urllib.parse.quote(f['name'])}"
    return f["name"], int(f.get("size") or 0) or None, ("sha1:" + f["sha1"]) if f.get("sha1") else "", [url]


def updates(files):
    """[(slug, old file)] for maps on the NAS that StreetZim has rebuilt since."""
    have, out = on_nas(files), []
    for t in catalog():
        for m in t["maps"]:
            old = have.get(m["slug"])
            if old and m["file"] and version(m["file"])[1] > version(old)[1]:
                out.append((m["slug"], old))
    return out


def mark_updates(status):
    """Flag the maps on the NAS whose StreetZim build is newer than ours."""
    for t in catalog():
        for m in t["maps"]:
            st = status.get(m["slug"])
            if st and st.get("file") and m["file"] and version(m["file"])[1] > version(st["file"])[1]:
                st["update"] = True
    return status
