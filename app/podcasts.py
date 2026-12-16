"""Podcast Store: browse the rss.com community directory and turn a podcast
into an offline ZIM (episode pages with an audio player) for kiwix-serve.

rss.com has no public directory API, so the store reads its public community
pages and each show's public RSS feed. For directory shows only rss.com hosts are
contacted, plus the CDN rss.com itself redirects episode downloads to.

Any other podcast can be added by pasting its RSS feed URL into the search box.
Those feeds, their covers and their episodes may live on any host, but only on
public internet addresses: every hop (redirects included) is checked so the NAS
never fetches something on the home network for a pasted URL.
"""
import hashlib
import html
import io
import json
import os
import re
import shutil
import socket
import ipaddress
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

SITE = "https://rss.com"
FEED = "https://media.rss.com/{slug}/feed.xml"
BROWSER_UA = "Mozilla/5.0 (compatible; kiwix-library podcast store)"
ALLOWED_HOSTS = ("rss.com",)  # rss.com and its subdomains (img., media., content.)
# rss.com serves episode audio through its CDN partner; downloads may be redirected there.
CDN_HOSTS = ("rsscom.pdn.tritondigital.com",)
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,120}")

# ISO 639-1 -> 639-3 for the ZIM Language metadata
LANG3 = {"en": "eng", "pt": "por", "es": "spa", "fr": "fra", "de": "deu", "it": "ita", "nl": "nld", "pl": "pol",
         "ru": "rus", "ja": "jpn", "zh": "zho", "ar": "ara", "el": "ell", "fa": "fas", "tr": "tur", "sv": "swe",
         "da": "dan", "no": "nor", "nb": "nob", "fi": "fin", "cs": "ces", "hu": "hun", "ro": "ron", "uk": "ukr",
         "he": "heb", "hi": "hin", "id": "ind", "ko": "kor", "vi": "vie", "th": "tha", "ca": "cat", "ga": "gle",
         "cy": "cym", "bg": "bul", "hr": "hrv", "sk": "slk", "sl": "slv", "sr": "srp", "lt": "lit", "lv": "lav", "et": "est"}

FEED_SLUG_RE = re.compile(r"feed-[0-9a-f]{12}")
MAX_FEED = 50 << 20  # bytes; refuse bigger feeds

_cache = {}
_cache_lock = threading.Lock()
_feeds = {}  # slug -> {"url", "title", "author", "cover"} for pasted RSS feeds
_feeds_path = None
_feeds_lock = threading.Lock()


def allowed(url):
    h = (urllib.parse.urlparse(url).hostname or "").lower()
    return urllib.parse.urlparse(url).scheme == "https" and any(h == d or h.endswith("." + d) for d in ALLOWED_HOSTS)


def allowed_redirect(url):
    u = urllib.parse.urlparse(url)
    return allowed(url) or (u.scheme == "https" and (u.hostname or "").lower() in CDN_HOSTS)


def get(url, timeout=30):
    if not allowed(url):
        raise ValueError("only rss.com addresses are allowed")
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- any public feed
def public_url(url):
    """http(s) URL whose host resolves only to public internet addresses."""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            return False
    return bool(infos)


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public_url(newurl):
            raise ValueError("the feed redirected to an address that is not on the public internet")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_public = urllib.request.build_opener(_PublicRedirects)


def open_public(url, timeout=30):
    if not public_url(url):
        raise ValueError("only public internet addresses are allowed")
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
    return _public.open(req, timeout=timeout)


def get_public(url, timeout=30, limit=MAX_FEED):
    with open_public(url, timeout) as r:
        b = r.read(limit + 1)
    if len(b) > limit:
        raise ValueError("that file is too large")
    return b


def is_feed(slug):
    return bool(FEED_SLUG_RE.fullmatch(slug or ""))


def init(store_dir):
    """Load the list of pasted feeds kept next to the downloads."""
    global _feeds_path
    os.makedirs(store_dir, exist_ok=True)
    _feeds_path = os.path.join(store_dir, "podcast-feeds.json")
    try:
        with open(_feeds_path) as fh:
            data = json.load(fh)
        _feeds.update({k: v for k, v in data.items() if is_feed(k) and isinstance(v, dict) and v.get("url")})
    except FileNotFoundError:
        pass
    except Exception as e:
        print("could not read", _feeds_path, e, flush=True)


def _save_feeds():
    if not _feeds_path:
        return
    tmp = _feeds_path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(_feeds, fh, indent=1)
    os.replace(tmp, _feeds_path)


