"""
Turn an EPUB you own into a ZIM you can read in Kiwix, with a Books-style reader.

The EPUB is unpacked, its chapters are rewritten as plain HTML pages (so Kiwix
can serve and full-text index them), a reader page (reader.html) is added as
the main page, and zimwriterfs from openzim/zim-tools packs it all into a ZIM.
"""
import hashlib
import html
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET

ZIMWRITERFS = os.environ.get("ZIMWRITERFS", "zimwriterfs")
READER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reader.html")
MAX_UPLOAD = 1 << 30          # 1 GB per EPUB
MAX_UNPACKED = 3 << 30        # refuse zip bombs
MAX_FILES = 50000

XHTML = "http://www.w3.org/1999/xhtml"
SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
XMLNS = "http://www.w3.org/XML/1998/namespace"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
OPS = "http://www.idpf.org/2007/ops"
DOC_TYPES = {"application/xhtml+xml", "text/html", "application/x-dtbook+xml"}
# Font obfuscation is fine (fonts only); anything else in encryption.xml is DRM.
FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
DROP = {"script", "base", "iframe", "frame", "frameset", "object", "embed", "applet", "form"}  # never copied into the ZIM
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
LANG3 = {"en": "eng", "pt": "por", "es": "spa", "fr": "fra", "de": "deu", "it": "ita", "nl": "nld", "ru": "rus", "ja": "jpn",
         "zh": "zho", "ar": "ara", "pl": "pol", "sv": "swe", "da": "dan", "no": "nor", "nb": "nob", "nn": "nno", "fi": "fin",
         "cs": "ces", "el": "ell", "he": "heb", "hu": "hun", "ko": "kor", "ro": "ron", "tr": "tur", "uk": "ukr", "ca": "cat",
         "gl": "glg", "eu": "eus", "la": "lat", "hi": "hin", "id": "ind", "vi": "vie", "th": "tha", "fa": "fas", "bg": "bul",
         "hr": "hrv", "sr": "srp", "sk": "slk", "sl": "slv", "et": "est", "lv": "lav", "lt": "lit", "eo": "epo", "ga": "gle",
         "cy": "cym", "is": "isl", "ms": "msa", "bn": "ben", "ta": "tam", "ur": "urd", "sw": "swa", "af": "afr"}


ET.register_namespace("", SVG)
ET.register_namespace("xlink", XLINK)


class EpubError(ValueError):
    pass


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _text(el):
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def _safe(path):
    """A zip member path that stays inside the book, or None."""
    p = path.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return None
    p = posixpath.normpath(p)
    if p in (".", "") or p.startswith("../") or p == "..":
        return None
    return p


def _resolve(base_file, href):
    """Resolve a relative href found in base_file to a path inside the book (no fragment)."""
    u = urllib.parse.urlsplit(href)
    if u.scheme or u.netloc or not u.path:
        return None
    return _safe(posixpath.join(posixpath.dirname(base_file), urllib.parse.unquote(u.path)))


def slug(s, n=40):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:n].strip("-") or "book"


def short(s, n):
    """Cut at a word boundary so it fits ZIM metadata limits (title 30, description 80)."""
    s = re.sub(r"\s+", " ", s or "").strip()
    if len(s) <= n:
        return s
    cut = s[:n - 1].rsplit(" ", 1)[0] if " " in s[:n - 1] else s[:n - 1]
    return cut.rstrip(" ,.;:-–—") + "…"


# ------------------------------------------------------------------ reading
def check_drm(z):
    names = set(z.namelist())
    if "META-INF/rights.xml" in names:
        raise EpubError("This EPUB is copy-protected (DRM), so it can't be converted. Use a DRM-free copy.")
    if "META-INF/encryption.xml" in names:
        root = ET.fromstring(z.read("META-INF/encryption.xml"))
        for m in root.iter():
            if _local(m.tag) == "EncryptionMethod" and m.get("Algorithm") not in FONT_OBFUSCATION:
                raise EpubError("This EPUB is copy-protected (DRM), so it can't be converted. Use a DRM-free copy.")


