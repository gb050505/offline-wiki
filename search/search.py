"""Search every reference: Kiwix article libraries (their built-in full-text index) and the book index.

Usage for testing:  python search.py "heat stroke treatment"
"""
import glob
import os
import sqlite3
import sys
import threading
from dataclasses import dataclass, field

from libzim.reader import Archive
from libzim.search import Query, Searcher
from libzim.suggestion import SuggestionSearcher

from common import DB_PATH, LIBRARY_DIR, html_to_text, overlap_score, split_chunks, terms, zim_ready

HITS_PER_ZIM = 6
HITS_FROM_BOOKS = 30
MAX_PASSAGES = 6
MAX_PER_DOCUMENT = 2
ARTICLE_SLOTS = 1
RRF_K = 10
VECTOR_WEIGHT = 2.0  # one meaning-based list against several keyword lists
# Every library returns a "best" hit even when nothing fits, so off-topic libraries count for less.
LIBRARY_WEIGHT = {"WikiMed Medical Encyclopedia": 1.0, "NHS' Medicines A to Z": 1.0, "Knots by Wikipedia": 0.8,
                  "Wikipedia": 0.6, "iFixit in English": 0.4, "Wikivoyage": 0.3}
MIN_ARTICLE_COVERAGE = 0.6  # share of the query's words an article passage must contain
# Wikipedia's portal and project pages are link lists that match many words but say little.
NAVIGATION_PAGES = ("Portal:", "Wikipedia:", "Template:", "Category:", "Help:", "Special:")
PASSAGE_CHARS = 1500
TITLE_SPANS = 6     # runs of question words looked up as article titles
TITLE_WEIGHT = 2.0  # an article named in the question is very likely the one wanted


@dataclass
class Passage:
    text: str
    library: str        # e.g. "WikiMed Medical Encyclopedia" or "Manual"
    title: str          # article or book title
    page: int = 0       # PDF page, 0 for articles
    link: str = ""      # URL on the local server to open the source
    score: float = 0.0
    key: str = field(default="", repr=False)
    heading: str = ""   # section heading the passage sits under
    year: int = None    # publication year of the book or library edition
    doc_id: int = None  # book passages only
    seq: int = None     # position of the passage in its book
    rowid: int = None   # passage id in books.db

    def label(self):
        year = f" ({self.year})" if self.year and str(self.year) not in self.title else ""
        where = f", page {self.page}" if self.page else ""
        name = f"{self.library}: {self.title}" if self.library != self.title.split(":")[0] else self.title
        return f"{name}{year}{where}"


