"""Index every book for The Offline Ark.

Covers PDF, EPUB, TXT and MD files in the kit's manuals folder (including subfolders) and the PDFs
bundled inside the Kiwix libraries (post-disaster, medicine, water, food, knots, canning, military
medicine). Re-run after adding books: only new or changed files are processed.

Each passage keeps the section heading it sits under (so "Disinfecting surfaces" and "Treating drinking
water" stay distinguishable), its position in the book (so neighbouring passages can be added for context),
and each book records its publication year (so newer guidance can be preferred) and whether it is a copy
of another book (copies are skipped in search).
"""
import glob
import hashlib
import os
import re
import sqlite3
import statistics
import sys
import time

import pymupdf
from libzim.reader import Archive

from common import DB_PATH, LIBRARY_DIR, MANUALS_DIR, is_book, split_chunks, zim_ready

pymupdf.TOOLS.mupdf_display_errors(False)

SCHEMA_VERSION = 2
# Large article libraries are searched through their own Kiwix index instead.
MAX_ENTRIES_TO_SCAN = 200_000
THIS_YEAR = time.localtime().tm_year
DUPLICATE_SIMILARITY = 0.5


def connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    # WAL lets the chat keep searching while new books are being indexed in the background.
    con.execute("PRAGMA journal_mode=WAL")
    if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        con.executescript("DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS docs;")
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,            -- 'file' or 'zim'
            container TEXT NOT NULL,       -- zim file name, or '' for files
            path TEXT NOT NULL,            -- file path relative to manuals, or entry path inside the zim
            title TEXT NOT NULL,
            stamp TEXT NOT NULL,           -- size:mtime used to detect changes
            hash TEXT NOT NULL DEFAULT '', -- sha1 of bundled PDFs, so the same file in two libraries indexes once
            pages INTEGER NOT NULL,        -- pages with readable text
            total_pages INTEGER NOT NULL DEFAULT 0,
            year INTEGER,                  -- publication year if it could be found
            dup_of INTEGER,                -- id of the book this is a copy of (copies are left out of search)
            ocr INTEGER NOT NULL DEFAULT 0, -- 1 when the text came from OCR of scanned pages
            UNIQUE (kind, container, path)
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
            text, heading, title UNINDEXED, page UNINDEXED, doc_id UNINDEXED, seq UNINDEXED,
            tokenize = 'porter unicode61'
        );
    """)
    return con


# ---------- reading pages with their headings ----------

def body_font_size(doc, sample=25):
    sizes = []
    for page in list(doc)[:sample]:
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    sizes.extend([round(span["size"], 1)] * len(span["text"].strip()))
    return statistics.median(sizes) if sizes else 10.0


def is_heading(text, size, bold, body):
    t = text.strip()
    if not 3 <= len(t) <= 90 or not re.search(r"[A-Za-z]{3}", t) or t.endswith((".", ",", ";")):
        return False
    if re.fullmatch(r"[\d\W]+|page \d+|.*\d+ of \d+.*", t, re.I):
        return False
    letters = [c for c in t if c.isalpha()]
    upper = sum(c.isupper() for c in letters) / max(1, len(letters))
    return size >= body * 1.18 or (bold and len(t) <= 70) or (upper > 0.85 and len(t.split()) >= 2 and len(t) <= 60)


def pdf_sections(doc):
    """Yield (page_no, heading, text) for each section of each page, carrying headings across pages."""
    body = body_font_size(doc)
    heading = ""
    for i, page in enumerate(doc):
        parts, buf = [], []
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                text = "".join(s["text"] for s in spans)
                if not text.strip():
                    continue
                size = max(s["size"] for s in spans)
                bold = any(s["flags"] & 16 for s in spans)
                if is_heading(text, size, bold, body):
                    if buf:
                        parts.append((heading, "\n".join(buf)))
                        buf = []
                    heading = text.strip()[:120]
                else:
                    buf.append(text)
            buf.append("")  # paragraph break between blocks
        if buf:
            parts.append((heading, "\n".join(buf)))
        if not parts:
            yield i + 1, heading, ""
        for h, t in parts:
            yield i + 1, h, t


def text_sections(raw):
    for i, chunk in enumerate(raw.split("\f")):
        yield i + 1, "", chunk


def pdf_title(doc, first_text, fallback):
    """Kiwix bundles name PDFs 'Water (4)'; prefer the PDF's own title or its first line."""
    meta = (doc.metadata or {}).get("title", "").strip()
    if 6 <= len(meta) <= 120 and not re.search(r"\.(docx?|pdf|indd|qxd)$|^microsoft|^untitled", meta, re.I):
        return meta
    for line in first_text.splitlines():
        line = line.strip()
        if 8 <= len(line) <= 100 and re.search(r"[A-Za-z]{4}", line):
            return line
    return fallback