def normalize_feed_url(url):
    url = (url or "").strip()
    if url.lower().startswith("feed:"):
        url = url[5:].lstrip("/")
        url = url if re.match(r"(?i)https?://", url) else "https://" + url
    if not re.match(r"(?i)https?://", url):
        url = "https://" + url
    u = urllib.parse.urlparse(url)
    if not u.hostname or " " in url or len(url) > 2000:
        raise ValueError("that does not look like a feed address")
    return urllib.parse.urlunparse(u._replace(fragment=""))


def add_feed(url):
    """Check a pasted RSS feed, remember it, and return its slug."""
    url = normalize_feed_url(url)
    slug = "feed-" + hashlib.sha1(url.encode()).hexdigest()[:12]
    with _cache_lock:
        _cache.pop(("show", slug), None)
    with _feeds_lock:
        _feeds.setdefault(slug, {"url": url})
    try:
        s = show(slug)
    except Exception:
        with _feeds_lock:
            if not _feeds[slug].get("title"):
                _feeds.pop(slug, None)
        raise
    with _feeds_lock:
        _feeds[slug] = {"url": url, "title": s["title"], "author": s["author"], "cover": s["cover"]}
        _save_feeds()
    return slug


def remove_feed(slug):
    """Forget a pasted feed. ZIMs already made from it stay in the library."""
    if not is_feed(slug):
        raise ValueError("that is not one of your feeds")
    with _feeds_lock:
        if _feeds.pop(slug, None) is None:
            raise ValueError("that feed is not in Your Feeds")
        _save_feeds()
    with _cache_lock:
        _cache.pop(("show", slug), None)


def feeds():
    """Pasted feeds, for the store front."""
    with _feeds_lock:
        return [{"slug": k, "title": v.get("title") or v["url"], "author": v.get("author", ""), "cover": v.get("cover", ""),
                 "cover_big": v.get("cover", "")} for k, v in reversed(list(_feeds.items()))]


def _known_cover(url):
    with _feeds_lock:
        return any(v.get("cover") == url for v in _feeds.values())


def cached(key, ttl, fn):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (time.time(), val)
    return val


def clean(s):
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d)>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s))).strip()


# ---------------------------------------------------------------- directory
def _cards(page):
    out, seen = [], set()
    for m in re.finditer(r'<a [^>]*href="/podcasts/([^/"]+)/"[^>]*>(.*?)</a>', page, re.S):
        slug, inner = m.groups()
        if slug in seen or not SLUG_RE.fullmatch(slug):
            continue
        img = re.search(r'<img src="([^"]+)"', inner)
        ttl = re.search(r"<h6[^>]*>(.*?)</h6>", inner, re.S)
        au = re.search(r"<strong>(.*?)</strong>", inner, re.S)
        if not ttl:
            continue
        seen.add(slug)
        cover = img.group(1) if img else ""
        out.append({"slug": slug, "title": clean(ttl.group(1)), "author": clean(au.group(1)) if au else "",
                    "cover": cover, "cover_big": cover.replace("/264/", "/528/")})
    return out


def categories():
    def load():
        t = get(SITE + "/community/categories/").decode("utf-8", "ignore")
        cats = {}
        for slug, name in re.findall(r'href="/community/categories/([a-z0-9-]+)/"[^>]*>(.*?)</a>', t, re.S):
            name = clean(name)
            if name and slug not in cats:
                cats[slug] = name
        return [{"slug": k, "name": v} for k, v in cats.items()]
    return cached("cats", 86400, load)


def category(slug, page=1):
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("bad category")
    page = max(1, int(page))
    url = f"{SITE}/community/categories/{slug}/" + (f"?page={page}" if page > 1 else "")
    return cached(("cat", slug, page), 3600, lambda: _cards(get(url).decode("utf-8", "ignore")))


def search(q):
    q = (q or "").strip().lower()[:80]
    if not q:
        return []
    url = f"{SITE}/community/explore/?" + urllib.parse.urlencode({"title": q})
    return cached(("q", q), 600, lambda: _cards(get(url).decode("utf-8", "ignore")))


def home():
    """Sections for the store front."""
    def load():
        landing = _cards(get(SITE + "/community/").decode("utf-8", "ignore"))
        cats = categories()
        top, seen = [], set()
        for c in ("true-crime", "comedy", "history", "society-and-culture", "news", "technology", "business", "fiction"):
            try:
                for p in category(c)[:3]:
                    if p["slug"] not in seen:
                        seen.add(p["slug"]); top.append(dict(p, category=c))
            except Exception:
                pass
        return {"trending": landing, "top": top[:15], "categories": cats}
    return cached("home", 3600, load)


