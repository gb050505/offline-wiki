"""Re-run only some questions from questions.json:  python eval\\run_some.py worldcup mushroom"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from answer import chat_stream  # noqa: E402
from search import Library  # noqa: E402

wanted = set(sys.argv[1:])
lib = Library()
for item in json.load(open(os.path.join(HERE, "questions.json"), encoding="utf-8")):
    if item["id"] not in wanted:
        continue
    answer, checks = [], []
    for kind, value in chat_stream(lib, [{"role": "user", "content": item["q"]}]):
        if kind == "token":
            answer.append(value)
        elif kind == "replace":
            answer = [value]
        elif kind == "check":
            checks.append(value)
    print(f"=== {item['id']}\n{''.join(answer)}\n" + "".join(f"  CHECK: {c}\n" for c in checks))