YEARS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "years.json")


def known_year(title):
    """Corrections for books whose year cannot be read reliably (search\\years.json: title words -> year)."""
    try:
        import json
        with open(YEARS_FILE, encoding="utf-8") as f:
            for words, year in json.load(f).items():
                if words.lower() in title.lower():
                    return int(year)
    except (OSError, ValueError):
        pass
    return None


def find_year(title, first_text, meta=None):
    """Publication year: a known correction, the year in the title, else the latest plausible year on the
    first pages."""
    known = known_year(title)
    if known:
        return known
    m = re.search(r"\b(19[4-9]\d|20[0-4]\d)\b", title)
    if m and int(m.group(1)) <= THIS_YEAR:
        return int(m.group(1))
    years = [int(y) for y in re.findall(r"\b(19[4-9]\d|20[0-4]\d)\b", first_text) if int(y) <= THIS_YEAR]
    if years:
        return max(years)
    date = (meta or {}).get("creationDate", "") or (meta or {}).get("modDate", "")
    m = re.match(r"D:(\d{4})", date)
    return int(m.group(1)) if m and 1990 <= int(m.group(1)) <= THIS_YEAR else None


# ---------- storing ----------

def store(con, kind, container, path, title, stamp, sections, total_pages, year=None, digest="", ocr=0):
    """Replace one document's passages. Returns (pages_with_text, passage_count)."""
    old = con.execute("SELECT id FROM docs WHERE kind=? AND container=? AND path=?", (kind, container, path)).fetchone()
    if old:
        con.execute("DELETE FROM chunks WHERE doc_id=?", (old[0],))
        con.execute("DELETE FROM docs WHERE id=?", (old[0],))
    cur = con.execute(
        "INSERT INTO docs (kind, container, path, title, stamp, hash, pages, total_pages, year, ocr) "
        "VALUES (?,?,?,?,?,?,0,?,?,?)", (kind, container, path, title, stamp, digest, total_pages, year, ocr))
    doc_id = cur.lastrowid
    pages_with_text, seq = set(), 0
    for page_no, heading, text in sections:
        for part in split_chunks(text):
            con.execute("INSERT INTO chunks (text, heading, title, page, doc_id, seq) VALUES (?,?,?,?,?,?)",
                        (part, heading, title, page_no, doc_id, seq))
            pages_with_text.add(page_no)
            seq += 1
    con.execute("UPDATE docs SET pages=? WHERE id=?", (len(pages_with_text), doc_id))
    return len(pages_with_text), seq


def unchanged(con, kind, container, path, stamp):
    row = con.execute("SELECT stamp FROM docs WHERE kind=? AND container=? AND path=?", (kind, container, path)).fetchone()
    return row is not None and row[0] == stamp


def read_pdf(doc, fallback_title):
    sections = list(pdf_sections(doc))
    first_text = "\n".join(t for p, _, t in sections if p <= 3)
    return sections, first_text, pdf_title(doc, first_text, fallback_title)


def index_files(con, report):
    files = [f for f in glob.glob(os.path.join(MANUALS_DIR, "**", "*"), recursive=True)
             if is_book(f)]
    for f in sorted(files):
        st = os.stat(f)
        stamp = f"{st.st_size}:{int(st.st_mtime)}"
        rel = os.path.relpath(f, MANUALS_DIR)  # relative, so the index still works when the kit moves drives
        if unchanged(con, "file", "", rel, stamp):
            continue
        title = os.path.splitext(os.path.basename(f))[0]
        try:
            if f.lower().endswith((".txt", ".md")):
                with open(f, encoding="utf-8", errors="replace") as fh:
                    raw = fh.read()
                sections, first_text, total, meta = list(text_sections(raw)), raw[:5000], raw.count("\f") + 1, None
            else:
                with pymupdf.open(f) as doc:
                    sections, first_text, _ = read_pdf(doc, title)
                    total, meta = doc.page_count, doc.metadata
        except Exception as e:
            report.append(("error", title, str(e)))
            continue
        got, n = store(con, "file", "", rel, title, stamp, sections, total, find_year(title, first_text, meta))
        report.append(("ok" if got else "no-text", title, f"{got}/{total} pages, {n} passages"))
        con.commit()