# ---------------------------------------------------------------- feeds
def _dur(s):
    s = (s or "").strip()
    if not s:
        return 0
    try:
        parts = [int(float(x)) for x in s.split(":")]
    except ValueError:
        return 0
    n = 0
    for x in parts:
        n = n * 60 + x
    return n


def _int(s):
    try:
        return max(0, int(s or 0))
    except ValueError:
        return 0


def _date(s):
    try:
        return int(parsedate_to_datetime(s).timestamp())
    except Exception:
        return 0


def show(slug):
    pasted = is_feed(slug)
    if pasted:
        with _feeds_lock:
            feed_url = (_feeds.get(slug) or {}).get("url")
        if not feed_url:
            raise ValueError("unknown feed; paste its address again")
    elif not SLUG_RE.fullmatch(slug or ""):
        raise ValueError("bad podcast")
    else:
        feed_url = FEED.format(slug=slug)

    def load():
        raw = get_public(feed_url, timeout=60) if pasted else get(feed_url, timeout=60)
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            raise ValueError("that address is not an RSS feed")
        ch = root.find("channel")
        if ch is None:
            raise ValueError("that address is not an RSS podcast feed")
        img = ch.find(ITUNES + "image")
        cover = img.get("href") if img is not None else (ch.findtext("image/url") or "")
        cover = (cover or "").strip()
        cats = [c.get("text") for c in ch.findall(ITUNES + "category") if c.get("text")]
        eps = []
        for i, it in enumerate(ch.findall("item")):
            enc = it.find("enclosure")
            if enc is None or not enc.get("url") or not (enc.get("type") or "audio/").startswith(("audio/", "video/mp4", "application/octet")):
                continue
            eimg = it.find(ITUNES + "image")
            eps.append({
                "n": i, "title": clean(it.findtext("title")), "date": _date(it.findtext("pubDate")),
                "duration": _dur(it.findtext(ITUNES + "duration")), "size": _int(enc.get("length")),
                "type": enc.get("type") or "audio/mpeg", "url": enc.get("url").strip(),
                "html": it.findtext(CONTENT + "encoded") or it.findtext("description") or "",
                "summary": clean(it.findtext(ITUNES + "summary") or it.findtext("description"))[:400],
                "season": it.findtext(ITUNES + "season") or "", "episode": it.findtext(ITUNES + "episode") or "",
                "image": eimg.get("href") if eimg is not None else "",
            })
        desc_html = ch.findtext(CONTENT + "encoded") or ch.findtext("description") or ""
        host = (urllib.parse.urlparse(feed_url).hostname or "").removeprefix("www.")
        return {
            "slug": slug, "pasted": pasted, "feed": feed_url, "source": host if pasted else "rss.com", "prefix": zim_prefix(slug), "title": clean(ch.findtext("title")), "author": clean(ch.findtext(ITUNES + "author")),
            "description": clean(desc_html), "description_html": desc_html, "cover": cover, "categories": cats,
            "language": (ch.findtext("language") or "en").split("-")[0].lower(), "link": (ch.findtext("link") or "").strip() or (feed_url if pasted else f"{SITE}/podcasts/{slug}/"),
            "explicit": (ch.findtext(ITUNES + "explicit") or "").lower() in ("yes", "true"),
            "episodes": eps, "count": len(eps), "size": sum(e["size"] for e in eps),
            "duration": sum(e["duration"] for e in eps), "latest": max((e["date"] for e in eps), default=0),
        }
    return cached(("show", slug), 900, load)


def show_public(slug):
    s = show(slug)
    return {k: v for k, v in s.items() if k != "description_html"} | {
        "episodes": [{k: v for k, v in e.items() if k != "html"} for e in s["episodes"][:60]]}


def image(url):
    """Fetch a cover through the server (lets the page read its colours)."""
    if allowed(url):
        return cached(("img", url), 3600, lambda: get(url))
    if _known_cover(url):
        return cached(("img", url), 3600, lambda: get_public(url, limit=20 << 20))
    raise ValueError("only podcast covers are fetched")


def fetch_for(s, url, timeout=60):
    """Fetch a file that belongs to a show, under that show's host rules."""
    return get_public(url, timeout, limit=20 << 20) if s.get("pasted") else get(url, timeout)


