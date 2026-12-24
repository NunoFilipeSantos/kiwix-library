"""
EPUB folders: keep the original of every uploaded EPUB, and/or turn an existing
folder of EPUBs into library books automatically.

Only folders mounted under EPUB_FOLDERS (/folders) can be picked. Files that are
already there are only ever read: nothing here changes, moves or deletes them.
The one thing written is a new file per upload, in the folder chosen for originals.
"""
import filecmp
import json
import os
import re
import shutil
import threading
import time
import unicodedata

import epub

ROOT = os.environ.get("EPUB_FOLDERS", "/folders")
SCAN_EVERY = 300        # seconds between looks at the watched folder
SETTLE = 5              # a file must keep its size this long, so half-copied books wait
MAX_DIRS = 400          # shown in the picker


def _hidden(name):
    return name.startswith((".", "@", "#"))   # dot files, and Synology's @eaDir / #recycle


def resolve(rel):
    """Absolute path of a folder or file under ROOT; refuses anything that leads outside it."""
    root = os.path.realpath(ROOT)
    path = os.path.realpath(os.path.join(root, str(rel or "")))
    if not rel or not path.startswith(root + os.sep):
        raise ValueError("Choose one of the folders shared with Kiwix Library")
    return path


def list_epubs(folder):
    """Every EPUB under an absolute folder, as (path, size, mtime). Links are not followed."""
    out = []
    for d, dirs, files in os.walk(folder):
        dirs[:] = sorted(x for x in dirs if not _hidden(x))
        for f in sorted(files):
            p = os.path.join(d, f)
            if _hidden(f) or not f.lower().endswith(".epub") or os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append((p, st.st_size, int(st.st_mtime)))
    return out


def file_name(book):
    """'Author - Title.epub', safe on Linux, Windows and macOS shares."""
    def clean(s):
        s = "".join(c for c in unicodedata.normalize("NFC", s or "") if unicodedata.category(c)[0] != "C")
        return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]', " ", s)).strip(" .")
    title, author = clean(book["title"]) or "Book", clean(book["author"])
    name = f"{author} - {title}" if author else title
    while len(name.encode()) > 200:           # file systems allow 255 bytes
        name = name[:-1]
    return name.strip(" .") + ".epub"