def read_book(z):
    """Metadata, reading order, table of contents and cover of an open EPUB zip."""
    try:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(r.get("full-path") for r in container.iter() if _local(r.tag) == "rootfile")
        opf = ET.fromstring(z.read(opf_path))
    except (KeyError, StopIteration, ET.ParseError):
        raise EpubError("That file is not a valid EPUB (no package document found).")
    opf_path = _safe(opf_path) or opf_path
    meta = next((e for e in opf if _local(e.tag) == "metadata"), None)

    def dc(name):
        return [_text(e) for e in (meta if meta is not None else []) if e.tag == f"{{{DC}}}{name}" and _text(e)]

    manifest = {}
    for it in opf.iter(f"{{{OPF}}}item"):
        p = _resolve(opf_path, it.get("href", ""))
        if p:
            manifest[it.get("id")] = {"path": p, "type": it.get("media-type", ""), "props": (it.get("properties") or "").split()}
    spine_el = next(opf.iter(f"{{{OPF}}}spine"), None)
    spine = []
    for ref in (spine_el if spine_el is not None else []):
        it = manifest.get(ref.get("idref"))
        if it and it["type"] in DOC_TYPES and it["path"] not in spine and it["path"] in z.NameToInfo:
            spine.append(it["path"])
    if not spine:
        raise EpubError("This EPUB has no readable chapters.")

    # cover image: EPUB 3 property, EPUB 2 <meta name="cover">, or a likely-named image
    cover = next((i["path"] for i in manifest.values() if "cover-image" in i["props"]), None)
    if not cover and meta is not None:
        cid = next((m.get("content") for m in meta if _local(m.tag) == "meta" and m.get("name") == "cover"), None)
        if cid in manifest and manifest[cid]["type"].startswith("image/"):
            cover = manifest[cid]["path"]
    if not cover:
        cover = next((i["path"] for k, i in manifest.items() if i["type"].startswith("image/")
                      and "cover" in (k + i["path"]).lower()), None)

    toc = []
    nav = next((i["path"] for i in manifest.values() if "nav" in i["props"]), None)
    if nav and nav in z.NameToInfo:
        try:
            toc = _nav_toc(z, nav)
        except ET.ParseError:
            toc = []
    if not toc:
        ncx = next((i["path"] for i in manifest.values() if i["type"] == "application/x-dtbncx+xml"), None)
        if ncx and ncx in z.NameToInfo:
            try:
                toc = _ncx_toc(z, ncx)
            except ET.ParseError:
                toc = []

    lang = (dc("language") or ["en"])[0].lower().replace("_", "-")
    lang3 = lang if len(lang) == 3 and lang.isalpha() else LANG3.get(lang.split("-")[0], "eng")
    desc = re.sub(r"<[^>]+>", " ", html.unescape((dc("description") or [""])[0]))
    return {
        "opf": opf_path,
        "title": (dc("title") or [""])[0] or "Untitled",
        "author": ", ".join(dc("creator")),
        "publisher": (dc("publisher") or [""])[0],
        "language": lang3,
        "description": re.sub(r"\s+", " ", desc).strip(),
        "identifier": (dc("identifier") or [""])[0],
        "subjects": dc("subject")[:8],
        "spine": spine, "toc": toc, "cover": cover, "manifest": manifest,
    }


def _nav_toc(z, nav):
    root = ET.fromstring(z.read(nav))
    navs = [n for n in root.iter(f"{{{XHTML}}}nav")]
    toc_nav = next((n for n in navs if "toc" in (n.get(f"{{{OPS}}}type") or "").split()), navs[0] if navs else None)
    out = []

    def walk(ol, level):
        for li in ol:
            if _local(li.tag) != "li":
                continue
            a = next((c for c in li if _local(c.tag) in ("a", "span")), None)
            if a is not None and a.get("href"):
                p = _resolve(nav, a.get("href"))
                frag = urllib.parse.urlsplit(a.get("href")).fragment
                if p:
                    out.append({"title": _text(a) or "—", "path": p, "frag": frag, "level": level})
            for sub in li:
                if _local(sub.tag) == "ol":
                    walk(sub, level + 1)

    if toc_nav is not None:
        ol = next((c for c in toc_nav.iter() if _local(c.tag) == "ol"), None)
        if ol is not None:
            walk(ol, 0)
    return out


def _ncx_toc(z, ncx):
    root = ET.fromstring(z.read(ncx))
    out = []

    def walk(el, level):
        for np in el:
            if _local(np.tag) != "navPoint":
                continue
            label = next((_text(c) for c in np.iter() if _local(c.tag) == "text"), "")
            content = next((c for c in np if _local(c.tag) == "content"), None)
            if content is not None and content.get("src"):
                p = _resolve(ncx, content.get("src"))
                if p:
                    out.append({"title": label or "—", "path": p, "frag": urllib.parse.urlsplit(content.get("src")).fragment,
                                "level": level})
            walk(np, level + 1)

    navmap = next((c for c in root.iter() if _local(c.tag) == "navMap"), None)
    if navmap is not None:
        walk(navmap, 0)
    return out


