"""Pictures from the sources, shown under an answer.

Book passages: if the cited PDF page has a drawing or photo, the page itself is shown as a picture (rendered
by PyMuPDF), because figures in manuals only make sense with their labels and captions.
Encyclopedia articles: the first real images in the article (not icons), with their captions.
"""
import hashlib
import os
import re
import sqlite3
from html import unescape
from posixpath import dirname, join, normpath
from urllib.parse import quote, unquote

import pymupdf
from libzim.reader import Archive

from common import DB_PATH, LIBRARY_DIR, MANUALS_DIR, SEARCH_DIR

PAGE_CACHE = os.path.join(SEARCH_DIR, "cache", "pages")
MIN_IMAGE_SHARE = 0.06   # an image must cover this much of the page to count as a figure
MIN_DRAWINGS = 40        # or the page has this many vector shapes (line drawings, diagrams)
MAX_PER_ARTICLE = 2


def _open_book(doc_id):
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    row = con.execute("SELECT kind, container, path, ocr FROM docs WHERE id=?", (doc_id,)).fetchone()
    con.close()
    if not row:
        return None, 0
    kind, container, path, ocr = row
    if kind == "file":
        return pymupdf.open(os.path.join(MANUALS_DIR, path)), ocr
    item = Archive(os.path.join(LIBRARY_DIR, container)).get_entry_by_path(path).get_item()
    return pymupdf.open(stream=bytes(item.content), filetype="pdf"), ocr


def page_has_figure(page, scanned):
    if scanned:
        return False  # a scanned page is all picture; the text answer already covers it
    area = abs(page.rect)
    for info in page.get_image_info():
        if abs(pymupdf.Rect(info["bbox"]) & page.rect) / area >= MIN_IMAGE_SHARE:
            return True
    return len(page.get_drawings()) >= MIN_DRAWINGS


def book_figure(doc_id, page_no):
    try:
        doc, ocr = _open_book(doc_id)
        if doc is None or not 1 <= page_no <= doc.page_count:
            return False
        with doc:
            return page_has_figure(doc[page_no - 1], bool(ocr))
    except Exception:
        return False


def render_page(doc_id, page_no, width=900):
    """PNG of one book page, cached on disk."""
    os.makedirs(PAGE_CACHE, exist_ok=True)
    path = os.path.join(PAGE_CACHE, f"{doc_id}-{page_no}-{width}.png")
    if not os.path.exists(path):
        doc, _ = _open_book(doc_id)
        if doc is None:
            return None
        with doc:
            if not 1 <= page_no <= doc.page_count:
                return None
            page = doc[page_no - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(width / page.rect.width, width / page.rect.width))
            pix.save(path + ".tmp.png")
        os.replace(path + ".tmp.png", path)
    with open(path, "rb") as f:
        return f.read()


IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)


def _attr(tag, name):
    m = re.search(rf'\b{name}\s*=\s*"([^"]*)"', tag, re.I) or re.search(rf"\b{name}\s*=\s*'([^']*)'", tag, re.I)
    return unescape(m.group(1)) if m else ""


def article_images(archive, zim_name, entry_path):
    """First real pictures in an encyclopedia article, as (url, caption) pairs."""
    try:
        entry = archive.get_entry_by_path(entry_path)
        if entry.is_redirect:
            entry = entry.get_redirect_entry()
        html = bytes(entry.get_item().content).decode("utf-8", "replace")
    except Exception:
        return []
    out = []
    for tag in IMG_TAG.findall(html):
        src = _attr(tag, "src")
        width = _attr(tag, "width")
        if not src or src.startswith(("data:", "http")) or (width.isdigit() and int(width) < 80):
            continue
        if re.search(r"icon|logo|flag|symbol|edit|arrow|\.svg$", src, re.I):
            continue
        # src is URL-encoded in the HTML; the archive stores the plain path, and the link re-encodes it once.
        resolved = normpath(join(dirname(entry.path), unquote(src))).lstrip("/")
        out.append((f"/zim/{zim_name}/{quote(resolved)}", _attr(tag, "alt")))
        if len(out) >= MAX_PER_ARTICLE:
            break
    return out


def figures_for(library, passages):
    """Pictures for the passages given to the AI, numbered like the sources."""
    out = []
    for n, p in enumerate(passages, 1):
        if p.doc_id is not None and p.page:
            if book_figure(p.doc_id, p.page):
                out.append({"n": n, "src": f"/pageimg/{p.doc_id}/{p.page}", "caption": f"{p.label()}", "link": p.link})
        elif p.link.startswith("/zim/"):
            name, _, entry_path = p.link[len("/zim/"):].partition("/")
            with library.lock:
                pair = library.zims.get(name)
                images = article_images(pair[0], name, entry_path) if pair else []
            for src, alt in images:
                out.append({"n": n, "src": src, "caption": alt or p.title, "link": p.link})
    return out
