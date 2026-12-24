#!/usr/bin/env python3
"""Smoke test: a running Kiwix Library (front end plus kiwix-serve) does its basic jobs.

  python3 tests/smoke.py --make-books DIR        write the sample EPUBs into DIR
  python3 tests/smoke.py --url http://localhost:8080 --books DIR

DIR/shared must be mounted, read-only, as /folders/Shared in the library container.
Start with an empty library. Nothing here depends on other websites being up.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
UPLOADED, SHARED = "Smoke Test Upload", "Smoke Test Shared"
WORDS = {UPLOADED: "marmalade", SHARED: "periwinkle"}


def make_epub(path, title):
    chapters = {f"c{n}.xhtml": f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter {n}</title></head>'
                f"<body><h1>Chapter {n}</h1>" + f"<p>The {WORDS[title]} is in chapter {n}.</p>" * 20 + "</body></html>" for n in (1, 2)}
    items = "".join(f'<item id="i{i}" href="{c}" media-type="application/xhtml+xml"/>' for i, c in enumerate(chapters))
    refs = "".join(f'<itemref idref="i{i}"/>' for i in range(len(chapters)))
    nav = ('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol>'
           + "".join(f'<li><a href="{c}">Chapter {i + 1}</a></li>' for i, c in enumerate(chapters)) + "</ol></nav></body></html>")
    opf = ('<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:identifier id="id">{title}</dc:identifier><dc:title>{title}</dc:title><dc:creator>Test Author</dc:creator><dc:language>en</dc:language></metadata>'
           f'<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{items}</manifest><spine>{refs}</spine></package>')
    box = ('<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles>'
           '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        for name, data in {"META-INF/container.xml": box, "content.opf": opf, "nav.xhtml": nav, **chapters}.items():
            z.writestr(name, data)


def make_books(folder):
    os.makedirs(os.path.join(folder, "shared"), exist_ok=True)
    make_epub(os.path.join(folder, "upload.epub"), UPLOADED)
    make_epub(os.path.join(folder, "shared", "shared.epub"), SHARED)


def digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class Site:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def get(self, path, data=None):
        """(status, body); a dict is posted as JSON, bytes as they are."""
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, data=data), timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def api(self, path, data=None):
        code, body = self.get("/nas-library/api/" + path, data)
        assert code == 200, f"{path} answered {code}: {body[:300]!r}"
        return json.loads(body)

    def catalog(self):
        code, body = self.get("/catalog/v2/entries?count=-1")
        return body.decode() if code == 200 else None


def wait(what, check, seconds=90):
    """Poll until check() returns something truthy."""
    end, last = time.time() + seconds, None
    while time.time() < end:
        try:
            got = check()
            if got:
                return got
        except (OSError, AssertionError, ValueError) as e:
            last = e
        time.sleep(1)
    raise AssertionError(f"gave up waiting for {what}" + (f" ({last})" if last else ""))


def step(text):
    print("✓", text, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--make-books")
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--books")
    a = ap.parse_args()
    if a.make_books:
        return make_books(a.make_books)

    s = Site(a.url)
    wait("the front end to start", lambda: s.api("status"))
    wait("Kiwix to read the library file", lambda: s.catalog() is not None)
    assert not s.api("mybooks"), "start with an empty library"
    step("the front end and the Kiwix reader start")

    with open(os.path.join(a.books, "upload.epub"), "rb") as fh:
        book = s.api("epub", fh.read())["file"]
    wait("the uploaded EPUB to be listed by Kiwix", lambda: UPLOADED in (s.catalog() or ""))
    step("an uploaded EPUB is converted and Kiwix lists it")

    name = book[:-len(".zim")]
    page = f"/content/{name}/index.html"
    code, body = s.get(page)
    assert code == 200 and UPLOADED.encode() in body, f"the book's page answered {code}"
    code, body = s.get(f"/search?content={name}&pattern={WORDS[UPLOADED]}")
    assert code == 200 and f"/content/{name}/".encode() in body, f"full-text search answered {code} or found nothing"
    step("the book opens and full-text search finds a word in it")

    subprocess.run(["node", os.path.join(HERE, "pages.js"), s.url, page, WORDS[UPLOADED]], check=True)

    source = os.path.join(a.books, "shared", "shared.epub")
    before = digest(source)
    s.api("epub-folders", {"watch": {"on": True, "path": "Shared"}})
    wait("the EPUB in the shared folder to be listed by Kiwix", lambda: SHARED in (s.catalog() or ""))
    bid = wait("its original to be available", lambda: next((k for k, v in s.api("mybooks").items() if v["original"]), None))
    code, body = s.get("/nas-library/api/epub-original/" + bid)
    assert code == 200 and hashlib.sha256(body).hexdigest() == before, "Download EPUB did not return the original file"
    step("a book is added from a shared folder and its EPUB can be downloaded")

    for k in list(s.api("mybooks")):
        s.api("remove", {"id": k})
    wait("removed books to leave Kiwix", lambda: "<entry>" not in (s.catalog() or "<entry>"))
    assert not s.api("mybooks"), "a removed book is still in the library"
    assert digest(source) == before, "the EPUB in the shared folder was changed"
    step("books can be removed, and the shared EPUB is untouched")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, subprocess.CalledProcessError) as e:
        sys.exit(f"✗ {e}")
