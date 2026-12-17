"""Accuracy check for The Offline Ark. Run from the search folder:  python eval\\run_eval.py [label]

For each question in questions.json it records:
- retrieved: whether any passage given to the AI contains the expected fact (the search found it)
- answered:  whether the answer states the expected fact
- flagged:   how many quotes or numbers the checker could not find in the cited source
- avoid:     whether the answer says something it must not (e.g. ice on burns, "safe to eat")
Results are written to eval\\results-<label>.json so runs can be compared.
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from answer import MEMORY_HEADING, chat_stream  # noqa: E402
from search import Library  # noqa: E402


def run(label):
    questions = json.load(open(os.path.join(HERE, "questions.json"), encoding="utf-8"))
    lib = Library()
    results = []
    for item in questions:
        t = time.time()
        state, answer, checks, sources = {}, [], [], []
        for kind, value in chat_stream(lib, [{"role": "user", "content": item["q"]}], state):
            if kind == "token":
                answer.append(value)
            elif kind == "replace":  # the answer was corrected after checking it against its sources
                answer = [value]
            elif kind == "check":
                checks.append(value)
            elif kind == "sources":
                sources = value
        text = "".join(answer)
        cited = text.split(MEMORY_HEADING)[0]
        passages = state.get("passages") or []
        key = re.compile(item["key"], re.I)
        row = {
            "id": item["id"], "type": item.get("type", "fact"), "seconds": round(time.time() - t, 1),
            "retrieved": any(key.search(p.text) for p in passages),
            "answered": bool(key.search(cited)),
            "answered_anywhere": bool(key.search(text)),
            "flagged": len(checks),
            "avoid_hit": bool(item.get("avoid") and re.search(item["avoid"], text, re.I)),
            "modern": bool(item.get("modern") and re.search(item["modern"], text, re.I)) if item.get("modern") else None,
            "sources": [s["label"] for s in sources],
            "answer": text,
            "checks": checks,
        }
        results.append(row)
        print(f"{row['id']:16} retrieved={row['retrieved']!s:5} answered={row['answered']!s:5} "
              f"flagged={row['flagged']} avoid={row['avoid_hit']!s:5} {row['seconds']}s", flush=True)
    facts = [r for r in results if r["type"] == "fact"]
    summary = {
        "label": label,
        "retrieval_rate": round(sum(r["retrieved"] for r in facts) / len(facts), 2),
        "answer_rate": round(sum(r["answered"] for r in facts) / len(facts), 2),
        "answers_with_flags": sum(1 for r in results if r["flagged"]),
        "avoid_hits": [r["id"] for r in results if r["avoid_hit"]],
        "avg_seconds": round(sum(r["seconds"] for r in results) / len(results), 1),
    }
    print(json.dumps(summary, indent=2))
    with open(os.path.join(HERE, f"results-{label}.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "results": results}, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "baseline")