class Library:
    """Opens the article ZIMs once and keeps them; archives are safe to search from one thread at a time."""

    def __init__(self):
        self.zims = {}
        self.years = {}
        self.lock = threading.Lock()
        self.refresh()

    def refresh(self):
        for path in glob.glob(os.path.join(LIBRARY_DIR, "*.zim")):
            name = os.path.basename(path)
            if name in self.zims or not zim_ready(path):
                continue
            try:
                a = Archive(path)
            except Exception:
                continue
            # Libraries that are bundles of PDFs are covered by the book index instead.
            if not a.has_fulltext_index or a.article_count < 50:
                continue
            title = a.get_metadata("Title").decode() if "Title" in a.metadata_keys else name
            self.zims[name] = (a, title)
            try:
                self.years[name] = int(a.get_metadata("Date").decode()[:4])
            except Exception:
                self.years[name] = None

    def search_zims(self, query, qterms):
        out = []
        with self.lock:
            for name, (a, lib_title) in self.zims.items():
                try:
                    results = Searcher(a).search(Query().set_query(query)).get_results(0, HITS_PER_ZIM)
                except RuntimeError as e:  # e.g. a query Xapian cannot parse; other errors should surface
                    print(f"[search] {lib_title}: {e}", file=sys.stderr)
                    continue
                for result in results:
                    # Newer libzim returns SearchResult objects, older versions plain path strings.
                    path = getattr(result, "path", result)
                    if str(path).startswith(NAVIGATION_PAGES):
                        continue
                    try:
                        entry = a.get_entry_by_path(path)
                        item = entry.get_item()
                        if not item.mimetype.startswith("text/html"):
                            continue
                        text = html_to_text(bytes(item.content).decode("utf-8", "replace"))
                    except KeyError:  # entry listed in the index but missing from the archive
                        continue
                    best = best_chunk(text, qterms)
                    if best:
                        chunk, score = best
                        out.append(Passage(chunk, lib_title, entry.title, 0, f"/zim/{name}/{path}", score, f"{name}/{path}",
                                           year=self.years.get(name)))
        return out

    def title_matches(self, question):
        """Articles whose whole title is named in the question ("2026 FIFA World Cup", "heat stroke").

        Full-text search ranks such an article below lists that repeat the words, so the article about
        the thing asked for can be missed. Titles are looked up for runs of the question's words.
        """
        qterms = terms(question)
        phrase = f" {' '.join(qterms)} "
        spans = [" ".join(qterms[i:i + n]) for n in range(min(4, len(qterms)), 1, -1) for i in range(len(qterms) - n + 1)]
        out, seen = [], set()
        with self.lock:
            for name, (a, lib_title) in self.zims.items():
                for span in spans[:TITLE_SPANS]:
                    try:
                        paths = list(SuggestionSearcher(a).suggest(span).get_results(0, 5))
                    except RuntimeError:
                        continue
                    for path in paths:
                        path = getattr(path, "path", path)
                        if (name, path) in seen or str(path).startswith(NAVIGATION_PAGES):
                            continue
                        seen.add((name, path))
                        try:
                            entry = a.get_entry_by_path(path)
                            title_terms = terms(entry.title)
                            # The title's words must appear together and in order, so "treat heat stroke" finds
                            # "Heat stroke" but not "Heat treat".
                            if len(title_terms) < 2 or f" {' '.join(title_terms)} " not in phrase:
                                continue
                            item = entry.get_item()
                            if not item.mimetype.startswith("text/html"):
                                continue
                            text = html_to_text(bytes(item.content).decode("utf-8", "replace"))
                        except KeyError:
                            continue
                        best = best_chunk(text, qterms)
                        if best:
                            out.append(Passage(best[0], lib_title, entry.title, 0, f"/zim/{name}/{path}", best[1],
                                               f"{name}/{path}", year=self.years.get(name)))
        return out


def best_chunk(text, qterms):
    best = None
    for chunk in split_chunks(text, PASSAGE_CHARS):
        s = overlap_score(chunk, qterms)
        if s and (best is None or s > best[1]):
            best = (chunk, s)
    return best


BOOK_COLUMNS = "c.rowid, c.text, c.heading, c.title, c.page, c.seq, d.kind, d.id, d.year"


def _book_passage(row, qterms):
    rowid, text, heading, title, page, seq, kind, doc_id, year = row
    library, _, short = title.partition(": ") if kind == "zim" else ("Manual", "", title)
    return Passage(text, library, short or title, int(page), f"/book/{doc_id}#page={page}",
                   overlap_score(text, qterms), f"book{doc_id}/{page}", heading or "", year, doc_id, int(seq), rowid)


def _db():
    return sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)


def search_books(query, qterms):
    if not os.path.exists(DB_PATH) or not qterms:
        return []
    match = " OR ".join(f'"{t}"' for t in qterms)
    con = _db()
    rows = con.execute(
        f"""SELECT {BOOK_COLUMNS} FROM chunks c JOIN docs d ON d.id = c.doc_id
            WHERE chunks MATCH ? AND d.dup_of IS NULL ORDER BY bm25(chunks, 1.0, 2.0) LIMIT ?""",
        (match, HITS_FROM_BOOKS)).fetchall()
    con.close()
    return [_book_passage(r, qterms) for r in rows]


def books_by_rowid(rowids, qterms):
    """Book passages for passage ids found by the meaning-based (vector) search, in the same order."""
    if not rowids:
        return []
    con = _db()
    marks = ",".join("?" * len(rowids))
    rows = con.execute(f"""SELECT {BOOK_COLUMNS} FROM chunks c JOIN docs d ON d.id = c.doc_id
                           WHERE c.rowid IN ({marks}) AND d.dup_of IS NULL""", rowids).fetchall()
    con.close()
    order = {r: i for i, r in enumerate(rowids)}
    return [_book_passage(r, qterms) for r in sorted(rows, key=lambda r: order[r[0]])]


