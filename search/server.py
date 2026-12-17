"""The Offline Ark web page at http://127.0.0.1:8787 (this computer only).

Run:  python server.py --open    starts the server (or reuses a running one) and opens the browser.
"""
import json
import mimetypes
import os
import socket
import sqlite3
import sys
import threading
import urllib.request
import uuid
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import conversations
import library
from answer import chat_stream, compact, ensure_ollama, fit_history, history_budget
from common import DB_PATH, HOST, LIBRARY_DIR, MANUALS_DIR, PORT, ROOT, SEARCH_DIR, context_size
from search import Library

STATIC = os.path.join(SEARCH_DIR, "static")
LIBRARY = Library()
# One answer at a time: the model and the graphics card cannot usefully run two.
ASK_LOCK = threading.Lock()
# Sources of each conversation's last answer, so "make that a checklist" can reuse them.
STATES = OrderedDict()
MAX_STATES = 50
MAX_BODY = 200_000
MAX_SAVE_BODY = 5_000_000  # a saved conversation includes every answer and its sources
INDEXER = None  # started in main(): watches the manuals folder and indexes new books


class Handler(BaseHTTPRequestHandler):
    server_version = "OfflineArk/2.0"

    def log_message(self, fmt, *args):
        pass

    def trusted(self, changes_data=False):
        """Only this computer's own page may use the app. Checking the Host header stops a web page that
        points its own domain name at 127.0.0.1 (DNS rebinding); checking Origin stops other sites from
        sending uploads or chats here from the browser."""
        port = self.server.server_address[1]
        local = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in local:
            return False
        origin = self.headers.get("Origin")
        return not (changes_data and origin is not None and origin.replace("http://", "", 1) not in local)

    def refuse(self):
        self.send_bytes(b"Forbidden", "text/plain; charset=utf-8", 403)

    def send_bytes(self, data, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def not_found(self):
        self.send_bytes(b"Not found", "text/plain; charset=utf-8", 404)

    def do_GET(self):
        if not self.trusted():
            return self.refuse()
        path = unquote(urlparse(self.path).path)
        if path == "/":
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send_bytes(f.read(), "text/html; charset=utf-8")
        if path == "/api/health":
            ctx = context_size()
            return self.send_bytes(json.dumps({"ok": True, "root": ROOT, "context": ctx, "budget": history_budget(ctx),
                                               "libraries": [t for _, t in LIBRARY.zims.values()]}).encode(),
                                   "application/json")
        if path == "/api/library":
            with LIBRARY.lock:
                LIBRARY.refresh()
                data = library.listing(LIBRARY.zims)
            data["indexing"] = INDEXER.status if INDEXER else "off"
            data["last"] = INDEXER.last if INDEXER else ""
            return self.send_json(data)
        if path.startswith("/static/"):
            full = os.path.realpath(os.path.join(STATIC, path[len("/static/"):]))
            if not full.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(full):
                return self.not_found()
            with open(full, "rb") as f:
                return self.send_bytes(f.read(), mimetypes.guess_type(full)[0] or "application/octet-stream")
        if path.startswith("/pageimg/"):
            parts = path[len("/pageimg/"):].split("/")
            if len(parts) != 2 or not all(x.isdigit() for x in parts):
                return self.not_found()
            from figures import render_page
            try:
                png = render_page(int(parts[0]), int(parts[1]))
            except Exception:
                png = None
            return self.send_bytes(png, "image/png") if png else self.not_found()
        if path.startswith("/manual/"):
            full = library.manual_path(path[len("/manual/"):])
            if not full:
                return self.not_found()
            try:
                data, ctype = library.readable_pdf(full)
            except Exception:
                return self.send_bytes(b"This book could not be opened.", "text/plain", 500)
            return self.send_bytes(data, ctype)
        if path == "/api/route":
            return self.route(urlparse(self.path).query)
        if path == "/api/conversations":
            return self.send_json(conversations.list_all())
        if path.startswith("/api/conversations/"):
            try:
                return self.send_json(conversations.load(path.rsplit("/", 1)[1]))
            except (ValueError, OSError):
                return self.not_found()
        if path.startswith("/zim/"):
            name, _, entry = path[len("/zim/"):].partition("/")
            return self.serve_zim(name, entry)
        if path.startswith("/book/"):
            return self.serve_book(path[len("/book/"):])
        self.not_found()

    def route(self, query):
        """Directions: /api/route?from=lat,lon&to=lat,lon[&to=...]&mode=drive|walk. With several destinations
        (for example the nearest few hospitals) the quickest one is returned, with its index as "chosen"."""
        from urllib.parse import parse_qs
        from router import get_router
        q = parse_qs(query)

        def point(s):
            lat, lon = (float(x) for x in s.split(","))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            return lat, lon
        try:
            start = point(q["from"][0])
            targets = [point(t) for t in q.get("to", [])][:6]
            mode = q.get("mode", ["drive"])[0]
            if not targets or mode not in ("drive", "walk"):
                raise ValueError
        except (KeyError, ValueError):
            return self.send_json({"error": "Give a start and a destination."}, 400)
        router = get_router()
        if router is None:
            return self.send_json({"error": "Directions are not available: the road network file is missing."}, 503)
        best = None
        for i, t in enumerate(targets):
            res = router.route(*start, *t, mode=mode)
            if "error" not in res and (best is None or res["duration_s"] < best["duration_s"]):
                best = dict(res, chosen=i)
        self.send_json(best or router.route(*start, *targets[0], mode=mode))

    def send_json(self, value, status=200):
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def do_DELETE(self):
        if not self.trusted(changes_data=True):
            return self.refuse()
        path = urlparse(self.path).path
        if not path.startswith("/api/conversations/"):
            return self.not_found()
        try:
            conversations.delete(path.rsplit("/", 1)[1])
        except (ValueError, OSError):
            return self.not_found()
        self.send_json({"ok": True})

    def save_conversation(self, conv_id):
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_SAVE_BODY:
            return self.send_bytes(b"Bad request", "text/plain", 400)
        try:
            body = json.loads(self.rfile.read(length))
            return self.send_json(conversations.save(conv_id, body))
        except (ValueError, TypeError, AttributeError):
            return self.send_bytes(b"Bad request", "text/plain", 400)
        except OSError as e:
            return self.send_json({"error": f"Could not save: {e}"}, 500)

    def upload_book(self):
        """Save an uploaded book into the manuals folder; the indexer picks it up straight away."""
        from urllib.parse import parse_qs
        name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= library.MAX_UPLOAD:
            return self.send_json({"error": "The file is empty or larger than 1 GB."}, 400)
        try:
            target = library.safe_name(name)
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        tmp = target + ".part"
        try:
            remaining = length
            with open(tmp, "wb") as f:
                while remaining:
                    chunk = self.rfile.read(min(1 << 20, remaining))
                    if not chunk:
                        raise OSError("upload interrupted")
                    f.write(chunk)
                    remaining -= len(chunk)
            os.replace(tmp, target)
        except OSError as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            return self.send_json({"error": f"Could not save the book: {e}"}, 500)
        if INDEXER:
            threading.Thread(target=INDEXER.run, daemon=True).start()
        self.send_json({"ok": True, "title": os.path.splitext(os.path.basename(target))[0]})

    def do_POST(self):
        if not self.trusted(changes_data=True):
            return self.refuse()
        route = urlparse(self.path).path
        if route == "/api/library/upload":
            return self.upload_book()
        if route.startswith("/api/conversations/"):
            return self.save_conversation(route.rsplit("/", 1)[1])
        if route not in ("/api/chat", "/api/compact", "/api/memory"):
            return self.not_found()
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.send_bytes(b"Bad request", "text/plain", 400)
        try:
            body = json.loads(self.rfile.read(length))
            messages = [{"role": m["role"], "content": str(m["content"])[:8000]} for m in body.get("messages", [])
                        if m.get("role") in ("user", "assistant")]
            summary = str(body.get("summary") or "")[:6000]
            conv = str(body.get("conversation") or uuid.uuid4())[:64]
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.send_bytes(b"Bad request", "text/plain", 400)
        if route == "/api/memory":
            return self.memory(messages, summary)
        if route == "/api/compact":
            return self.compact(messages, summary)
        if not messages or messages[-1]["role"] != "user" or not messages[-1]["content"].strip():
            return self.send_bytes(b"Bad request", "text/plain", 400)
        self.chat(conv, messages, summary)

    def memory(self, messages, summary):
        """How full the conversation memory would be on the next question (for the context bar)."""
        budget = history_budget(context_size())
        _, info = fit_history(messages, budget, summary)
        self.send_bytes(json.dumps(info).encode(), "application/json")

    def compact(self, messages, summary):
        if not messages and not summary:
            return self.send_bytes(b"Nothing to compact", "text/plain", 400)
        if not ASK_LOCK.acquire(timeout=1):
            return self.send_bytes(json.dumps({"error": "An answer is still being written. Try again when it finishes."}).encode(),
                                   "application/json", 409)
        try:
            if not ensure_ollama():
                return self.send_bytes(json.dumps({"error": "The AI could not be started."}).encode(), "application/json", 503)
            new_summary = compact(messages, summary)
        except OSError as e:
            return self.send_bytes(json.dumps({"error": f"Compacting failed: {e}"}).encode(), "application/json", 500)
        finally:
            ASK_LOCK.release()
        _, info = fit_history([], history_budget(context_size()), new_summary)
        self.send_bytes(json.dumps({"summary": new_summary, "memory": info}).encode(), "application/json")

    def chat(self, conv, messages, summary=""):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def emit(kind, value):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(value)}\n\n".encode())
            self.wfile.flush()

        try:
            if not ASK_LOCK.acquire(timeout=1):
                emit("token", "Another question is still being answered. Wait for it to finish, then ask again.")
            else:
                try:
                    LIBRARY.refresh()  # picks up libraries that finished downloading
                    state = STATES.setdefault(conv, {})
                    STATES.move_to_end(conv)
                    while len(STATES) > MAX_STATES:
                        STATES.popitem(last=False)
                    for kind, value in chat_stream(LIBRARY, messages, state, summary):
                        emit(kind, value)
                finally:
                    ASK_LOCK.release()
            emit("end", {})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            try:
                missing_model = getattr(e, "code", None) == 404
                emit("token", "\n\nThe AI model is not set up yet. Run setup.ps1 again, or run: ollama create survival -f "
                              "ollama\\Modelfile" if missing_model else f"\n\nSomething went wrong: {e}")
                emit("end", {})
            except OSError:
                pass

    def serve_zim(self, name, entry_path):
        if os.path.basename(name) != name or not name.endswith(".zim"):
            return self.not_found()
        with LIBRARY.lock:
            pair = LIBRARY.zims.get(name)
            if not pair:
                return self.not_found()
            try:
                entry = pair[0].get_entry_by_path(entry_path)
                if entry.is_redirect:  # e.g. an article reached through an alternative title
                    entry = entry.get_redirect_entry()
                item = entry.get_item()
                data, ctype = bytes(item.content), item.mimetype
            except KeyError:
                return self.not_found()
        self.send_bytes(data, ctype)

    def serve_book(self, doc_id):
        if not doc_id.isdigit():
            return self.not_found()
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        row = con.execute("SELECT kind, container, path FROM docs WHERE id=?", (int(doc_id),)).fetchone()
        con.close()
        if not row:
            return self.not_found()
        kind, container, path = row
        if kind == "file":
            full = os.path.realpath(os.path.join(MANUALS_DIR, path))
            if not full.startswith(os.path.realpath(MANUALS_DIR) + os.sep) or not os.path.isfile(full):
                return self.not_found()
            with open(full, "rb") as f:
                return self.send_bytes(f.read(), mimetypes.guess_type(full)[0] or "application/octet-stream")
        from libzim.reader import Archive
        zim_path = os.path.join(LIBRARY_DIR, os.path.basename(container))
        try:
            with LIBRARY.lock:
                item = Archive(zim_path).get_entry_by_path(path).get_item()
                data, ctype = bytes(item.content), item.mimetype
        except (KeyError, RuntimeError):
            return self.not_found()
        self.send_bytes(data, ctype)


def kit_on_port(port):
    """Which kit folder is serving on this port: its root, None if the port is free, '' if something else."""
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex((HOST, port)) != 0:
            return None
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=2) as r:
            return json.loads(r.read()).get("root", "")
    except Exception:
        return ""


def main():
    open_browser = "--open" in sys.argv
    # Several kits (say one on the laptop and one on a USB stick) can run at once, each on its own port.
    for port in range(PORT, PORT + 10):
        owner = kit_on_port(port)
        url = f"http://{HOST}:{port}/"
        if owner and os.path.normcase(owner) == os.path.normcase(ROOT):
            if open_browser:
                webbrowser.open(url)
            print(f"The Offline Ark is already running at {url}")
            return
        if owner is None:
            break
    else:
        print("No free port between 8787 and 8796.")
        return 1
    threading.Thread(target=ensure_ollama, daemon=True).start()  # warm up the AI while the page loads
    global INDEXER
    INDEXER = library.Indexer()  # indexes books added to the manuals folder, now and while running
    server = ThreadingHTTPServer((HOST, port), Handler)
    print(f"The Offline Ark running at {url} (close this window to stop it)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