class Folders:
    def __init__(self, zim_dir, converter, on_nas, base_of, busy_bases):
        self.zim_dir, self.converter = zim_dir, converter
        self.on_nas, self.base_of, self.busy_bases = on_nas, base_of, busy_bases
        self.state_file = os.path.join(zim_dir, ".epub-folders.json")
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.progress = {"active": False}
        self.checked, self.problem, self.present = 0, "", []
        s = {}
        try:
            with open(self.state_file, encoding="utf-8") as fh:
                s = json.load(fh)
        except FileNotFoundError:
            pass
        except Exception as e:
            print("could not read", self.state_file, e, flush=True)
        self.s = {"keep": {"on": False, "path": ""}, "watch": {"on": False, "path": ""},
                  "files": {},      # path under ROOT -> {size, mtime, base, error}
                  "removed": [],    # books deleted from the library: not added again from the folder
                  **s}

    def _save(self):
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.s, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, self.state_file)

    def _rel(self, path):
        return os.path.relpath(path, os.path.realpath(ROOT))

    # ------------------------------------------------------------ settings
    def tree(self):
        """Folders to pick from, parents before children, with how many EPUBs each holds."""
        root, out = os.path.realpath(ROOT), []
        if not os.path.isdir(root):
            return out
        with self.lock:
            files, removed = dict(self.s["files"]), set(self.s["removed"])
        bases = {self.base_of(f) for f in self.on_nas()}

        def visit(path, depth):
            row = {"path": self._rel(path), "name": os.path.basename(path), "depth": depth,
                   "epubs": 0, "new": 0, "bytes": 0, "writable": os.access(path, os.W_OK)}
            shown = len(out) < MAX_DIRS
            if shown:
                out.append(row)
            try:
                entries = sorted(os.scandir(path), key=lambda e: e.name.lower())
            except OSError:
                return row
            for e in entries:
                if _hidden(e.name) or e.is_symlink():
                    continue
                if e.is_dir():
                    sub = visit(e.path, depth + 1)
                    for k in ("epubs", "new", "bytes"):
                        row[k] += sub[k]
                elif e.name.lower().endswith(".epub"):
                    row["epubs"] += 1
                    base = files.get(self._rel(e.path), {}).get("base")
                    if not base or (base not in bases and base not in removed):
                        row["new"] += 1
                        row["bytes"] += e.stat().st_size
            return row

        for e in sorted(os.scandir(root), key=lambda e: e.name.lower()):
            if e.is_dir(follow_symlinks=False) and not _hidden(e.name):
                visit(e.path, 0)
        return out

    def public(self, with_tree=False):
        with self.lock:
            files, removed, bases = self.s["files"], set(self.s["removed"]), {self.base_of(f) for f in self.on_nas()}
            stats = {"total": len(self.present), "added": 0, "removed": 0, "waiting": 0, "errors": []}
            for rel in self.present:
                f = files.get(rel, {})
                if f.get("error"):
                    stats["errors"].append({"file": os.path.basename(rel), "error": f["error"]})
                elif f.get("base") in bases:
                    stats["added"] += 1
                elif f.get("base"):
                    stats["removed"] += 1
                else:
                    stats["waiting"] += 1
            out = {"keep": dict(self.s["keep"]), "watch": dict(self.s["watch"]), "stats": stats,
                   "checked": self.checked, "problem": self.problem, "progress": self.progress}
        if with_tree:
            out["folders"] = self.tree()
            out["free"] = shutil.disk_usage(self.zim_dir).free
        return out

    def save(self, body):
        """Change one option: {"keep": {on, path, new}} or {"watch": {on, path}}."""
        for what in ("keep", "watch"):
            if what not in body:
                continue
            want = body[what] or {}
            on, rel = bool(want.get("on")), want.get("path") or self.s[what]["path"]
            if on:
                path = resolve(rel)
                if not os.path.isdir(path):
                    raise ValueError("That folder is no longer there")
                if what == "keep":
                    if not os.access(path, os.W_OK):
                        raise ValueError("Kiwix Library can only read that folder. Remove :ro from its line in docker-compose.yml to keep originals there")
                    new = str(want.get("new") or "").strip()
                    if new:
                        if _hidden(new) or re.search(r'[\\/:*?"<>|\x00-\x1f]', new) or len(new.encode()) > 200:
                            raise ValueError("That folder name can't be used")
                        parent, path = path, os.path.join(path, new)
                        if not os.path.isdir(path):
                            os.mkdir(path)
                            self._own(path, parent, 0o775)
                rel = self._rel(path)
            with self.lock:
                if what == "watch":
                    if rel != self.s["watch"]["path"]:
                        self.present, self.checked = [], 0
                    self.problem = ""
                    # turning it on again gives files that failed another chance
                    self.s["files"] = {k: v for k, v in self.s["files"].items() if not v.get("error")}
                self.s[what] = {"on": on, "path": rel}
                self._save()
        self.wake.set()
        return self.public()

    # ----------------------------------------------------------- originals
    @staticmethod
    def _own(path, parent, mode):
        """Give a new file the owner of its folder, so it isn't left belonging to root."""
        try:
            st = os.stat(parent)
            os.chown(path, st.st_uid, st.st_gid)
            os.chmod(path, mode)
        except OSError:
            pass

    def uploaded(self, path, book, base):
        """An EPUB was uploaded: keep a copy if asked to. Returns a warning, or ''."""
        with self.lock:
            if base in self.s["removed"]:      # uploading a book again brings it back
                self.s["removed"].remove(base)
                self._save()
            if not self.s["keep"]["on"]:
                return ""
            tmp = None
            try:
                folder = resolve(self.s["keep"]["path"])
                if not os.path.isdir(folder):
                    raise ValueError("the folder for originals is no longer there")
                stem, n = file_name(book)[:-5], 1
                while True:
                    final = os.path.join(folder, stem + (f" ({n})" if n > 1 else "") + ".epub")
                    if not os.path.lexists(final):
                        tmp = os.path.join(folder, f".{os.path.basename(path)}.part")
                        shutil.copyfile(path, tmp)
                        self._own(tmp, folder, 0o664)
                        os.rename(tmp, final)
                        break
                    if os.path.isfile(final) and filecmp.cmp(path, final, shallow=False):
                        break                  # this very file is already kept
                    n += 1
                st = os.stat(final)
                self.s["files"][self._rel(final)] = {"size": st.st_size, "mtime": int(st.st_mtime), "base": base}
                self._save()
                return ""
            except Exception as e:
                print("could not keep original", base, e, flush=True)
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
                return f"The original wasn't saved: {getattr(e, 'strerror', None) or e}"

    def originals(self):
        """book base name -> absolute path of its EPUB, for those still there."""
        with self.lock:
            files = list(self.s["files"].items())
        out = {}
        for rel, f in files:
            if f.get("base") and f["base"] not in out:
                try:
                    p = resolve(rel)
                except ValueError:
                    continue
                if os.path.isfile(p):
                    out[f["base"]] = p
        return out

    def book_removed(self, base):
        with self.lock:
            if base.startswith("epub_") and base not in self.s["removed"]:
                self.s["removed"].append(base)
                self._save()

    # ------------------------------------------------------ watched folder
    def _watching(self, rel):
        return self.s["watch"]["on"] and self.s["watch"]["path"] == rel

    def scan(self):
        with self.lock:
            rel = self.s["watch"]["path"]
            if not self._watching(rel):
                return
        try:
            folder = resolve(rel)
            if not os.path.isdir(folder):
                raise ValueError
        except ValueError:
            self.problem = "This folder can't be found right now"
            return
        found = list_epubs(folder)
        with self.lock:
            self.problem, self.present = "", [self._rel(p) for p, _, _ in found]
            todo = [x for x in found if not self._known(x)]
        if todo:
            time.sleep(SETTLE)
        self.checked = int(time.time())
        errors = []
        try:
            for i, (path, size, mtime) in enumerate(todo):
                if not self._watching(rel):
                    break
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if (st.st_size, int(st.st_mtime)) != (size, mtime):
                    continue                   # still being copied: next look
                name = os.path.basename(path)
                self.progress = {"active": True, "folder": os.path.basename(folder), "title": name,
                                 "n": i + 1, "total": len(todo), "errors": list(errors)}
                err = self._add(path, size, mtime)
                if err:
                    errors.append({"file": name, "error": err})
        finally:
            if todo:
                self.progress = {**self.progress, "active": False, "errors": errors, "finished": int(time.time())}

    def _known(self, item):
        path, size, mtime = item
        f = self.s["files"].get(self._rel(path))
        return bool(f) and (f["size"], f["mtime"]) == (size, mtime)

    def _add(self, path, size, mtime):
        """Convert one EPUB from the folder. Returns an error message, or ''."""
        rel, base, err = self._rel(path), None, ""
        try:
            if size > epub.MAX_UPLOAD:
                raise epub.EpubError("Bigger than 1 GB")
            book, base = epub.peek(path)
            with self.lock:
                old = self.s["files"].get(rel) or {}
                have = {self.base_of(f) for f in self.on_nas()} | self.busy_bases()
                changed = old.get("base") == base  # same book, new file contents
                skip = base in self.s["removed"] or (base in have and not changed)
            if not skip:
                self.progress["title"] = book["title"]
                if shutil.disk_usage(self.zim_dir).free < 3 * size + (200 << 20):
                    return "Not enough free space on the NAS"   # not remembered, so it is tried again
                err = self.converter.convert(path, book, base, os.path.basename(path))
        except epub.EpubError as e:
            err = str(e)
        except Exception as e:
            err = f"Could not read this file: {getattr(e, 'strerror', None) or e}"
        with self.lock:
            self.s["files"][rel] = {"size": size, "mtime": mtime, **({"error": err} if err else {"base": base})}
            self._save()
        return err

    def loop(self):
        while True:
            self.wake.clear()
            try:
                self.scan()
            except Exception as e:
                print("folder scan failed", e, flush=True)
            self.wake.wait(SCAN_EVERY)