# ------------------------------------------------------------------ writing
def _html_name(path):
    root, ext = posixpath.splitext(path)
    return path if ext.lower() in (".html", ".htm") and not path.lower().endswith(".htm.xhtml") else path + ".html"


def _attr_name(k):
    if k.startswith("{"):
        ns, name = k[1:].split("}", 1)
        if ns == XLINK:
            return "xlink:" + name
        if ns == XMLNS:
            return None if name != "lang" else "lang"
        if ns == OPS:
            return "epub:" + name
        return None
    return k


def _serialize(el, out, rewrite):
    """Write an XHTML element tree as HTML5 (no namespaces, real end tags)."""
    tag = _local(el.tag)
    if not tag or callable(el.tag):  # comments / processing instructions
        if el.tail:
            out.append(html.escape(el.tail, quote=False))
        return
    if tag.lower() in DROP or (tag.lower() == "meta" and el.get("http-equiv")):
        if el.tail:
            out.append(html.escape(el.tail, quote=False))
        return
    attrs = []
    for k, v in el.attrib.items():
        name = _attr_name(k)
        if not name or name.lower().startswith("on") or name.lower() in ("srcdoc", "formaction"):
            continue
        if name in ("href", "src", "xlink:href", "poster", "action"):
            if re.match(r"(?i)\s*(javascript|vbscript|data:text/html)", v):
                continue
            v = rewrite(v)
        attrs.append(f' {name}="{html.escape(v, quote=True)}"')
    out.append(f"<{tag}{''.join(attrs)}>")
    if tag == "style":
        out.append((el.text or "").replace("</", "<\\/"))
    else:
        if el.text:
            out.append(html.escape(el.text, quote=False))
        for c in el:
            _serialize(c, out, rewrite)
    if tag.lower() not in VOID:
        out.append(f"</{tag}>")
    if el.tail:
        out.append(html.escape(el.tail, quote=False))


