#!/usr/bin/env python3
"""Kiwix Library: an Apple Books-style front end for kiwix-serve.

- Serves a Home / Search / Library UI (home.html) and a Book Store
  (library.html) built on the kiwix-serve OPDS catalogue.
- Proxies everything else to kiwix-serve (KIWIX_UPSTREAM); the stock
  Kiwix page stays available at /classic.
- The Book Store browses library.kiwix.org and downloads chosen ZIM files
  straight into ZIM_DIR, verifies their SHA-256 from the Kiwix metalink and
  registers them in library.xml (kiwix-serve runs with --monitorLibrary).
- Books can be renamed (display title only), downloaded, or removed, and
  newer versions of installed books are fetched automatically.

- The Podcast Store browses the rss.com community directory, or takes any
  pasted RSS feed URL, and turns a podcast into an offline ZIM (podcasts.py).
- EPUBs you own can be uploaded (POST /nas-library/api/epub); epub.py turns
  each into a ZIM with zimwriterfs, read with a Books-style reader (reader.html).
- Uploaded originals can be kept in a folder, and an existing folder of EPUBs can be
  added automatically (folders.py); files in it are only read.
- Your own sidebar links (links.py) open other pages in a new tab or inside the
  library; the NAS reads each page once on save, for its title, icon and whether
  it may be embedded.
- The Map Store (maps.html, maps.py) lists StreetZim's offline OpenStreetMap
  maps and downloads them from archive.org, checked against its SHA-1.

The Book Store only contacts Kiwix's own servers and mirrors; the Podcast Store
only contacts rss.com, plus the public hosts of any feed you paste; the Map Store only contacts
streetzim.web.app and archive.org. Files are only deleted when you remove a book, or when
an update, a rebuilt podcast, a re-added EPUB or a newer map replaces an older version.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import epub
import folders
import links
import maps
import podcasts

ZIM_DIR = os.environ.get("ZIM_DIR", "/zims")
LIBRARY = os.path.join(ZIM_DIR, "library.xml")
DL_DIR = os.path.join(ZIM_DIR, ".downloads")
UPSTREAM = os.environ.get("KIWIX_UPSTREAM", "kiwix:8080")
CATALOG = "https://library.kiwix.org"
PORT = int(os.environ.get("PORT", "8080"))
UA = "nas-kiwix-library/1.0"
# Where a .zim may be fetched from (catalogue metalinks and their mirrors).
ALLOWED_META_HOSTS = {"lb.download.kiwix.org", "download.kiwix.org", "mirror.download.kiwix.org"}
# Faster mirrors first; any other mirror from the metalink is used after these.
PREFERRED = ["mirrors.dotsrc.org", "www.mirrorservice.org", "ftp.nluug.nl", "ftp.fau.de"]

NS = {"a": "http://www.w3.org/2005/Atom"}
ML = "{urn:ietf:params:xml:ns:metalink}"

lib_lock = threading.Lock()
jobs = {}  # filename -> dict
jobs_lock = threading.Lock()


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- library.xml
def library_books():
    """Return set of zim basenames registered in library.xml."""
    try:
        root = ET.parse(LIBRARY).getroot()
    except Exception:
        return set()
    return {os.path.basename(b.get("path", "")) for b in root.iter("book")}


def manage_add(path):
    with lib_lock:
        subprocess.run(["kiwix-manage", LIBRARY, "add", path], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def sync_library():
    """Register any finished .zim in ZIM_DIR that library.xml doesn't know."""
    os.makedirs(DL_DIR, exist_ok=True)
    # forget books whose file was deleted from the folder by hand
    try:
        root = ET.parse(LIBRARY).getroot()
        for b in root.iter("book"):
            if not os.path.exists(os.path.join(ZIM_DIR, os.path.basename(b.get("path", "")))):
                with lib_lock:
                    subprocess.run(["kiwix-manage", LIBRARY, "remove", b.get("id")],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print("unregistered missing", b.get("path"), flush=True)
    except Exception:
        pass
    known = library_books()
    for f in sorted(os.listdir(ZIM_DIR)):
        if f.endswith(".zim") and f not in known:
            try:
                manage_add(os.path.join(ZIM_DIR, f))
                print("registered", f, flush=True)
            except subprocess.CalledProcessError as e:
                print("could not register", f, e.stderr.decode(errors="ignore"), flush=True)
    if not os.path.exists(LIBRARY):
        with open(LIBRARY, "w") as fh:
            fh.write('<library version="20110515"></library>\n')


def on_nas():
    return {f for f in os.listdir(ZIM_DIR) if f.endswith(".zim")}


# ---- Library management: custom titles, remove, download to this device ----
TITLES = os.path.join(ZIM_DIR, ".titles.json")   # keyed by base name, so a rename survives auto-updates


def base_of(fname):
    m = re.match(r"^(?P<base>.+)_(\d{4}-\d{2}[a-z]?)\.zim$", fname) or \
        re.match(r"^(?P<base>osm-.+)-(\d{4}-\d{2}-\d{2}[a-z]?)\.zim$", fname)  # StreetZim maps
    return m.group("base") if m else fname[:-4]


def load_titles():
    try:
        return json.load(open(TITLES))
    except Exception:
        return {}


def my_books():
    """id -> {file, base, size, added, title} for every book on the NAS."""
    out, titles, originals = {}, load_titles(), epub_folders.originals()
    try:
        root = ET.parse(LIBRARY).getroot()
    except Exception:
        return out
    for b in root.iter("book"):
        f = os.path.basename(b.get("path", ""))
        p = os.path.join(ZIM_DIR, f)
        if not os.path.exists(p):
            continue
        st = os.stat(p)
        out[b.get("id")] = {"file": f, "base": base_of(f), "size": st.st_size, "added": int(st.st_mtime),
                            "title": titles.get(base_of(f), ""), "original": base_of(f) in originals}
    return out


def book_by_id(bid):
    b = my_books().get(bid)
    if not b:
        raise ValueError("That book is not on the NAS")
    return b


def rename_book(bid, title):
    b = book_by_id(bid)
    t = load_titles()
    title = (title or "").strip()[:200]
    if title:
        t[b["base"]] = title
    else:
        t.pop(b["base"], None)
    tmp = TITLES + ".tmp"
    json.dump(t, open(tmp, "w"), indent=1)
    os.replace(tmp, TITLES)


def remove_book(bid):
    b = book_by_id(bid)
    path = os.path.join(ZIM_DIR, b["file"])
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(ZIM_DIR) or not path.endswith(".zim"):
        raise ValueError("Refusing to delete outside the library folder")
    with lib_lock:
        subprocess.run(["kiwix-manage", LIBRARY, "remove", bid], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    time.sleep(3)  # let kiwix-serve drop the book before the file goes
    epub_folders.book_removed(b["base"])
    os.remove(path)
    print("removed by user", b["file"], flush=True)


# ---------------------------------------------------------------- catalogue
_cache = {}
SORTS = {
    "newest": (lambda x: x["date"], True),
    "largest": (lambda x: x["size"], True),
    "smallest": (lambda x: x["size"], False),
    "articles": (lambda x: int(x["articles"] or 0), True),
    "title": (lambda x: x["title"].lower(), False),
}


def search(params):
    sort = params.get("sort", "")
    start, count = int(params.get("start", "0")), int(params.get("count", "40"))
    q = {}
    for k in ("q", "lang", "category"):
        if params.get(k):
            q[k] = params[k]
    if sort not in SORTS:
        q.update(count=count, start=start)
        return _entries(q)
    # Kiwix's catalogue can't sort, so fetch every match once (cached 10 min) and sort here.
    key = tuple(sorted(q.items()))
    hit = _cache.get(key)
    if not hit or time.time() - hit[0] > 600:
        hit = (time.time(), _entries({**q, "count": 100000, "start": 0})["items"])
        _cache[key] = hit
    keyf, rev = SORTS[sort]
    items = sorted(hit[1], key=keyf, reverse=rev)
    # refresh on-NAS / download status for the page being returned
    have = on_nas()
    with jobs_lock:
        active = {k: v["state"] for k, v in jobs.items()}
    page = [dict(x, status="on_nas" if x["file"] in have else active.get(x["file"], "")) for x in items[start:start + count]]
    return {"total": len(items), "items": page}


def _entries(q):
    xml = fetch(CATALOG + "/catalog/v2/entries?" + urllib.parse.urlencode(q), timeout=90)
    root = ET.fromstring(xml)
    have = on_nas()
    with jobs_lock:
        active = {k: v["state"] for k, v in jobs.items()}
    out = []
    for e in root.findall("a:entry", NS):
        acq = None
        icon = None
        for l in e.findall("a:link", NS):
            if l.get("rel") == "http://opds-spec.org/acquisition/open-access":
                acq = l
            elif l.get("rel") == "http://opds-spec.org/image/thumbnail":
                icon = l.get("href")
        if acq is None:
            continue
        url = acq.get("href")
        fname = os.path.basename(urllib.parse.urlparse(url).path).removesuffix(".meta4")
        out.append({
            "title": e.findtext("a:title", "", NS),
            "summary": e.findtext("a:summary", "", NS),
            "lang": e.findtext("a:language", "", NS),
            "category": e.findtext("a:category", "", NS),
            "flavour": e.findtext("a:flavour", "", NS),
            "date": (e.findtext("a:updated", "", NS) or "")[:10],
            "articles": e.findtext("a:articleCount", "", NS),
            "size": int(acq.get("length") or 0),
            "url": url,
            "file": fname,
            "icon": icon,
            "status": "on_nas" if fname in have else active.get(fname, ""),
        })
    total = int(root.findtext("{http://www.w3.org/2005/Atom}totalResults") or len(out))
    return {"total": total, "items": out}


def lists():
    def titles(path):
        root = ET.fromstring(fetch(CATALOG + path))
        res = []
        for e in root.findall("a:entry", NS):
            t = e.findtext("a:title", "", NS)
            code = e.findtext("{http://purl.org/dc/terms/}language") or t
            n = e.findtext("{http://purl.org/syndication/thread/1.0}count")
            res.append({"code": code, "name": t, "count": n})
        return res
    return {"languages": titles("/catalog/v2/languages"),
            "categories": titles("/catalog/v2/categories")}


# ---------------------------------------------------------------- downloads
def parse_meta4(url):
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in ALLOWED_META_HOSTS or not u.path.startswith("/zim/") \
            or not u.path.endswith(".zim.meta4"):
        raise ValueError("not a Kiwix catalogue link")
    root = ET.fromstring(fetch(url))
    f = root.find(ML + "file")
    name = f.get("name")
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.zim", name or ""):
        raise ValueError("bad file name")
    size = int(f.findtext(ML + "size"))
    sha = next((h.text for h in f.findall(ML + "hash") if h.get("type") == "sha-256"), None)
    mirrors = [x.text.strip() for x in f.findall(ML + "url") if x.text and x.text.startswith("https://")]
    rank = lambda m: next((i for i, p in enumerate(PREFERRED) if urllib.parse.urlparse(m).hostname == p), 99)
    mirrors.sort(key=rank)
    return name, size, sha, mirrors


def set_job(name, **kw):
    with jobs_lock:
        jobs.setdefault(name, {}).update(kw)


def download(name, size, sha, mirrors, after=None):
    part = os.path.join(DL_DIR, name + ".part")
    final = os.path.join(ZIM_DIR, name)
    complete = False
    try:
        for m in mirrors:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            if complete or (size and have >= size):
                break
            set_job(name, state="downloading", mirror=urllib.parse.urlparse(m).hostname)
            try:
                req = urllib.request.Request(m, headers={"User-Agent": UA, "Range": f"bytes={have}-"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    if have and r.status != 206:
                        have = 0  # mirror ignored Range: start over
                    with open(part, "ab" if have else "wb") as fh:
                        last = time.time(); done_at_last = have
                        while True:
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            fh.write(chunk); have += len(chunk)
                            now = time.time()
                            if now - last >= 2:
                                set_job(name, done=have, speed=(have - done_at_last) / (now - last))
                                last = now; done_at_last = have
                set_job(name, done=have)
                complete = size is None or have == size
                if size is None:
                    set_job(name, size=have)
            except Exception as e:  # try next mirror, resuming
                print("mirror failed", m, e, flush=True)
                continue
        if not os.path.exists(part) or (size and os.path.getsize(part) != size) or not (complete or size):
            raise RuntimeError("download incomplete")
        size = os.path.getsize(part)
        set_job(name, state="verifying", speed=0)
        if sha:
            algo, _, want = sha.rpartition(":")  # "sha1:<hex>" (archive.org) or a bare SHA-256 (Kiwix)
            h = hashlib.new(algo or "sha256")
            with open(part, "rb") as fh:
                for chunk in iter(lambda: fh.read(8 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != want.lower():
                os.remove(part)
                raise RuntimeError("checksum mismatch, file removed")
        else:
            with open(part, "rb") as fh:
                if fh.read(4) != b"ZIM\x04":
                    os.remove(part)
                    raise RuntimeError("that link is not a ZIM file, removed")
        shutil.move(part, final)
        manage_add(final)
        set_job(name, state="done", done=size)
        if after:
            after(name)
    except Exception as e:
        set_job(name, state="error", error=str(e))


def resolve_direct(url):
    """A pasted https://.../name.zim link. Kiwix files (any mirror) get the
    official metalink so they are checksum-verified; other sites are fetched
    as-is and only checked to be a real ZIM file."""
    u = urllib.parse.urlparse(url.strip())
    name = os.path.basename(urllib.parse.unquote(u.path))
    if u.scheme != "https" or not u.hostname or not re.fullmatch(r"[A-Za-z0-9._-]+\.zim", name):
        raise ValueError("paste an https:// link that ends in .zim")
    if "/zim/" in u.path:
        meta = "https://download.kiwix.org" + u.path[u.path.index("/zim/"):] + ".meta4"
        try:
            n, size, sha, mirrors = parse_meta4(meta)
            if n == name:
                return name, size, sha, mirrors + ([url] if url not in mirrors else [])
        except Exception:
            pass  # not a Kiwix file; fall through
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        size = int(r.headers.get("Content-Length") or 0) or None
    return name, size, None, [url]


def start_download(url, wait=False):
    if url.strip().endswith(".meta4"):
        name, size, sha, mirrors = parse_meta4(url)
    else:
        name, size, sha, mirrors = resolve_direct(url)
    return queue_download(name, size, sha, mirrors, wait)


def queue_download(name, size, sha, mirrors, wait=False, after=None):
    if not mirrors:
        raise ValueError("no mirrors listed")
    if os.path.exists(os.path.join(ZIM_DIR, name)):
        return name, "already on NAS"
    free = shutil.disk_usage(ZIM_DIR).free
    if size and free < size * 1.05:
        raise ValueError("not enough free space on the NAS")
    with jobs_lock:
        if jobs.get(name, {}).get("state") in ("queued", "downloading", "verifying"):
            return name, "already downloading"
        jobs[name] = {"state": "queued", "size": size or 0, "done": 0, "speed": 0, "error": ""}
    if wait:
        download(name, size, sha, mirrors, after)
        return name, jobs.get(name, {}).get("state")
    threading.Thread(target=download, args=(name, size, sha, mirrors, after), daemon=True).start()
    return name, "started"


# ---------------------------------------------------------------- auto-update
STATE = os.path.join(ZIM_DIR, ".updater.json")
UPDATE_EVERY = 7 * 24 * 3600
VERSION_RE = re.compile(r"^(?P<base>.+)_(?P<ver>\d{4}-\d{2}[a-z]?)\.zim$")
upd_lock = threading.Lock()
upd = {"last_check": 0, "running": False, "log": []}


def load_state():
    try:
        upd.update(json.load(open(STATE)))
    except Exception:
        pass
    upd["running"] = False


def save_state():
    tmp = STATE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({k: v for k, v in upd.items() if k != "running"}, fh)
    os.replace(tmp, STATE)


def note(msg):
    print("updater:", msg, flush=True)
    upd["log"] = ([{"t": int(time.time()), "msg": msg}] + upd["log"])[:50]
    save_state()


def library_id(fname):
    try:
        root = ET.parse(LIBRARY).getroot()
    except Exception:
        return None
    for b in root.iter("book"):
        if os.path.basename(b.get("path", "")) == fname:
            return b.get("id")
    return None


def run_update():
    """Check every ZIM on the NAS against the catalogue; replace older ones."""
    if not upd_lock.acquire(blocking=False):
        return
    upd["running"] = True
    try:
        latest = {}  # base name -> (file, meta4 url)
        for x in _entries({"count": 100000, "start": 0})["items"]:
            m = VERSION_RE.match(x["file"])
            if m:
                latest[m["base"]] = (x["file"], x["url"], m["ver"])
        updated = 0
        for f in sorted(on_nas()):
            m = VERSION_RE.match(f)
            if not m or m["base"] not in latest:
                continue
            new_file, url, new_ver = latest[m["base"]]
            if new_ver <= m["ver"] or new_file == f:
                continue
            note(f"New version found: {new_file} (replacing {f})")
            name, state = start_download(url, wait=True)
            new_path = os.path.join(ZIM_DIR, new_file)
            if not (os.path.exists(new_path) and library_id(new_file)):
                note(f"Update of {f} failed ({jobs.get(new_file, {}).get('error') or state}); old version kept")
                continue
            # new version is verified and live: take the old one out of Kiwix, then delete it
            old_id = library_id(f)
            if old_id:
                with lib_lock:
                    subprocess.run(["kiwix-manage", LIBRARY, "remove", old_id], check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(15)  # let kiwix-serve reload the library before the file disappears
            os.remove(os.path.join(ZIM_DIR, f))
            note(f"Updated {f} -> {new_file}; old version deleted")
            updated += 1
        try:
            for slug, old in maps.updates(on_nas()):
                note(f"New StreetZim map found for {old}")
                name, state = start_map(slug, wait=True)
                if os.path.exists(os.path.join(ZIM_DIR, name)) and library_id(name):
                    note(f"Updated {old} -> {name}; old version deleted")
                    updated += 1
                else:
                    note(f"Update of {old} failed ({jobs.get(name, {}).get('error') or state}); old version kept")
        except Exception as e:
            note(f"Map check failed: {e}")
        upd["last_check"] = int(time.time())
        note(f"Check finished: {updated} book(s) updated" if updated else "Check finished: everything is up to date")
    except Exception as e:
        note(f"Check failed: {e}")
    finally:
        upd["running"] = False
        save_state()
        upd_lock.release()


def updater_loop():
    time.sleep(120)
    while True:
        try:
            sync_library()  # pick up files added or removed by hand
        except Exception as e:
            print("sync failed", e, flush=True)
        if time.time() - upd.get("last_check", 0) >= UPDATE_EVERY:
            run_update()
        time.sleep(3600)


# ---------------------------------------------------------------- podcasts and EPUBs
def register_build(path, replaced=()):
    """Add a ZIM we built (podcast or EPUB); retire older builds of the same book."""
    manage_add(path)
    retire(replaced)


def retire(replaced):
    """Take older versions out of Kiwix, then delete their files."""
    for f in replaced:
        old_id = library_id(f)
        if old_id:
            with lib_lock:
                subprocess.run(["kiwix-manage", LIBRARY, "remove", old_id],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(15)  # let kiwix-serve reload before the old file goes
        try:
            os.remove(os.path.join(ZIM_DIR, f))
            print("replaced older build", f, flush=True)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- maps (StreetZim)
def start_map(slug, wait=False):
    """Download a StreetZim map; once it is verified and live, older versions of it go."""
    name, size, sha, mirrors = maps.resolve(slug)

    def after(new):
        old = [f for f in on_nas() if f != new and (maps.version(f) or ("",))[0] == slug]
        if old:
            retire(old)
    return queue_download(name, size, sha, mirrors, wait, after)


def map_status():
    """slug -> {file, state, done, size, error} for maps on the NAS or downloading."""
    out = {s: {"file": f, "state": "on_nas"} for s, f in maps.on_nas(on_nas()).items()}
    with jobs_lock:
        for name, j in jobs.items():
            v = maps.version(name)
            if v and j.get("state") != "done":
                out[v[0]] = dict(out.get(v[0], {}), job=name, **{k: j.get(k) for k in ("state", "done", "size", "speed", "error")})
    return out


podcasts.init(DL_DIR)
builder = podcasts.Builder(ZIM_DIR, DL_DIR, set_job, register_build)


def set_title_for(fname, title):
    t = load_titles()
    t[base_of(fname)] = title[:200]
    tmp = TITLES + ".tmp"
    json.dump(t, open(tmp, "w"), indent=1)
    os.replace(tmp, TITLES)


converter = epub.Converter(ZIM_DIR, DL_DIR, set_job, register_build, set_title_for)


def busy_epubs():
    """Base names of EPUBs being converted right now."""
    with jobs_lock:
        return {base_of(n) for n, j in jobs.items() if j.get("kind") == "epub" and j.get("state") not in ("done", "error")}


epub_folders = folders.Folders(ZIM_DIR, converter, on_nas, base_of, busy_epubs)


def receive_epub(handler):
    """Stream an uploaded EPUB to disk and start converting it."""
    n = int(handler.headers.get("Content-Length") or 0)
    if n <= 0:
        raise ValueError("Nothing was uploaded")
    if n > epub.MAX_UPLOAD:
        raise ValueError("That file is bigger than 1 GB")
    if shutil.disk_usage(ZIM_DIR).free < 3 * n + (200 << 20):
        raise ValueError("Not enough free space on the NAS")
    name = urllib.parse.unquote(handler.headers.get("X-Filename") or "book.epub")
    path = converter.upload_path()
    left = n
    with open(path, "wb") as fh:
        while left:
            chunk = handler.rfile.read(min(left, 1 << 20))
            if not chunk:
                break
            fh.write(chunk)
            left -= len(chunk)
    if left:
        os.remove(path)
        raise ValueError("The upload was cut off")
    with open(path, "rb") as fh:
        if fh.read(4) != b"PK\x03\x04":
            os.remove(path)
            raise ValueError(f"{name} is not an EPUB file")
    try:
        book, base = epub.peek(path)
    except Exception:
        os.remove(path)
        raise
    warning = epub_folders.uploaded(path, book, base)
    fname, book = converter.start(path, name)
    return {"file": fname, "title": book["title"], "author": book["author"], "warning": warning}


def podcast_status(slug):
    """'on_nas' / job state / '' for one show."""
    pre = podcasts.zim_prefix(slug)
    if any(f.startswith(pre) for f in on_nas()):
        st = "on_nas"
    else:
        st = ""
    with jobs_lock:
        for k, v in jobs.items():
            if k.startswith(pre) and v.get("state") not in ("done",):
                st = v.get("state", "") if v.get("state") != "error" or not st else st
    return st


def with_status(items):
    return [dict(x, status=podcast_status(x["slug"])) for x in items]


# ---------------------------------------------------------------- HTTP
BUTTON = ('<a href="/nas-library/" style="position:fixed;right:18px;bottom:18px;z-index:9999;'
          'background:#2a7ae2;color:#fff;padding:12px 18px;border-radius:24px;font:600 15px sans-serif;'
          'text-decoration:none;box-shadow:0 2px 10px rgba(0,0,0,.3)">&#8681; Get more from library.kiwix.org</a>')
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "content-length", "content-encoding"}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        p = dict(urllib.parse.parse_qsl(u.query))
        try:
            page = {"/": "home.html", "/index.html": "home.html",
                    "/nas-library": "library.html", "/nas-library/": "library.html",
                    "/nas-library/podcasts": "podcasts.html", "/nas-library/podcasts/": "podcasts.html",
                    "/nas-library/maps": "maps.html", "/nas-library/maps/": "maps.html",
                    "/nas-library/books.css": "books.css", "/nas-library/books.js": "books.js",
                    "/nas-library/epubfolders.js": "epubfolders.js"}.get(u.path)
            if page:
                b = open(os.path.join(os.path.dirname(__file__), page), "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", {"css": "text/css", "js": "text/javascript"}.get(page.rsplit(".", 1)[1], "text/html") + "; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers(); return self.wfile.write(b)
            if u.path == "/classic":
                self.path = "/" + ("?" + u.query if u.query else "")
            if u.path == "/nas-library/api/search":
                return self.send_json(search(p))
            if u.path == "/nas-library/api/lists":
                return self.send_json(lists())
            if u.path == "/nas-library/api/status":
                with jobs_lock:
                    return self.send_json({"jobs": jobs, "free": shutil.disk_usage(ZIM_DIR).free,
                                           "epub_folder": epub_folders.progress,
                                           "updater": {**upd, "next_check": upd.get("last_check", 0) + UPDATE_EVERY}})
            if u.path == "/nas-library/api/epub-folders":
                return self.send_json(epub_folders.public(with_tree=p.get("folders") == "1"))
            m = re.fullmatch(r"/nas-library/api/epub-original/([0-9a-f-]+)", u.path)
            if m:
                path = epub_folders.originals().get(book_by_id(m.group(1))["base"])
                if not path:
                    return self.send_json({"error": "The original EPUB of this book isn't available"}, 404)
                with open(path, "rb") as fh:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/epub+zip")
                    self.send_header("Content-Length", str(os.fstat(fh.fileno()).st_size))
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''"
                                     + urllib.parse.quote(os.path.basename(path), safe="", errors="replace"))
                    self.end_headers()
                    try:
                        shutil.copyfileobj(fh, self.wfile, 4 << 20)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                return
            if u.path == "/nas-library/api/links":
                return self.send_json({"links": links.public()})
            if u.path.startswith("/nas-library/api/links/icon/"):
                try:
                    b, ctype = links.icon(u.path.rsplit("/", 1)[1])
                except (KeyError, OSError):
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "max-age=604800")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers(); return self.wfile.write(b)
            if u.path == "/nas-library/api/mybooks":
                return self.send_json(my_books())
            if u.path == "/nas-library/api/maps":
                return self.send_json({"tiers": maps.catalog(), "status": maps.mark_updates(map_status()),
                                       "free": shutil.disk_usage(ZIM_DIR).free})
            if u.path.startswith("/nas-library/api/podcasts/"):
                return self.podcast_get(u.path.rsplit("/", 1)[1], p)
            m = re.fullmatch(r"/nas-library/api/file/([0-9a-f-]+)", u.path)
            if m:
                b = book_by_id(m.group(1))
                path = os.path.join(ZIM_DIR, b["file"])
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(b["size"]))
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % b["file"].replace('"', ""))
                self.end_headers()
                with open(path, "rb") as fh:
                    try:
                        shutil.copyfileobj(fh, self.wfile, 4 << 20)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                return
            if u.path.startswith("/nas-library/icon/"):
                path = u.path[len("/nas-library/icon"):]
                if not re.fullmatch(r"/catalog/v2/illustration/[0-9a-f-]+/", path):
                    return self.send_error(404)
                b = fetch(CATALOG + path + "?size=48")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "max-age=86400")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers(); return self.wfile.write(b)
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)
        return self.proxy("GET")

    def podcast_get(self, what, p):
        if what == "home":
            h = podcasts.home()
            return self.send_json(dict(h, trending=with_status(h["trending"]), top=with_status(h["top"]), feeds=with_status(podcasts.feeds())))
        if what == "category":
            return self.send_json({"items": with_status(podcasts.category(p.get("slug", ""), p.get("page", "1")))})
        if what == "search":
            return self.send_json({"items": with_status(podcasts.search(p.get("q", "")))})
        if what == "show":
            s = podcasts.show_public(p.get("slug", ""))
            return self.send_json(dict(s, status=podcast_status(s["slug"])))
        if what == "img":
            url = p.get("u", "")
            b = podcasts.image(url)
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if b[:4] == b"\x89PNG" else "image/jpeg")
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers(); return self.wfile.write(b)
        return self.send_error(404)

    def do_HEAD(self):
        return self.proxy("HEAD")

    def do_POST(self):
        if self.path == "/nas-library/api/check-updates":
            threading.Thread(target=run_update, daemon=True).start()
            return self.send_json({"message": "started"})
        if self.path in ("/nas-library/api/rename", "/nas-library/api/remove"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path.endswith("rename"):
                    rename_book(body.get("id", ""), body.get("title", ""))
                else:
                    remove_book(body.get("id", ""))
                return self.send_json({"ok": True})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path.startswith("/nas-library/api/links/"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
                origin = self.headers.get("Origin") or "http://" + (self.headers.get("Host") or "")
                what = self.path.rsplit("/", 1)[1]
                if what == "check":
                    info = links.check(body.get("url", ""), origin)
                    return self.send_json({k: info[k] for k in ("url", "reachable", "embeddable", "reason", "title")})
                if what == "save":
                    return self.send_json({"link": links.save(body, origin), "links": links.public()})
                if what == "remove":
                    links.remove(body.get("id", ""))
                    return self.send_json({"links": links.public()})
                if what == "move":
                    return self.send_json({"links": links.move(body.get("id", ""), int(body.get("step") or 0))})
                return self.send_error(404)
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/epub-folders":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self.send_json(epub_folders.save(json.loads(self.rfile.read(min(n, 10000)) or b"{}")))
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/podcasts/feed":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
                return self.send_json({"slug": podcasts.add_feed(body.get("url", ""))})
            except Exception as e:
                return self.send_json({"error": f"Could not read that feed: {e}"}, 400)
        if self.path == "/nas-library/api/maps/get":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                slug = json.loads(self.rfile.read(min(n, 10000)) or b"{}").get("slug", "")
                name, msg = start_map(slug)
                return self.send_json({"file": name, "message": msg})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/epub":
            try:
                return self.send_json(receive_epub(self))
            except Exception as e:
                self.close_connection = True  # the rest of a refused upload is not read
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/podcasts/feed/remove":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
                podcasts.remove_feed(body.get("slug", ""))
                return self.send_json({"ok": True})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/podcasts/get":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                name = builder.start(body.get("slug", ""), int(body.get("limit") or 0), body.get("color", ""))
                return self.send_json({"file": name, "message": "started"})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        if self.path == "/nas-library/api/download":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                url = json.loads(self.rfile.read(n) or b"{}").get("url", "")
                name, msg = start_download(url)
                return self.send_json({"file": name, "message": msg})
            except Exception as e:
                return self.send_json({"error": str(e)}, 400)
        return self.proxy("POST")

    def proxy(self, method):
        body = None
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | {"host", "accept-encoding"}}
        headers["Accept-Encoding"] = "identity"
        conn = http.client.HTTPConnection(UPSTREAM, timeout=120)
        try:
            conn.request(method, self.path, body=body, headers=headers)
            r = conn.getresponse()
        except Exception:
            self.send_error(502, "Kiwix is starting, try again in a moment")
            return
        path = urllib.parse.urlparse(self.path).path
        ctype = r.getheader("Content-Type", "")
        inject = method == "GET" and r.status == 200 and path in ("/", "/index.html") and "text/html" in ctype
        self.send_response(r.status, r.reason)
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        if inject:
            data = r.read().replace(b"</body>", BUTTON.encode() + b"</body>", 1)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)
        elif method == "HEAD":
            if r.getheader("Content-Length"):
                self.send_header("Content-Length", r.getheader("Content-Length"))
            self.end_headers()
        else:
            length = r.getheader("Content-Length")
            if length is not None:
                self.send_header("Content-Length", length)
                self.end_headers()
                try:
                    shutil.copyfileobj(r, self.wfile, 1 << 16)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                data = r.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
        conn.close()


if __name__ == "__main__":
    sync_library()
    load_state()
    threading.Thread(target=updater_loop, daemon=True).start()
    threading.Thread(target=epub_folders.loop, daemon=True).start()
    # leftover partial downloads from a restart can be resumed by clicking Download again
    print(f"listening on {PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
