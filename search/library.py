"""The Library tab: lists every book and collection, serves them for reading, accepts new books and
indexes them in the background so the AI can search them without running Update Book Index.cmd.
"""
import glob
import hashlib
import os
import re
import sqlite3
import threading
import time

import pymupdf

from common import BOOK_EXTENSIONS, DB_PATH, MANUALS_DIR, SEARCH_DIR, is_book
from index_books import index_manuals

CACHE_DIR = os.path.join(SEARCH_DIR, "cache")
MAX_UPLOAD = 1_000_000_000  # 1 GB per book
WATCH_SECONDS = 15


def _manual_files():
    return sorted(f for f in glob.glob(os.path.join(MANUALS_DIR, "**", "*"), recursive=True)
                  if os.path.isfile(f) and is_book(f))


def _signature():
    out = []
    for f in _manual_files():
        try:
            st = os.stat(f)
            out.append((f, st.st_size, int(st.st_mtime)))
        except OSError:
            continue
    return tuple(out)


class Indexer:
    """Watches the manuals folder and indexes new, changed or removed books."""

    def __init__(self):
        self.status = "idle"
        self.last = ""
        self.lock = threading.Lock()
        self._seen = None
        threading.Thread(target=self._watch, daemon=True).start()

    def _log(self, text):
        try:
            with open(os.path.join(SEARCH_DIR, "indexer.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
        except OSError:
            pass

    def _watch(self):
        while True:
            try:
                sig = _signature()
                # Only remember the folder state once an indexing run has actually covered it.
                if sig != self._seen and self.run():
                    self._seen = sig
            except Exception as e:  # the watcher must never die silently
                self._log(f"watch error: {e!r}")
            time.sleep(WATCH_SECONDS)

    def run(self):
        """Index the manuals folder. Returns False if another run was already in progress."""
        if not self.lock.acquire(timeout=120):
            return False
        try:
            self.status = "indexing"
            report = index_manuals()
            if report:
                self._log("; ".join(f"{s}: {t}" for s, t, _ in report))
                try:  # vectors for meaning-based search; keyword search already works without them
                    from embeddings import build
                    added_vectors = build(progress=None)
                    if added_vectors:
                        self._log(f"embedded {added_vectors} passages")
                except Exception as e:
                    self._log(f"embedding skipped: {e!r}")
            added = [t for s, t, _ in report if s == "ok"]
            no_text = [t for s, t, _ in report if s == "no-text"]
            if added or no_text:
                self.last = (f"Indexed {len(added)} book{'s' if len(added) != 1 else ''}" if added else "") + \
                            (f"; {len(no_text)} without readable text (scanned)" if no_text else "")
        except Exception as e:  # keep watching even if one book is damaged
            self.last = f"Indexing problem: {e}"
            self._log(f"index error: {e!r}")
        finally:
            self.status = "idle"
            self.lock.release()
        return True


def listing(zims):
    """Everything the Library tab shows. `zims` is the search Library's {name: (archive, title)}."""
    indexed, zim_pdfs = {}, []
    if os.path.exists(DB_PATH):  # a fresh install has no index until the first books are read
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        indexed = {path: (doc_id, pages) for doc_id, path, pages in
                   con.execute("SELECT id, path, pages FROM docs WHERE kind='file'")}
        zim_pdfs = con.execute("SELECT id, title, pages FROM docs WHERE kind='zim' ORDER BY title").fetchall()
        con.close()

    books = []
    for f in _manual_files():
        rel = os.path.relpath(f, MANUALS_DIR)
        doc = indexed.get(rel)
        books.append({
            "title": os.path.splitext(os.path.basename(f))[0], "folder": os.path.dirname(rel),
            "format": os.path.splitext(f)[1].lstrip(".").lower(), "size": os.path.getsize(f),
            "link": "/manual/" + rel.replace(os.sep, "/"),
            "indexed": bool(doc), "searchable": bool(doc and doc[1]), "pages": doc[1] if doc else None,
        })
    collections = {}
    for doc_id, title, pages in zim_pdfs:
        library, _, name = title.partition(": ")
        collections.setdefault(library, []).append({"title": name or title, "link": f"/book/{doc_id}",
                                                    "pages": pages, "searchable": pages > 0, "format": "pdf"})
    encyclopedias = []
    for name, (archive, title) in sorted(zims.items(), key=lambda kv: kv[1][1]):
        try:
            main = archive.main_entry
            path = main.get_redirect_entry().path if main.is_redirect else main.path
        except Exception:
            path = ""
        encyclopedias.append({"title": title, "articles": archive.article_count, "link": f"/zim/{name}/{path}"})
    return {"books": books, "collections": [{"library": k, "items": v} for k, v in collections.items()],
            "encyclopedias": encyclopedias}


def manual_path(rel):
    """Resolve a /manual/ link to a file inside the manuals folder, or None."""
    full = os.path.realpath(os.path.join(MANUALS_DIR, rel))
    root = os.path.realpath(MANUALS_DIR) + os.sep
    return full if full.startswith(root) and os.path.isfile(full) else None


def readable_pdf(path):
    """Browsers cannot show EPUB, so convert it to PDF once and cache it. Returns (bytes, content type)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        with open(path, "rb") as f:
            return f.read(), "application/pdf"
    if ext in (".txt", ".md"):
        with open(path, "rb") as f:
            return f.read(), "text/plain; charset=utf-8"
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()
    cached = os.path.join(CACHE_DIR, key + ".pdf")
    if not os.path.exists(cached):
        os.makedirs(CACHE_DIR, exist_ok=True)
        with pymupdf.open(path) as doc:
            data = doc.convert_to_pdf()
        with open(cached + ".tmp", "wb") as f:
            f.write(data)
        os.replace(cached + ".tmp", cached)
    with open(cached, "rb") as f:
        return f.read(), "application/pdf"


def safe_name(name):
    """A plain file name for an uploaded book: no folders, no odd characters, allowed extension only."""
    name = os.path.basename(name.replace("\\", "/"))
    stem, ext = os.path.splitext(name)
    if ext.lower() not in BOOK_EXTENSIONS:
        raise ValueError("Only PDF, EPUB, TXT and MD files can be added.")
    stem = re.sub(r"[^\w\-. ()\[\]]+", "_", stem).strip(" .") or "book"
    candidate = os.path.join(MANUALS_DIR, stem + ext.lower())
    n = 2
    while os.path.exists(candidate):
        candidate = os.path.join(MANUALS_DIR, f"{stem} ({n}){ext.lower()}")
        n += 1
    return candidate
