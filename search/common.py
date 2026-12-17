"""Shared paths, settings and text helpers for The Offline Ark."""
import html
import os
import re
import time
from html.parser import HTMLParser

# Everything is located relative to this folder, so the kit runs from any folder or drive, including a USB stick.
SEARCH_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SEARCH_DIR)
LIBRARY_DIR = os.path.join(ROOT, "library")
MANUALS_DIR = os.path.join(ROOT, "manuals")
DB_PATH = os.path.join(SEARCH_DIR, "books.db")

# Portable kits carry their own Ollama and models and run it on a separate port, so they never
# clash with an Ollama already installed on the computer. Otherwise use the installed one.
BUNDLED_OLLAMA = os.path.join(ROOT, "runtime", "ollama", "ollama.exe")
BUNDLED_MODELS = os.path.join(ROOT, "models")
PORTABLE = os.path.exists(BUNDLED_OLLAMA)
OLLAMA_PORT = 11435 if PORTABLE else 11434
OLLAMA_URL = f"http://127.0.0.1:{OLLAMA_PORT}"
INSTALLED_OLLAMA = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
MODEL = "survival"
HOST, PORT = "127.0.0.1", 8787


def ollama_exe():
    return BUNDLED_OLLAMA if PORTABLE else INSTALLED_OLLAMA


def ollama_env():
    """Settings for an Ollama server this app starts: compressed KV cache doubles the usable context."""
    env = dict(os.environ, OLLAMA_FLASH_ATTENTION="1", OLLAMA_KV_CACHE_TYPE="q8_0",
               OLLAMA_HOST=f"127.0.0.1:{OLLAMA_PORT}")
    if PORTABLE:
        env["OLLAMA_MODELS"] = BUNDLED_MODELS
    return env


def graphics_memory_gb():
    """Largest dedicated graphics memory on this PC, read from the display driver registry keys (0 if none)."""
    try:
        import winreg
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        best = 0
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as cls:
            for i in range(winreg.QueryInfoKey(cls)[0]):
                try:
                    with winreg.OpenKey(cls, winreg.EnumKey(cls, i)) as k:
                        size = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
                        best = max(best, int(size))
                except OSError:
                    continue
        return best / 2**30
    except Exception:
        return 0.0


def context_size():
    """Context the model can hold without spilling off the graphics card (measured on an 8 GB RTX 4070)."""
    gb = graphics_memory_gb()
    if gb >= 7.5:
        return 16384
    if gb >= 5.5:
        return 8192
    return 4096  # integrated graphics or processor only: keep prompts small so answers stay usable

BOOK_EXTENSIONS = (".pdf", ".epub", ".txt", ".md")
FOLDER_NOTE = "README.txt"  # the note that explains the manuals folder is not a book


def is_book(path):
    return path.lower().endswith(BOOK_EXTENSIONS) and os.path.basename(path) != FOLDER_NOTE
CHUNK_CHARS = 1200

STOPWORDS = set("""
a about above after again against all am an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers him his how i if
in into is it its itself just me more most my no nor not now of off on once only or other our out over own same she should
so some such than that the their them then there these they this those through to too under until up very was we were what
when where which while who whom why will with would you your yours
""".split())


SPELLING = {"litre": "liter", "litres": "liters", "metre": "meter", "metres": "meters", "colour": "color",
            "haemorrhage": "hemorrhage", "diarrhoea": "diarrhea", "anaesthetic": "anesthetic", "oesophagus": "esophagus"}


def terms(text):
    """Lowercase content words of 3+ letters, stopwords removed, US spelling, order kept, no repeats."""
    seen, out = set(), []
    for w in re.findall(r"[a-z0-9]{3,}", text.lower()):
        w = SPELLING.get(w, w)
        if w not in STOPWORDS and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def clean(text):
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "table", "sup", "figure"}
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "section", "br", "tr", "dd", "dt", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw):
    p = _TextExtractor()
    p.feed(raw)
    return clean("".join(p.parts))


def split_chunks(text, size=CHUNK_CHARS):
    """Split text into chunks of about `size` characters on paragraph or sentence boundaries."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:
            cut = p.rfind(". ", 0, size)
            cut = cut + 1 if cut > size // 2 else size
            pieces = (p[:cut].strip(), p[cut:].strip())
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(pieces[0])
            p = pieces[1]
        if len(cur) + len(p) + 2 > size and cur:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return [c for c in chunks if len(c) > 40]


def overlap_score(text, query_terms):
    """How well a passage covers the query: distinct terms matched, then density."""
    low = text.lower()
    hit = [t for t in query_terms if t in low]
    if not hit:
        return 0.0
    density = sum(low.count(t) for t in hit) / max(1, len(low) / 500)
    return len(hit) / len(query_terms) * 10 + min(density, 5)


def zim_ready(path):
    """Skip ZIM files that are still being downloaded (written to in the last 2 minutes)."""
    return time.time() - os.path.getmtime(path) > 120