def url_ok(s, url):
    return public_url(url) if s.get("pasted") else allowed(url)


# ---------------------------------------------------------------- ZIM builder
SANITIZE_TAGS = {"p", "br", "a", "b", "strong", "i", "em", "ul", "ol", "li", "h3", "h4", "blockquote"}


def safe_html(s):
    """Keep simple formatting only; drop scripts, styles, images and attributes (links keep href)."""
    s = re.sub(r"(?is)<(script|style|iframe|object|embed)[^>]*>.*?</\1>", "", s or "")
    def tag(m):
        close, name, attrs = m.group(1), m.group(2).lower(), m.group(3) or ""
        if name not in SANITIZE_TAGS:
            return ""
        if name == "a" and not close:
            h = re.search(r'href\s*=\s*"(https?://[^"]+)"', attrs, re.I)
            return f'<a href="{html.escape(h.group(1))}" rel="noopener">' if h else "<a>"
        return f"<{close}{name}>"
    return re.sub(r"<(/?)([a-zA-Z0-9]+)([^>]*)>", tag, s)


def fmt_dur(sec):
    h, m = divmod(sec // 60, 60)
    return f"{h} hr {m} min" if h else f"{m} min"


def fmt_date(ts):
    return time.strftime("%d %b %Y", time.gmtime(ts)) if ts else ""


CSS = """
:root{--bg:#fff;--t:#1d1d1f;--s:#6e6e73;--l:rgba(0,0,0,.1);--a:#ff9500;--c:#f5f5f7}
@media(prefers-color-scheme:dark){:root{--bg:#1e1e1e;--t:#f5f5f7;--s:#98989d;--l:rgba(255,255,255,.1);--c:#282828}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif}
a{color:var(--a)}.wrap{max-width:860px;margin:0 auto;padding:28px 22px 60px}
header{display:flex;gap:24px;align-items:flex-end;padding:30px 22px;background:var(--hd,#444);color:#fff}
header .in{max-width:860px;margin:0 auto;display:flex;gap:24px;align-items:flex-end;width:100%}
header img{width:180px;height:180px;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.4);flex:none;object-fit:cover}
h1{font:700 30px/1.15 Georgia,"New York",serif;margin:0 0 6px}h2{font:700 20px/1.2 Georgia,serif;margin:30px 0 10px}
.by{opacity:.9}.meta{font-size:13px;opacity:.8;margin-top:6px}
.ep{display:flex;gap:14px;padding:14px 0;border-bottom:1px solid var(--l);align-items:flex-start}
.ep .d{font-size:12px;color:var(--s);text-transform:uppercase;letter-spacing:.03em}.ep b{display:block;margin:2px 0}
.ep .x{color:var(--s);font-size:13.5px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.ep .n{width:44px;flex:none;color:var(--s);font-size:13px;text-align:right;padding-top:16px}
audio{width:100%;margin:12px 0}.notes{background:var(--c);border-radius:12px;padding:16px 20px}
.back{font-size:14px}.foot{margin-top:40px;color:var(--s);font-size:12px}
@media(max-width:600px){header .in{flex-direction:column;align-items:flex-start}header img{width:140px;height:140px}}
"""


def page(title, body, color="#444", root=""):
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title><link rel="stylesheet" href="{root}style.css"></head>'
            f'<body style="--hd:{color}">{body}</body></html>').encode()


def zim_prefix(slug):
    """File name prefix shared by every build of one show."""
    return f"podcast.{slug}_" if is_feed(slug) else f"podcast.rss.com_{slug}_"


def zim_name(slug):
    return f"{zim_prefix(slug)}{time.strftime('%Y-%m')}.zim"


def plan(slug, limit):
    s = show(slug)
    eps = s["episodes"] if not limit else s["episodes"][:int(limit)]
    return s, eps


