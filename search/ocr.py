"""Make scanned books searchable by reading their page images with a local OCR model (glm-ocr in Ollama).

Finds books whose pages have little or no text, renders each such page, and stores the recognised text in
the index (marked as OCR). Page results are cached in search\\cache\\ocr, so an interrupted run resumes where
it stopped. Run again after adding scanned books:  python ocr.py
"""
import base64
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.request

import pymupdf
from libzim.reader import Archive

from common import DB_PATH, LIBRARY_DIR, MANUALS_DIR, OLLAMA_URL, SEARCH_DIR
from index_books import connect, finish, store

OCR_MODEL = "glm-ocr"
OCR_PROMPT = "Text Recognition:"
CACHE = os.path.join(SEARCH_DIR, "cache", "ocr")
DPI = 150
MAX_SIDE = 1800  # pixels
MIN_TEXT_SHARE = 0.5  # books with text on fewer than half their pages are treated as scanned


def _ocr_png(png):
    payload = {"model": OCR_MODEL, "prompt": OCR_PROMPT, "images": [base64.b64encode(png).decode()],
               "stream": False, "keep_alive": "10m", "options": {"temperature": 0, "num_predict": 3000}}
    req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read()).get("response", "").strip()


def _open(kind, container, path):
    if kind == "file":
        return pymupdf.open(os.path.join(MANUALS_DIR, path))
    item = Archive(os.path.join(LIBRARY_DIR, container)).get_entry_by_path(path).get_item()
    return pymupdf.open(stream=bytes(item.content), filetype="pdf")


# Read the most useful handbooks first, since a full pass takes hours.
PRIORITY = ("special forces medical", "bandaging", "childbirth", "family guide", "first aid", "knots", "foraging")


def scanned_books():
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    rows = con.execute("""SELECT id, kind, container, path, title, stamp, hash, pages, total_pages, year
                          FROM docs WHERE dup_of IS NULL AND ocr = 0 AND total_pages > 0
                          AND pages < total_pages * ?""", (MIN_TEXT_SHARE,)).fetchall()
    con.close()
    # A combined volume whose parts are also in the library (sfhandbook.pdf and sfhandbook-pt1..3) is
    # read once, through its parts.
    def is_combined(r):
        stem = os.path.splitext(r[3])[0]
        parts = [o for o in rows if o is not r and o[2] == r[2] and os.path.splitext(o[3])[0].startswith(stem + "-")]
        return bool(parts) and sum(o[8] for o in parts) >= r[8] * 0.9
    books = [r for r in rows if not is_combined(r)]

    def rank(r):
        title = r[4].lower()
        return next((i for i, k in enumerate(PRIORITY) if k in title), len(PRIORITY))
    return sorted(books, key=rank)


def ocr_book(row, log=print):
    doc_id, kind, container, path, title, stamp, digest, pages, total, year = row
    key = hashlib.sha1(f"{kind}|{container}|{path}|{stamp}".encode()).hexdigest()[:16]
    cache = os.path.join(CACHE, key)
    os.makedirs(cache, exist_ok=True)
    sections, t = [], time.time()
    with _open(kind, container, path) as doc:
        for i, page in enumerate(doc):
            text = page.get_text("text").strip()
            if len(text) < 40:  # no real text layer: read the picture
                cached = os.path.join(cache, f"{i + 1}.txt")
                if os.path.exists(cached):
                    text = open(cached, encoding="utf-8").read()
                else:
                    # Large-format scans at 150 dpi exceed what the OCR model accepts: cap the longer side.
                    scale = min(DPI / 72, MAX_SIDE / max(page.rect.width, page.rect.height))
                    text = _ocr_png(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png"))
                    with open(cached, "w", encoding="utf-8") as f:
                        f.write(text)
            heading = ""
            for line in text.splitlines():  # the OCR model marks headings with '#'
                if line.startswith("#"):
                    heading = line.lstrip("# ").strip()[:120]
                    break
            sections.append((i + 1, heading, text.replace("#", "")))
            if (i + 1) % 10 == 0:
                log(f"  {title}: page {i + 1} of {doc.page_count} ({time.time() - t:.0f} s)")
    con = connect()
    try:
        got, n = store(con, kind, container, path, title, stamp, sections, total, year, digest, ocr=1)
        con.commit()
    finally:
        con.close()
    return got, n


def main():
    books = scanned_books()
    print(f"{len(books)} scanned books to read:")
    for b in books:
        print(f"  - {b[4]} ({b[8]} pages)")
    for b in books:
        try:
            got, n = ocr_book(b)
            print(f"[ok] {b[4]}: {got} pages, {n} passages")
        except Exception as e:
            print(f"[error] {b[4]}: {e}")
    con = connect()
    finish(con, [])
    con.close()


if __name__ == "__main__":
    sys.exit(main())