def chapter_html(raw, path, index, title, renamed):
    """One spine document as an HTML5 page that opens in the reader."""
    def rewrite(v):
        u = urllib.parse.urlsplit(v)
        p = _resolve(path, v)
        if not p or p not in renamed:
            return v
        rel = posixpath.relpath(renamed[p], posixpath.dirname(renamed[path]))
        return urllib.parse.quote(rel) + ("#" + u.fragment if u.fragment else "")

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        # not well-formed XML: keep it as it is, the browser's HTML parser copes
        body = raw.decode("utf-8", "replace")
        head, inner = "", re.sub(r"(?is)^.*?<body[^>]*>|</body>.*$", "", body)
        inner = re.sub(r"(?is)<(script|iframe|frame|object|embed|applet|form)\b.*?(</\1\s*>|$)", "", inner)
        inner = re.sub(r"(?is)<(base|meta|embed)\b[^>]*>", "", inner)
        inner = re.sub(r"""(?is)\s(on\w+|srcdoc)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", inner)
        inner = re.sub(r"""(?is)(href|src|action)\s*=\s*(["']?)\s*(javascript|vbscript|data:text/html)""", r"\1=\2#\3", inner)
        root = None
    if root is not None:
        head_el = next((c for c in root if _local(c.tag) == "head"), None)
        body_el = next((c for c in root if _local(c.tag) == "body"), None)
        hp = []
        for c in (head_el if head_el is not None else []):
            if _local(c.tag) in ("link", "style", "meta") and not (_local(c.tag) == "meta" and c.get("http-equiv")):
                _serialize(c, hp, rewrite)
                hp.append("\n")
        head = "".join(hp)
        bp = []
        if body_el is not None:
            battrs = "".join(f' {_attr_name(k)}="{html.escape(v, quote=True)}"' for k, v in body_el.attrib.items()
                             if _attr_name(k) and not _attr_name(k).startswith("on"))
            if body_el.text:
                bp.append(html.escape(body_el.text, quote=False))
            for c in body_el:
                _serialize(c, bp, rewrite)
        else:
            battrs = ""
        inner = "".join(bp)
    else:
        battrs = ""
    lang = ""
    if root is not None:
        lang = root.get(f"{{{XMLNS}}}lang") or root.get("lang") or ""
    up = posixpath.relpath("index.html", posixpath.dirname("b/" + renamed[path]))
    # Opened on its own (e.g. from a Kiwix search result): show it in the reader instead.
    go = (f'<script>try{{if(!parent.__epubReader)location.replace({json.dumps(up)}+"#c={index}")}}'
          f'catch(e){{location.replace({json.dumps(up)}+"#c={index}")}}</script>')
    return (f'<!DOCTYPE html>\n<html{f" lang={html.escape(lang)!r}" if lang else ""}><head><meta charset="utf-8">'
            f"<title>{html.escape(title)}</title>\n{head}{go}</head>\n<body{battrs}>{inner}</body></html>\n").encode()


def clean_svg(raw):
    """An SVG file without scripts or event handlers, or None if it can't be read."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    for parent in list(root.iter()):
        for c in list(parent):
            if _local(c.tag) in ("script", "foreignObject"):
                parent.remove(c)
        for k in list(parent.attrib):
            v = parent.attrib[k]
            if _local(k).lower().startswith("on") or re.match(r"(?i)\s*(javascript|vbscript|data:text/html)", v):
                del parent.attrib[k]
    return ET.tostring(root, encoding="utf-8")


def _illustration(img_bytes, dest):
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    ImageOps.fit(im, (48, 48), Image.LANCZOS, centering=(0.5, 0.3)).save(dest, "PNG")


def _cover_jpg(img_bytes, dest):
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    im = im.convert("RGB")
    im.thumbnail((800, 1200))
    im.save(dest, "JPEG", quality=86)


def _plain_illustration(title, dest):
    from PIL import Image
    h = hashlib.sha1(title.encode()).digest()
    Image.new("RGB", (48, 48), (40 + h[0] % 120, 40 + h[1] % 120, 60 + h[2] % 120)).save(dest, "PNG")


def build_folder(epub_path, out):
    """Unpack an EPUB into a folder zimwriterfs can pack. Returns the book info."""
    with zipfile.ZipFile(epub_path) as z:
        infos = z.infolist()
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise EpubError("This EPUB is too large to unpack.")
        check_drm(z)
        book = read_book(z)
        spine, toc = book["spine"], book["toc"]
        docs = {i["path"] for i in book["manifest"].values() if i["type"] in DOC_TYPES} | set(spine)
        # any other web page in the zip is rewritten the same way, so no book script ends up in the ZIM
        docs |= {p for p in (_safe(i.filename) for i in infos) if p and re.search(r"(?i)\.(x?html?|xht)$", p)
                 and not p.startswith("META-INF/")}
        renamed = {}
        for i in infos:
            p = _safe(i.filename)
            if p and not i.is_dir():
                renamed[p] = _html_name(p) if p in docs else p
        titles = {}
        for t in toc:  # first TOC entry that points at each chapter names it
            titles.setdefault(t["path"], t["title"])
        os.makedirs(os.path.join(out, "b"), exist_ok=True)
        chapters = []
        for i in infos:
            p = _safe(i.filename)
            if not p or i.is_dir() or p == "mimetype" or p.startswith("META-INF/") or p == book["opf"]:
                continue
            dest = os.path.join(out, "b", *renamed[p].split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            data = z.read(i)
            if p in docs:
                idx = spine.index(p) if p in spine else -1
                t = titles.get(p) or (f"{book['title']} ({idx + 1})" if idx >= 0 else book["title"])
                data = chapter_html(data, p, max(idx, 0), t, renamed)
            elif p.lower().endswith(".svg"):
                data = clean_svg(data)
                if data is None:
                    continue
            with open(dest, "wb") as fh:
                fh.write(data)
        for n, p in enumerate(spine):
            chapters.append({"href": "b/" + renamed[p], "title": titles.get(p, "")})
        toc_out = [{"title": t["title"], "c": spine.index(t["path"]), "frag": t["frag"], "level": min(t["level"], 4)}
                   for t in toc if t["path"] in spine]
        cover_ok = False
        if book["cover"] and book["cover"] in z.NameToInfo:
            try:
                cb = z.read(book["cover"])
                _cover_jpg(cb, os.path.join(out, "cover.jpg"))
                _illustration(cb, os.path.join(out, "illustration.png"))
                cover_ok = True
            except Exception as e:
                print("cover not usable:", e, flush=True)
        if not cover_ok:
            _plain_illustration(book["title"], os.path.join(out, "illustration.png"))
    data = {"title": book["title"], "author": book["author"], "language": book["language"], "cover": "cover.jpg" if cover_ok else "",
            "chapters": chapters, "toc": toc_out}
    with open(os.path.join(out, "book.json"), "w") as fh:
        json.dump(data, fh, ensure_ascii=False)
    reader = open(READER, encoding="utf-8").read()
    reader = reader.replace("<title>Book</title>", f"<title>{html.escape(book['title'])}</title>", 1)
    reader = reader.replace("/*BOOK*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"), 1)
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(reader)
    return book


def book_id(book):
    key = book["identifier"] or (book["title"] + "|" + book["author"])
    return "epub_" + slug(book["title"]) + "-" + hashlib.sha1(key.encode()).hexdigest()[:6]


def peek(epub_path):
    """Check an uploaded file and return (book info, ZIM base name) without unpacking it."""
    try:
        with zipfile.ZipFile(epub_path) as z:
            check_drm(z)
            book = read_book(z)
    except zipfile.BadZipFile:
        raise EpubError("That file is not an EPUB.")
    return book, book_id(book)


# ------------------------------------------------------------------ jobs
class Converter:
    """Converts uploaded EPUBs one at a time and registers the new ZIMs."""

    def __init__(self, zim_dir, work_dir, set_job, register, set_title):
        self.zim_dir, self.work = zim_dir, os.path.join(work_dir, "epub")
        self.set_job, self.register, self.set_title = set_job, register, set_title
        self.lock = threading.Lock()
        os.makedirs(self.work, exist_ok=True)

    def upload_path(self):
        return os.path.join(self.work, f"upload-{int(time.time() * 1000)}-{os.getpid()}-{threading.get_ident()}.epub")

    def start(self, epub_path, filename=""):
        try:
            book, base = peek(epub_path)
        except Exception:
            os.remove(epub_path)
            raise
        name, existing = self._queue(book, base, filename)
        threading.Thread(target=self._run, args=(epub_path, name, existing), daemon=True).start()
        return name, book

    def convert(self, epub_path, book, base, filename):
        """Convert an EPUB that stays where it is, and wait for it. Returns an error message, or ''."""
        name, existing = self._queue(book, base, filename, watched=True)
        return self._run(epub_path, name, existing, delete=False)

    def _queue(self, book, base, filename, **extra):
        month = time.strftime("%Y-%m")
        existing = sorted(f for f in os.listdir(self.zim_dir) if f.startswith(base + "_") and f.endswith(".zim"))
        name = f"{base}_{month}.zim"
        for suffix in "abcdefghijklmnopqrstuvwxyz":
            if name not in existing:
                break
            name = f"{base}_{month}{suffix}.zim"
        self.set_job(name, state="queued", title=book["title"], author=book["author"], kind="epub", error="",
                     source=os.path.basename(filename)[:200], started=int(time.time()), **extra)
        return name, existing

    def _run(self, epub_path, name, existing, delete=True):
        with self.lock:
            folder = os.path.join(self.work, name[:-4])
            tmp = os.path.join(self.work, name + ".tmp")
            try:
                self.set_job(name, state="converting")
                shutil.rmtree(folder, ignore_errors=True)
                book = build_folder(epub_path, folder)
                self.set_job(name, state="building")
                desc = book["description"] or (f"{book['title']} by {book['author']}" if book["author"] else book["title"])
                tags = ";".join(["_category:my-books", "epub", "_pictures:yes", "_videos:no", "_details:yes"])
                cmd = [ZIMWRITERFS, "--skip-libmagic-check", "--welcome=index.html", "--illustration=illustration.png",
                       "--language=" + book["language"], "--name=" + name.rsplit("_", 1)[0],
                       "--title=" + short(book["title"], 30), "--description=" + short(desc, 80),
                       "--longDescription=" + short(desc, 4000), "--creator=" + (short(book["author"], 200) or "Unknown"),
                       "--publisher=Kiwix Library (from EPUB)", "--tags=" + tags, "--scraper=kiwix-library epub"]
                if os.path.exists(tmp):
                    os.remove(tmp)
                r = subprocess.run(cmd + [folder, tmp], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                if r.returncode or not os.path.exists(tmp):
                    tail = r.stdout.decode(errors="replace").strip().splitlines()[-3:]
                    raise RuntimeError("zimwriterfs failed: " + " / ".join(tail))
                final = os.path.join(self.zim_dir, name)
                os.replace(tmp, final)
                # the ZIM title is capped at 30 characters; keep the full one as the shown title
                if short(book["title"], 30) != book["title"]:
                    self.set_title(name, book["title"])
                self.register(final, existing)
                self.set_job(name, state="done", size=os.path.getsize(final))
                print("converted epub", name, flush=True)
                return ""
            except Exception as e:
                msg = str(e) if isinstance(e, EpubError) else f"Could not convert: {e}"
                self.set_job(name, state="error", error=msg)
                print("epub conversion failed", name, e, flush=True)
                return msg
            finally:
                shutil.rmtree(folder, ignore_errors=True)
                for p in ((epub_path, tmp) if delete else (tmp,)):
                    try:
                        os.remove(p)
                    except FileNotFoundError:
                        pass