def index_zim_pdfs(con, report):
    for zim_path in sorted(glob.glob(os.path.join(LIBRARY_DIR, "*.zim"))):
        zim = os.path.basename(zim_path)
        if not zim_ready(zim_path):
            report.append(("skip", zim, "still downloading"))
            continue
        a = Archive(zim_path)
        if a.entry_count > MAX_ENTRIES_TO_SCAN:
            continue
        stamp = f"{os.path.getsize(zim_path)}"
        library = a.get_metadata("Title").decode() if "Title" in a.metadata_keys else zim
        for i in range(a.entry_count):
            entry = a.get_entry_by_id(i)
            if entry.is_redirect:
                continue
            item = entry.get_item()
            if not item.mimetype.startswith("application/pdf"):
                continue
            if unchanged(con, "zim", zim, entry.path, stamp):
                continue
            data = bytes(item.content)
            digest = hashlib.sha1(data).hexdigest()
            if con.execute("SELECT 1 FROM docs WHERE hash=? AND NOT (container=? AND path=?)",
                           (digest, zim, entry.path)).fetchone():
                continue
            fallback = os.path.splitext(entry.title or os.path.basename(entry.path))[0]
            try:
                with pymupdf.open(stream=data, filetype="pdf") as doc:
                    sections, first_text, short = read_pdf(doc, fallback)
                    total, meta = doc.page_count, doc.metadata
            except Exception as e:
                report.append(("error", f"{library}: {fallback}", str(e)))
                continue
            title = f"{library}: {short}"
            got, n = store(con, "zim", zim, entry.path, title, stamp, sections, total,
                           find_year(short, first_text, meta), digest)
            report.append(("ok" if got else "no-text", title, f"{got}/{total} pages, {n} passages"))
        con.commit()


def forget_missing(con, report):
    """Drop books that were deleted or renamed in the manuals folder."""
    for doc_id, rel, title in con.execute("SELECT id, path, title FROM docs WHERE kind='file'").fetchall():
        if not os.path.isfile(os.path.join(MANUALS_DIR, rel)):
            con.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            con.execute("DELETE FROM docs WHERE id=?", (doc_id,))
            con.execute("UPDATE docs SET dup_of=NULL WHERE dup_of=?", (doc_id,))
            report.append(("removed", title, "file no longer in manuals"))
    con.commit()


# ---------- duplicate books ----------

def _shingles(con, doc_id, limit=60):
    rows = con.execute("SELECT text FROM chunks WHERE doc_id=? ORDER BY seq LIMIT ?", (doc_id, limit)).fetchall()
    words = re.findall(r"[a-z]{3,}", " ".join(r[0] for r in rows).lower())
    return {hash(" ".join(words[i:i + 6])) for i in range(0, max(0, len(words) - 5))}


def mark_duplicates(con, report):
    """The same manual can arrive several times (manuals folder, two Kiwix collections). Keep one copy in
    search: the manuals folder first, then the newest, then the most complete."""
    docs = con.execute("SELECT id, kind, title, pages, year FROM docs WHERE pages > 0").fetchall()
    sets = {d[0]: _shingles(con, d[0]) for d in docs}
    rank = sorted(docs, key=lambda d: (d[1] != "file", -(d[4] or 0), -d[3]))
    kept = []
    con.execute("UPDATE docs SET dup_of=NULL")
    for d in rank:
        s = sets[d[0]]
        original = None
        for k in kept:
            ks = sets[k[0]]
            if s and ks and len(s & ks) / min(len(s), len(ks)) >= DUPLICATE_SIMILARITY:
                original = k
                break
        if original:
            con.execute("UPDATE docs SET dup_of=? WHERE id=?", (original[0], d[0]))
            report.append(("copy", d[2], f"same as {original[2]}"))
        else:
            kept.append(d)
    con.commit()


def finish(con, report):
    mark_duplicates(con, report)
    con.execute("INSERT INTO chunks(chunks) VALUES('optimize')")
    con.commit()


def index_manuals():
    """Index only the manuals folder (fast). Used by the server when books are added or removed."""
    con = connect()
    report = []
    try:
        forget_missing(con, report)
        index_files(con, report)
        if report:
            finish(con, report)
    finally:
        con.close()
    return report


def main():
    con = connect()
    report = []
    forget_missing(con, report)
    index_files(con, report)
    index_zim_pdfs(con, report)
    finish(con, report)

    for status, title, detail in report:
        print(f"[{status:7}] {title}  ({detail})")
    no_text = [t for s, t, _ in report if s == "no-text"]
    docs, chunks = con.execute("SELECT COUNT(*), (SELECT COUNT(*) FROM chunks) FROM docs").fetchone()
    copies = con.execute("SELECT COUNT(*) FROM docs WHERE dup_of IS NOT NULL").fetchone()[0]
    print(f"\nIndex: {docs} documents ({copies} copies left out of search), {chunks} passages.")
    if no_text:
        print("\nThese have no readable text (scanned pages?) and cannot be searched until converted with OCR:")
        for t in no_text:
            print(f"  - {t}")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