class Builder:
    """Download a podcast's episodes and write them into a ZIM file."""

    def __init__(self, zim_dir, dl_dir, set_job, register):
        self.zim_dir, self.dl_dir, self.set_job, self.register = zim_dir, dl_dir, set_job, register
        self.lock = threading.Lock()

    def start(self, slug, limit=0, color="#444"):
        s, eps = plan(slug, limit)
        if not eps:
            raise ValueError("this podcast has no episodes to download")
        name = zim_name(slug)
        for suffix in "abcdefghijklmnopqrstuvwxyz":  # rebuilt in the same month: keep the live file until the new one is in
            if not os.path.exists(os.path.join(self.zim_dir, name)):
                break
            name = zim_name(slug)[:-4] + suffix + ".zim"
        need = sum(e["size"] for e in eps)
        if shutil.disk_usage(self.zim_dir).free < need * 2.2 + (200 << 20):
            raise ValueError("not enough free space on the NAS")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color or ""):
            color = "#444444"
        self.set_job(name, state="queued", size=need, done=0, speed=0, error="", title=s["title"], kind="podcast")
        threading.Thread(target=self._run, args=(s, eps, name, color), daemon=True).start()
        return name

    def _run(self, s, eps, name, color):
        with self.lock:
            work = os.path.join(self.dl_dir, "podcast-" + s["slug"])
            try:
                os.makedirs(work, exist_ok=True)
                self._download(s, eps, name, work)
                self.set_job(name, state="building", speed=0, done=0)
                tmp = os.path.join(self.dl_dir, name + ".part")
                self._write(s, eps, name, work, tmp, color)
                final = os.path.join(self.zim_dir, name)
                old = [f for f in os.listdir(self.zim_dir) if f.startswith(zim_prefix(s["slug"])) and f.endswith(".zim")]
                shutil.move(tmp, final)
                self.register(final, replaced=[f for f in old if f != name])
                shutil.rmtree(work, ignore_errors=True)
                self.set_job(name, state="done", done=sum(e["size"] for e in eps))
            except Exception as e:
                print("podcast build failed", name, e, flush=True)
                self.set_job(name, state="error", error=str(e))

    def _download(self, s, eps, name, work):
        done, last, last_done = 0, time.time(), 0
        self.set_job(name, state="downloading")
        for e in eps:
            if not url_ok(s, e["url"]):
                raise ValueError(f"“{e['title']}” is not on a public address; not downloaded" if s.get("pasted")
                                 else "an episode is hosted outside rss.com; not downloaded")
            path = os.path.join(work, f"{e['n']}.audio")
            if os.path.exists(path) and e["size"] and os.path.getsize(path) == e["size"]:
                done += e["size"]; continue
            req = urllib.request.Request(e["url"], headers={"User-Agent": BROWSER_UA})
            for attempt in range(3):
                try:
                    with (open_public(e["url"], 60) if s.get("pasted") else urllib.request.urlopen(req, timeout=60)) as r, open(path, "wb") as fh:
                        if not s.get("pasted") and not allowed_redirect(r.geturl()):
                            raise ValueError("an episode was redirected outside rss.com; not downloaded")
                        got = 0
                        while True:
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            fh.write(chunk); got += len(chunk)
                            now = time.time()
                            if now - last >= 2:
                                self.set_job(name, done=done + got, speed=(done + got - last_done) / (now - last))
                                last, last_done = now, done + got
                    done += got
                    break
                except ValueError:
                    raise
                except Exception as ex:
                    if attempt == 2:
                        raise RuntimeError(f"could not download “{e['title']}”: {ex}")
                    time.sleep(3)
            self.set_job(name, done=done)
        for key, url in (("cover", s["cover"]),):
            if url and url_ok(s, url):
                try:
                    open(os.path.join(work, key), "wb").write(fetch_for(s, url))
                except Exception:
                    pass

    def _write(self, s, eps, name, work, out, color):
        from libzim.writer import Creator, Hint, Item, StringProvider, FileProvider

        class It(Item):
            def __init__(self, path, title, mime, provider, front=False, compress=True):
                super().__init__()
                self.p, self.t, self.m, self.pr, self.f, self.c = path, title, mime, provider, front, compress
            def get_path(self): return self.p
            def get_title(self): return self.t
            def get_mimetype(self): return self.m
            def get_contentprovider(self): return self.pr()  # a fresh provider each call (libzim may read twice)
            def get_hints(self): return {Hint.FRONT_ARTICLE: self.f, Hint.COMPRESS: self.c}

        cover_path = os.path.join(work, "cover")
        has_cover = os.path.exists(cover_path)
        cover_mime = "image/png" if has_cover and open(cover_path, "rb").read(4) == b"\x89PNG" else "image/jpeg"
        lang3 = LANG3.get(s["language"], "eng")
        esc = html.escape

        def ext(e):
            return {"audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/ogg": "ogg", "audio/wav": "wav"}.get(e["type"], "mp3")

        if os.path.exists(out):
            os.remove(out)
        with Creator(out).config_indexing(True, lang3).set_mainpath("index") as c:
            meta = {"Name": zim_prefix(s["slug"])[:-1], "Title": s["title"][:30] or s["slug"],
                    "Description": (s["description"] or s["title"])[:80], "LongDescription": s["description"][:4000],
                    "Language": lang3, "Creator": s["author"] or s["source"], "Publisher": f"Kiwix Library ({s['source']} podcast)",
                    "Date": time.strftime("%Y-%m-%d"), "Source": s["link"],
                    "Tags": ";".join(["_category:podcast", "podcast", "_videos:no", "_pictures:yes"] + [t.replace(";", "") for t in s["categories"]][:5]),
                    "Flavour": "podcast"}
            if len(s["title"]) > 30:
                meta["Title"] = s["title"][:29] + "…"
            for k, v in meta.items():
                if v:
                    c.add_metadata(k, v)
            if has_cover:
                try:
                    from PIL import Image
                    im = Image.open(cover_path).convert("RGB")
                    small = io.BytesIO(); im.resize((48, 48)).save(small, "PNG")
                    c.add_illustration(small.getvalue(), 48)
                except Exception as ex:
                    print("illustration failed", ex, flush=True)
                c.add_item(It("cover", "Cover", cover_mime, lambda: FileProvider(cover_path), compress=False))
            c.add_item(It("style.css", "style", "text/css", lambda: StringProvider(CSS)))

            head = (f'<header><div class="in">' + (f'<img src="cover" alt="">' if has_cover else "")
                    + f'<div><h1>{esc(s["title"])}</h1><div class="by">{esc(s["author"])}</div>'
                    f'<div class="meta">{len(eps)} episodes · {esc(fmt_dur(sum(e["duration"] for e in eps)))} · {esc(", ".join(s["categories"][:3]))}</div>'
                    f'</div></div></header>')
            rows = []
            for e in eps:
                rows.append(f'<a class="ep" href="ep/{e["n"]}" style="color:inherit;text-decoration:none"><div class="n">{esc(e["episode"] or "")}</div>'
                            f'<div><div class="d">{esc(fmt_date(e["date"]))}</div><b>{esc(e["title"])}</b>'
                            f'<div class="x">{esc(e["summary"])}</div><div class="d" style="margin-top:4px">{esc(fmt_dur(e["duration"]))}</div></div></a>')
            body = (head + f'<div class="wrap"><div class="notes">{safe_html(s["description_html"])}</div>'
                    f'<h2>Episodes</h2>{"".join(rows)}<div class="foot">Saved from {esc(s["link"])} on {time.strftime("%d %b %Y")}. '
                    f'Made into an offline library by Kiwix Library.</div></div>')
            c.add_item(It("index", s["title"], "text/html", lambda d=page(s["title"], body, color): StringProvider(d), front=True))

            for i, e in enumerate(eps):
                apath = f"audio/{e['n']}.{ext(e)}"
                c.add_item(It(apath, e["title"], e["type"], lambda f=os.path.join(work, f"{e['n']}.audio"): FileProvider(f), compress=False))
                nav = []
                if i > 0:
                    nav.append(f'<a href="{eps[i-1]["n"]}">← Newer</a>')
                if i < len(eps) - 1:
                    nav.append(f'<a href="{eps[i+1]["n"]}">Older →</a>')
                ebody = (f'<header><div class="in">' + (f'<img src="../cover" alt="">' if has_cover else "")
                         + f'<div><div class="meta">{esc(fmt_date(e["date"]))}{" · Season " + esc(e["season"]) if e["season"] else ""}'
                         f'{" · Episode " + esc(e["episode"]) if e["episode"] else ""}</div><h1>{esc(e["title"])}</h1>'
                         f'<div class="by">{esc(s["title"])}</div></div></div></header>'
                         f'<div class="wrap"><a class="back" href="../index">← All episodes</a>'
                         f'<audio controls preload="metadata" src="../{apath}"></audio>'
                         f'<div class="meta" style="color:var(--s)">{esc(fmt_dur(e["duration"]))}</div>'
                         f'<h2>Episode notes</h2><div class="notes">{safe_html(e["html"]) or esc(e["summary"])}</div>'
                         f'<p>{" · ".join(nav)}</p></div>')
                c.add_item(It(f"ep/{e['n']}", e["title"], "text/html", lambda d=page(e["title"], ebody, color, "../"): StringProvider(d), front=True))
                self.set_job(name, done=sum(x["size"] for x in eps[: i + 1]))
