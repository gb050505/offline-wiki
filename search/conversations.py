"""Saved conversations for the history sidebar, one JSON file each in search\\conversations.

They live in the kit folder (not the browser), so history survives browser changes and port changes.
This folder is personal: leave it out when copying the kit to give to someone else.
"""
import json
import os
import re
import time

from common import SEARCH_DIR

CONV_DIR = os.path.join(SEARCH_DIR, "conversations")
VALID_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MAX_TITLE = 80


def _path(conv_id):
    if not VALID_ID.match(conv_id or ""):
        raise ValueError("bad conversation id")
    return os.path.join(CONV_DIR, f"{conv_id}.json")


def list_all():
    if not os.path.isdir(CONV_DIR):
        return []
    out = []
    for name in os.listdir(CONV_DIR):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(CONV_DIR, name), encoding="utf-8") as f:
                c = json.load(f)
            out.append({"id": c["id"], "title": c.get("title") or "Untitled", "updated": c.get("updated", 0),
                        "exchanges": sum(1 for t in c.get("display", []) if t.get("type") == "user")})
        except (OSError, ValueError, KeyError):
            continue  # a damaged file should not hide the rest of the history
    return sorted(out, key=lambda c: c["updated"], reverse=True)


def load(conv_id):
    with open(_path(conv_id), encoding="utf-8") as f:
        return json.load(f)


def save(conv_id, data):
    """Write atomically, so a crash or a pulled USB stick cannot leave half a file."""
    os.makedirs(CONV_DIR, exist_ok=True)
    path = _path(conv_id)
    old = {}
    if os.path.exists(path):
        try:
            old = load(conv_id)
        except (OSError, ValueError):
            old = {}
    title = str(data.get("title") or old.get("title") or "").strip()
    if not title:
        first = next((t.get("text", "") for t in data.get("display", []) if t.get("type") == "user"), "")
        title = first
    record = {
        "id": conv_id,
        "title": re.sub(r"\s+", " ", title)[:MAX_TITLE] or "Untitled",
        "created": old.get("created") or time.time(),
        "updated": time.time(),
        "summary": str(data.get("summary") or ""),
        "messages": data.get("messages") or [],
        "display": data.get("display") or [],
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False)
    os.replace(tmp, path)
    return {"id": conv_id, "title": record["title"], "updated": record["updated"]}


def delete(conv_id):
    path = _path(conv_id)
    if os.path.exists(path):
        os.remove(path)