def with_neighbours(passages, chars=500):
    """Add the end of the previous passage and the start of the next one from the same book, so a step
    or dose is not cut off from the sentence that explains when it applies."""
    if not os.path.exists(DB_PATH):
        return passages
    con = _db()
    for p in passages:
        if p.doc_id is None or p.seq is None:
            continue
        rows = dict(con.execute("SELECT seq, text FROM chunks WHERE doc_id=? AND seq IN (?, ?)",
                                (p.doc_id, p.seq - 1, p.seq + 1)).fetchall())
        before, after = rows.get(p.seq - 1, ""), rows.get(p.seq + 1, "")
        if before:
            p.text = "..." + before[-chars:].lstrip() + "\n" + p.text
        if after:
            p.text = p.text + "\n" + after[:chars].rstrip() + "..."
    con.close()
    return passages


def search(library, queries, question, max_passages=None):
    """Run every query against all sources and return the best few passages, varied across documents.

    Results are combined with reciprocal rank fusion: a passage that ranks well for several queries,
    or very well for one, beats one that merely contains many common words.
    """
    qterms = terms(question)
    found, fused = {}, {}
    # Meaning-based search over the books finds passages that use different words ("rehydration salts"
    # for "electrolyte drink"). It is optional: without the embedding model the keyword search still works.
    try:
        from embeddings import vector_search
        vector_lists = [(VECTOR_WEIGHT, books_by_rowid(vector_search(question), qterms))]
    except Exception as e:
        print(f"[search] meaning-based search unavailable: {e}", file=sys.stderr)
        vector_lists = []
    vector_lists.append((TITLE_WEIGHT, library.title_matches(question)))
    for weight, results in vector_lists:
        for rank, p in enumerate(results):
            fused[p.key] = fused.get(p.key, 0.0) + weight / (RRF_K + rank)
            found.setdefault(p.key, p)
    for q in queries:
        qt = terms(q) or qterms
        lists = [(1.0, search_books(q, qt))]
        by_zim = {}
        for p in library.search_zims(q, qt):
            low = p.text.lower()
            if sum(t in low for t in qt) / len(qt) >= MIN_ARTICLE_COVERAGE:
                by_zim.setdefault(p.library, []).append(p)
        lists += [(LIBRARY_WEIGHT.get(lib, 0.6), sorted(v, key=lambda x: x.score, reverse=True)) for lib, v in by_zim.items()]
        for weight, results in lists:
            for rank, p in enumerate(results):
                fused[p.key] = fused.get(p.key, 0.0) + weight / (RRF_K + rank)
                found.setdefault(p.key, p)
    for key, p in found.items():
        # Small tie-breaker for passages that contain the question's own words.
        p.score = fused[key] + overlap_score(p.text, qterms) / 1000
    ranked = sorted(found.values(), key=lambda x: x.score, reverse=True)
    # Books dominate keyword scores, so keep two slots for encyclopedia articles that match well.
    articles = [p for p in ranked if not p.page and ranked and p.score >= 0.6 * ranked[0].score][:ARTICLE_SLOTS]
    ranked = articles + [p for p in ranked if p not in articles]
    picked, per_doc = [], {}
    for p in ranked:
        doc = p.key.split("/")[0] if p.page else p.key
        if per_doc.get(doc, 0) >= MAX_PER_DOCUMENT:
            continue
        if any(p.text[:200] == q.text[:200] for q in picked):
            continue
        per_doc[doc] = per_doc.get(doc, 0) + 1
        picked.append(p)
        if len(picked) == (max_passages or MAX_PASSAGES):
            break
    return picked


if __name__ == "__main__":
    import time
    q = " ".join(sys.argv[1:]) or "water purification bleach"
    lib = Library()
    print("Article libraries:", ", ".join(t for _, t in lib.zims.values()))
    t = time.time()
    for p in search(lib, [q], q):
        print(f"\n[{p.score:.1f}] {p.label()}\n    {p.text[:260].replace(chr(10), ' ')}...")
    print(f"\n{time.time() - t:.2f} s")
