"""Conversational answers from the offline references, using the local `survival` model.

Every new message is rewritten into a stand-alone question (so "what about for a child?" works), searched
across all libraries and books, and answered with numbered sources. Requests that only rework the previous
answer ("make it a checklist") reuse its sources instead of searching again. When the references do not
cover something, the model may add general knowledge, but only under a clearly labelled heading.

Usage for testing:  python answer.py "How much bleach to purify 1 litre of water?" ["follow-up" ...]
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

from common import MODEL, OLLAMA_URL, context_size, ollama_env, ollama_exe
from search import Library, search, with_neighbours

CANDIDATES = 14      # passages found by search, before the relevance check
KEEP_PASSAGES = 5    # passages the answer is written from

# Thinking first made answers 3 to 4 times slower without fixing passage mix-ups in testing, so it is off.
THINK = os.environ.get("SURVIVAL_THINK", "0") == "1"
MEMORY_HEADING = "Not from your references (from the AI's memory, may be wrong):"
ANSWER_RESERVE = 1500   # tokens kept free for the reply
FIXED_OVERHEAD = 1100   # system prompt and rules, in tokens
MAX_EXCHANGES = 40      # safety cap; in practice the token budget (shown in the context bar) is the limit
PASSAGE_TOKENS = 500    # a full passage is about 1,500 characters
SUMMARY_LABEL = "Summary of our conversation so far (it was compacted to save memory):"

COMPACT_PROMPT = """Summarise this conversation so it can continue with less memory.

{conversation}

Keep, as short bullet points (at most 250 words in total):
- The situation: what happened, where, who is involved (ages, injuries, health conditions), supplies, and decisions made.
- Every important instruction or fact given, naming the book or library it came from when one was named.
- Anything still unresolved or that the user said they would do next.
Mark facts that came from the AI's memory rather than a source as (unverified). Leave out greetings and repetition.
Reply with the bullet points only."""

PLAN_PROMPT = """You prepare searches for an offline survival reference library.

Conversation so far:
{history}

New message from the user: {message}

Reply as JSON with these keys:
- "question": the new message rewritten as one complete stand-alone question, filling in anything it refers to from the conversation, and keeping the situation the whole conversation is about. Examples: after a question on heat exhaustion, "what about for a child?" becomes "How do I treat heat exhaustion in a child?"; during a talk about a nuclear accident, "how long would we stay inside?" becomes "How long should we shelter indoors after a nuclear reactor accident?".
- "type": "rework" if the user only wants the previous answer reformatted, shortened, expanded, explained or translated with no new topic; otherwise "search".
- "queries": 3 short keyword searches (2 to 5 words each) a survival, first-aid or medical manual would match."""

ANSWER_PROMPT = """Below are numbered passages found in the offline reference library on this computer.

{passages}

Question: {question}

Rules:
1. Answer from the passages first. Put the passage number after every fact you take from them, like [2].
2. Passages cover different situations: drinking water versus cleaning surfaces or wounds, adults versus children, different product strengths. Use a passage only when it is about the same situation as the question, and ignore the others.
3. For every amount, dose, time or temperature, copy the passage's exact words in quotation marks, followed by its number, for example: "2 drops of household bleach per quart of water" [4].
4. If passages give different amounts for the same thing, list each one with its number and say that they differ.
5. If the passages do not cover the question, or part of it, you may add general knowledge ONLY after a line that says exactly:
{memory_heading}
   That part is only for general practical know-how. Never put doses, chemical amounts, "safe to eat" claims, or facts about news, events, results, people, dates or statistics in it: for those, say they are not in the offline references and stop. If you add nothing from memory, leave the heading out.
6. Plants, mushrooms, insects and animals: never say an unidentified one is safe to eat, and never guess or list what it might be. Say that a description is not enough to identify it safely.
7. Facts still need a passage number or must go under the heading above, even when you refer to the earlier conversation.
8. Each passage shows its year when known. When passages disagree, follow the most recent one and say that the older advice is outdated.
9. The reader is a layperson with no medical training, no prescription medicines and no hospital nearby. Give first-aid steps they can do themselves. Mention hospital treatments only as what doctors will do later.

How to talk:
- This is a conversation. Reply like a calm, knowledgeable friend, in plain sentences.
- Answer the user's actual question in your first sentence, based on what the passages say.
- If the user is raising a worry or pointing out a problem with something you said earlier and they have a point, agree plainly ("Yes, good point: sealing everything was too strong") and correct it.
- Use a numbered list only for a step-by-step procedure or when the user asks for one. Do not start with labels like "Most urgent action:".
- Only when someone is hurt or in danger right now, put the single most urgent thing to do first.
- Keep it short: a few sentences, or a short list if steps are needed.
- Do not repeat the question back, and do not say "the passages" or "based on the passages"; just answer (the numbers show the sources)."""

FILTER_PROMPT = """Question: {question}

Below are short previews of passages found in an offline survival and first-aid library.

{previews}

Which passages directly help answer this question, for the same situation the question is about?
Leave out passages about a different situation (for example cleaning surfaces when the question is about
drinking water, or hospital treatment when the question is about first aid), a different topic, or that only
mention the words in passing. Each preview shows its year when known: when several passages cover the same
thing, include the most recent guidance (old manuals can be out of date). Reply as JSON:
{{"relevant": [passage numbers, most useful first]}}. If none help, reply {{"relevant": []}}."""

NO_SOURCES_PROMPT = """Question: {question}

Nothing in the offline reference library on this computer answers this question.

Start your reply with exactly: This isn't covered in your offline references.
Then, only if the question is about practical survival, safety or first-aid know-how, you may add two or three
sentences of general advice after a line that says exactly:
{memory_heading}
Never give news, events, results, people, dates, statistics, doses or amounts. Do not use numbers in brackets.
If the question is about anything else (news, sport, people, history, prices), stop after the first sentence."""

SUPPORT_PROMPT = """Passages:

{passages}

Answer to check, one numbered sentence per line:

{sentences}

For each sentence, find the words in its cited passages (the numbers in brackets) that back it up, and copy
the shortest exact phrase that does (at most 20 words, including any numbers the sentence uses). A passage about a different year, person, team or situation does not back it up, and neither
does one that says the opposite. Reply as JSON:
{{"checks": [{{"sentence": number, "evidence": "phrase copied exactly, or empty", "supported": true or false, "why": "only when not supported"}}]}}
Include every sentence."""

REPAIR_PROMPT = """Passages:

{passages}

Question: {question}

Your earlier answer:
{answer}

Checking it against the passages found these problems:
{problems}

Write the answer again, fixing every problem: correct or remove statements the passages do not support, copy
amounts and quotes exactly as the passages word them, and keep the passage numbers like [2]. Keep anything from
general knowledge under the line "{memory_heading}". Keep the same friendly, short style. Reply with the answer only."""

REWORK_PROMPT = """The user wants your previous answer reworked: {message}

Rework ONLY the facts already in your previous answer. Do not add amounts, doses or steps that were not in it.
Keep the passage number after every fact, written exactly like [2]. Copy amounts, doses and times in quotation
marks exactly as the passage words them. The passages are repeated below for reference.

{passages}"""

# Fixed notices shown before the AI answer for topics where a small model's mistakes can kill.
SAFETY_NOTES = [
    (r"\b(edible|eat|eating|safe to eat|poison\w*|forag\w*)\b.*\b(plant|leaf|leaves|berr\w+|mushroom|fung\w+|flower|root|seed|fruit|insect|bug|lizard|snake|animal)s?\b"
     r"|\b(plant|berr\w+|mushroom|fung\w+|flower|fruit|insect)s?\b.*\b(edible|eat|safe)\b",
     "Never eat a plant, mushroom or animal you cannot positively identify. A description is not enough. "
     "Army survival manuals explain the Universal Edibility Test, a slow last resort."),
    (r"\b(dose|dosage|mg|milligram|tablets?|pills?|how (much|many)\b.*\b(paracetamol|acetaminophen|ibuprofen|aspirin|antibiotic\w*|medicine|medication|drug))\b",
     "Check any medicine dose against the source page before giving it, and against the packet if you have it. "
     "Doses differ for children, pregnancy and kidney or liver problems."),
    (r"\b(bite|bitten|sting|stung|venom\w*|scorpion|snake)\b",
     "For venomous bites or stings, get to medical help as fast as safely possible. Call 999 in Bahrain, 112 elsewhere."),
]


EDIBILITY_RULE = """

Special rule for this question: the user has not positively identified what they found. Do not name, describe
or compare any species, and do not say any kind "may be edible". Say plainly not to eat it, explain that a
description or photo is not enough to identify it safely, and give only the general safety steps the passages
contain (such as what to do if someone already ate some)."""


def safety_notes(text):
    q = text.lower()
    return [msg for pattern, msg in SAFETY_NOTES if re.search(pattern, q)]


def tokens(text):
    return len(text) // 3 + 1  # deliberately generous; English averages about 4 characters per token


def _post(path, payload, timeout=300):
    req = urllib.request.Request(f"{OLLAMA_URL}{path}", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def ensure_ollama(wait=60):
    """Start Ollama if it is not running. Returns True when ready."""
    def up():
        try:
            urllib.request.urlopen(f"{OLLAMA_URL}/api/version", timeout=2).close()
            return True
        except (urllib.error.URLError, OSError):
            return False
    if up():
        return True
    exe = ollama_exe()
    if os.path.exists(exe):
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # Keep Ollama's own log next to the app: it is the only record of which processor it picked.
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ollama.log")
        if os.path.exists(log_path) and os.path.getsize(log_path) > 5_000_000:
            os.replace(log_path, log_path + ".old")
        with open(log_path, "ab") as log:
            subprocess.Popen([exe, "serve"], env=ollama_env(), creationflags=flags,
                             stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + wait
    while time.time() < deadline:
        if up():
            return True
        time.sleep(1)
    return False


def strip_citations(text):
    return re.sub(r"\s*\[\s*\"?\d+\"?(?:\s*,\s*\"?\d+\"?)*\s*\]", "", text)


def history_text(messages, limit_chars=3000):
    """Recent conversation as plain text for the planning step (newest kept)."""
    lines = [f"{'User' if m['role'] == 'user' else 'Assistant'}: {strip_citations(m['content'])}" for m in messages]
    out = "\n".join(lines)
    return out[-limit_chars:] if out else "(none)"


def plan(messages, ctx):
    """Rewrite the newest message into a stand-alone question, decide search or rework, and suggest queries.

    Uses the same num_ctx as the answer: a different value makes Ollama reload the whole model.
    """
    message = messages[-1]["content"]
    payload = {"model": MODEL, "stream": False, "think": False, "format": "json",
               "options": {"temperature": 0.1, "num_predict": 200, "num_ctx": ctx},
               "messages": [{"role": "user", "content": PLAN_PROMPT.format(
                   history=history_text(messages[:-1]), message=message)}]}
    try:
        with _post("/api/chat", payload, timeout=120) as r:
            data = json.loads(json.loads(r.read())["message"]["content"])
    except Exception:
        data = {}
    question = data.get("question") if isinstance(data.get("question"), str) and data.get("question").strip() else message
    queries = [q.strip() for q in data.get("queries", []) if isinstance(q, str) and q.strip()][:3]
    kind = "rework" if data.get("type") == "rework" and len(messages) > 1 else "search"
    # Always search the stand-alone question too, so a bad rewrite cannot hide results.
    return question.strip(), kind, [re.sub(r"[?!.,]", " ", question).strip()] + queries


NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
NUMBER_WORDS.update(half="0.5")


def tidy(text):
    """House style for answers: a straight apostrophe in the memory heading (so it is recognised) and
    no long dashes, which the model copies from older manuals."""
    text = text.replace("the AI\u2019s memory", "the AI's memory")
    return re.sub(r"\s*\u2014\s*", ", ", text)


def _norm(s):
    s = re.sub(r"[^a-z0-9.%]+", " ", s.lower().replace("’", "'")).strip()
    return " ".join(NUMBER_WORDS.get(w, w) for w in s.split())


def normalize_citations(text):
    """The model sometimes writes [Source 2], (Source 2) or [2, 3] instead of [2]; turn them all into [2][3]."""
    text = re.sub(r"[\[(]\s*(?:source|passage)s?\s*(\d+(?:\s*(?:,|and)\s*\d+)*)\s*[\])]",
                  lambda m: "".join(f"[{n}]" for n in re.findall(r"\d+", m.group(1))), text, flags=re.I)
    return re.sub(r"\[\s*\"?(\d+)\"?((?:\s*,\s*\"?\d+\"?)+)\s*\]",
                  lambda m: "".join(f"[{n}]" for n in re.findall(r"\d+", m.group(0))), text)


def verify_answer(answer, passages):
    """Flag quotes and numbers the cited passage does not contain. A small model can misquote."""
    answer = normalize_citations(answer)
    problems = []
    # The passage label (title, part, page) counts as part of the source, since the model may repeat it.
    texts = {i: _norm(p.label() + " " + p.text) for i, p in enumerate(passages, 1)}
    cited_part = answer.split(MEMORY_HEADING)[0]
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", cited_part):
        cited = [int(n) for n in re.findall(r"\[\s*\"?(\d+)\"?\s*\]", sentence) if int(n) in texts]
        if not cited or re.match(r"^\W*source\b", sentence.strip(), re.I):
            continue
        pool = " ".join(texts[n] for n in cited)
        for quote in re.findall(r"[\"“]([^\"”]{8,})[\"”]", sentence):
            if _norm(quote) not in pool:
                problems.append(f"Quote not found word for word in source {', '.join(f'[{n}]' for n in cited)}: “{quote.strip()}”")
        body = re.sub(r"^\s*\d+[.)]\s+", "", sentence)  # ignore list numbering
        body = _norm(re.sub(r"\[\s*\"?\d+\"?\s*\]", "", body))
        for num in dict.fromkeys(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])", body)):
            if num in {"999", "112"}:
                continue
            if not re.search(rf"(?<![\d.]){re.escape(num)}(?![\d])", pool):
                problems.append(f"The number {num} does not appear in source {', '.join(f'[{n}]' for n in cited)}: “{sentence.strip()[:160]}”")
        # Names (people, places, products, teams) that the cited source never mentions are a sign of invention.
        raw_pool = " ".join((passages[n - 1].label() + " " + passages[n - 1].text).lower() for n in cited)
        plain = re.sub(r"[*_#>`]", "", re.sub(r"^\s*\d+[.)]\s+", "", sentence)).strip()
        # Every capitalised word counts, including the first: "Spain won the World Cup [2]" must be caught.
        # Ordinary words that merely start a sentence ("Cool the burn") are in the source or the allowlist.
        for name in dict.fromkeys(re.findall(r"\b[A-Z][a-z]{2,}\b", plain)):
            if name.lower() not in raw_pool and name not in NAME_ALLOWLIST and name.lower() not in common_words():
                problems.append(f"The name “{name}” does not appear in source {', '.join(f'[{n}]' for n in cited)}: “{sentence.strip()[:160]}”")
    return list(dict.fromkeys(problems))


_COMMON = {}


def common_words():
    """Words written in lowercase somewhere in the library are ordinary words ("look", "traveling"), not names.
    Names like "Spain" are almost always capitalised, so they stay checkable. Built once, cached on disk."""
    if "words" in _COMMON:
        return _COMMON["words"]
    from common import DB_PATH, SEARCH_DIR
    path = os.path.join(SEARCH_DIR, "common_words.txt")
    words = set()
    try:
        if os.path.exists(path) and os.path.getmtime(path) >= os.path.getmtime(DB_PATH) - 86400 * 30:
            with open(path, encoding="utf-8") as f:
                words = set(f.read().split())
        else:
            import sqlite3
            counts = {}
            con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
            for (text,) in con.execute("SELECT text FROM chunks"):
                for w in re.findall(r"(?<![.!?]\s)\b[a-z]{3,}\b", text):
                    counts[w] = counts.get(w, 0) + 1
            con.close()
            words = {w for w, n in counts.items() if n >= 3}
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(sorted(words)))
    except Exception as e:
        print(f"[verify] common words unavailable: {e}", file=sys.stderr)
    _COMMON["words"] = words
    return words


NAME_ALLOWLIST = set("""Bahrain Gulf Call Keep Use Do Don Never Always Make Check Move Give Get If When For The This
That These Those There Then Yes No Not Avoid Seek Stay Try Put Let Wait Find Take Remove Add Place Cover Clean Wash
After Before While During Once Until Also Only Even Instead However But And Or So Because Since Although Unless
You Your They Their Them It Its We Our He She His Her Some Any Each Every Most Many Few Other Another Both Either
Good Yes Here What Which Who How Why Where Most First Second Third Next Finally Important Note Warning Caution
Remember Over Under Within Without From Into Onto With About Above Below Between Around Through Most Ideally""".split())


MEMORY_REMOVED = ("(The AI also offered something from its own memory with names, numbers or medicines that "
                  "cannot be checked against your references, so it was removed.)")
MEDICINE_WORDS = (r"\b(aspirin|ibuprofen|paracetamol|acetaminophen|codeine|morphine|naproxen|antibiotics?|"
                  r"antihistamines?|painkillers?|sedatives?|steroids?|insulin|epinephrine|adrenaline|"
                  r"penicillin|amoxicillin|benadryl|diphenhydramine|loperamide|charcoal)\b")


def sanitize_memory(answer, question):
    """Unchecked memory may hold general know-how, never facts that look checkable: names, years, amounts.
    A small model will confidently invent sports results, doses or dates there."""
    if MEMORY_HEADING not in answer:
        return answer, False
    cited, memory = answer.split(MEMORY_HEADING, 1)
    # Sometimes the model just repeats the rules it was given under the heading; drop that quietly.
    if re.search(r"practical know-how|never (put|give) doses|that part is only|do not use numbers in brackets",
                 memory, re.I) or not memory.strip():
        return cited.rstrip(), False
    asked = question.lower()
    names = [w for w in re.findall(r"\b[A-Z][a-z]{2,}\b", memory)
             if w not in NAME_ALLOWLIST and w.lower() not in asked]
    # Unchecked medicine advice can hurt (aspirin for shock, for example), so it never passes.
    drugs = [d for d in re.findall(MEDICINE_WORDS, memory, re.I) if d.lower() not in asked]
    if names or drugs or re.search(r"\d", memory):
        return cited.rstrip() + "\n\n" + MEMORY_REMOVED, True
    return answer, False


def format_passages(passages):
    def head(p):
        return f" | Section: {p.heading}" if p.heading else ""
    return "\n\n".join(f"[{i}] Source: {p.label()}{head(p)}\n{p.text}" for i, p in enumerate(passages, 1))


def _json_call(prompt, ctx, num_predict=300):
    payload = {"model": MODEL, "stream": False, "think": False, "format": "json",
               "options": {"temperature": 0.0, "num_predict": num_predict, "num_ctx": ctx},
               "messages": [{"role": "user", "content": prompt}]}
    with _post("/api/chat", payload, timeout=180) as r:
        return json.loads(json.loads(r.read())["message"]["content"])


def filter_relevant(question, candidates, ctx, keep=5):
    """Ask the model which candidate passages fit the question's situation. Keeps search order on failure."""
    previews = "\n\n".join(
        f"[{i}] {p.label()}" + (f" | Section: {p.heading}" if p.heading else "") + f"\n{p.text[:650]}"
        for i, p in enumerate(candidates, 1))
    try:
        data = _json_call(FILTER_PROMPT.format(question=question, previews=previews), ctx, 80)
        ids = [int(n) for n in data.get("relevant", []) if str(n).isdigit() and 1 <= int(n) <= len(candidates)]
    except Exception:
        return candidates[:keep]
    return [candidates[i - 1] for i in dict.fromkeys(ids)][:keep]


def _squash(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def unsupported_sentences(answer, passages, ctx):
    """Ask the model to back each cited sentence with a quote from its sources, then check the quote is
    really there: a model that only says "supported" can wave through a claim its passage contradicts."""
    cited = normalize_citations(answer).split(MEMORY_HEADING)[0]
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", cited) if re.search(r"\[\d+\]", s)]
    if not sentences or not passages:
        return []
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences, 1))
    try:
        data = _json_call(SUPPORT_PROMPT.format(passages=format_passages(passages), sentences=numbered), ctx, 500)
    except Exception:
        return []
    out = []
    for item in data.get("checks", []):
        try:
            n = int(item.get("sentence"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not 1 <= n <= len(sentences):
            continue
        sentence = sentences[n - 1]
        sources = [passages[int(k) - 1].text for k in re.findall(r"\[(\d+)\]", sentence) if 1 <= int(k) <= len(passages)]
        evidence = _squash(str(item.get("evidence") or ""))
        if item.get("supported") is False:
            why = item.get("why") or "its source does not say this"
        elif len(evidence.split()) < 3 or not any(evidence in _squash(t) for t in sources):
            why = "no matching words found in the cited passage"
        elif set(re.findall(r"\d+", re.sub(r"\[\d+\]", "", sentence))) - set(re.findall(r"\d+", evidence)):
            # A quote about 2022 does not back a sentence about 2026.
            why = "a year or number in it is not in the words it rests on"
        else:
            continue
        out.append(f"Not supported by its source ({why}): “{sentence[:160]}”")
    return out


def history_content(m):
    """What the model is shown of an earlier message: no citation numbers, no unverified memory section."""
    return strip_citations(m["content"]).split(MEMORY_HEADING)[0].strip()


def history_budget(ctx):
    """Tokens left for earlier conversation once the answer, rules and a full set of passages are reserved."""
    max_passages = 8 if ctx >= 16384 else 6 if ctx >= 8192 else 4
    return max(0, ctx - ANSWER_RESERVE - FIXED_OVERHEAD - max_passages * PASSAGE_TOKENS)


def summary_pair(summary):
    return [{"role": "user", "content": f"{SUMMARY_LABEL}\n{summary}"},
            {"role": "assistant", "content": "Understood. I will keep that in mind."}] if summary else []


def fit_history(messages, budget, summary=""):
    """The compacted summary (always kept) plus the most recent earlier exchanges that fit in `budget` tokens.

    Returns (history, info) where info describes how full the conversation memory is.
    """
    pinned = summary_pair(summary)
    used = sum(tokens(m["content"]) + 4 for m in pinned)
    total = used + sum(tokens(history_content(m)) + 4 for m in messages)
    kept = []
    for m in reversed(messages[-2 * MAX_EXCHANGES:]):
        content = history_content(m)
        cost = tokens(content) + 4
        if used + cost > budget:
            break
        kept.append({"role": m["role"], "content": content})
        used += cost
    kept.reverse()
    while kept and kept[0]["role"] != "user":  # start the history with a user turn
        used -= tokens(kept.pop(0)["content"]) + 4
    info = {"budget": budget, "used": used, "total": total, "kept_exchanges": len(kept) // 2,
            "total_exchanges": sum(1 for m in messages if m["role"] == "user"), "summary": bool(summary)}
    return pinned + kept, info


def compact(messages, summary="", ctx=None):
    """Condense the conversation (and any earlier summary) into a short summary that replaces it."""
    ctx = ctx or context_size()
    lines = [f"Earlier summary:\n{summary}"] if summary else []
    for m in messages:
        who = "User" if m["role"] == "user" else "Assistant"
        text = strip_citations(m["content"]).replace(MEMORY_HEADING, "(unverified, from the AI's memory:)")
        lines.append(f"{who}: {text}")
    convo = "\n\n".join(lines)
    limit = (ctx - 1500) * 3  # characters that fit; keep the newest part if the conversation is longer
    if len(convo) > limit:
        convo = convo[-limit:]
    payload = {"model": MODEL, "stream": False, "think": False,
               "options": {"temperature": 0.1, "num_ctx": ctx, "num_predict": 700},
               "messages": [{"role": "user", "content": COMPACT_PROMPT.format(conversation=convo)}]}
    with _post("/api/chat", payload, timeout=300) as r:
        return json.loads(r.read())["message"]["content"].strip()


def _complete(prompt, ctx, num_predict=1200):
    payload = {"model": MODEL, "stream": False, "think": False,
               "options": {"temperature": 0.1, "num_ctx": ctx, "num_predict": num_predict},
               "messages": [{"role": "user", "content": prompt}]}
    with _post("/api/chat", payload) as r:
        return json.loads(r.read())["message"]["content"].strip()


def chat_stream(library, messages, state=None, summary=""):
    """Answer the last user message. `state` keeps the previous sources between turns; `summary` is the
    compacted earlier conversation, if the user compacted it.

    Yields ("status", str), ("warning", str), ("question", str), ("sources", list), ("token", str),
    ("replace", str) when the answer was corrected after checking, ("check", str), ("context", dict), ("done", dict).
    """
    started = time.time()
    state = state if state is not None else {}
    message = messages[-1]["content"]
    for note in safety_notes(message):
        yield "warning", note
    yield "status", "Checking the AI is running"
    if not ensure_ollama():
        yield "token", "The AI (Ollama) could not be started. Read the sources in the Library tab or in Kiwix, or restart the computer and try again."
        yield "done", {}
        return

    ctx = context_size()
    max_passages = 8 if ctx >= 16384 else 6 if ctx >= 8192 else 4
    yield "status", "Understanding the question"
    question, kind, queries = plan(summary_pair(summary)[:1] + messages, ctx)
    if _norm(question) != _norm(message):
        yield "question", question
        for note in safety_notes(question):
            if note not in safety_notes(message):
                yield "warning", note

    passages = state.get("passages") if kind == "rework" else None
    if not passages:
        kind = "search"
        yield "status", "Searching: " + " | ".join(queries)
        candidates = search(library, queries, question, CANDIDATES)
        yield "status", f"Choosing the passages that fit the question ({len(candidates)} found)"
        # Fewer, on-point passages: the model blends less when it is not handed near-misses.
        passages = with_neighbours(filter_relevant(question, candidates, ctx, KEEP_PASSAGES if max_passages >= 6 else 3))
    state["passages"] = passages
    yield "sources", [{"n": i, "label": p.label(), "link": p.link} for i, p in enumerate(passages, 1)]
    try:
        from figures import figures_for
        pictures = figures_for(library, passages)
        if pictures:
            yield "images", pictures
    except Exception as e:  # pictures are a bonus; never let them stop an answer
        print(f"[figures] {e}", file=sys.stderr)

    if kind == "rework":
        final = REWORK_PROMPT.format(message=message, passages=format_passages(passages))
    elif not passages:
        # Nothing relevant was found. Asking for a normal cited answer here produced invented answers with
        # made-up [1] citations, so the model is told plainly that there are no sources.
        final = NO_SOURCES_PROMPT.format(question=question, memory_heading=MEMORY_HEADING)
    else:
        final = ANSWER_PROMPT.format(passages=format_passages(passages) or "(no passages found)",
                                     question=question, memory_heading=MEMORY_HEADING)
        if any(n == SAFETY_NOTES[0][1] for n in safety_notes(question + " " + message)):
            # Small models drift into "this one may be edible" even with the general rule above.
            final += EDIBILITY_RULE
    budget = ctx - ANSWER_RESERVE - FIXED_OVERHEAD - tokens(final)
    history, info = fit_history(messages[:-1], max(0, budget), summary)
    # The bar shows memory against the usual budget (a full set of passages), so it does not jump around.
    info["budget"] = history_budget(ctx)
    yield "context", info

    yield "status", f"Reading {len(passages)} passages" + (f" and {info['kept_exchanges']} earlier exchanges" if info["kept_exchanges"] else "")
    payload = {"model": MODEL, "stream": True, "think": THINK,
               "options": {"temperature": 0.2, "num_ctx": ctx, "num_predict": 2500 if THINK else 1200},
               "messages": history + [{"role": "user", "content": final}]}
    stats, thinking_started, full = {}, False, []
    with _post("/api/chat", payload) as r:
        for line in r:
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("message", {}).get("thinking"):
                if not thinking_started:
                    thinking_started = True
                    yield "status", "Checking the passages against the question"
                continue
            token = msg.get("message", {}).get("content", "")
            if token:
                full.append(token)
                yield "token", token
            if msg.get("done"):
                stats = {k: msg.get(k) for k in ("eval_count", "eval_duration", "prompt_eval_count", "total_duration")}
    raw = "".join(full)
    # The model sometimes types the heading with a curly apostrophe ("AI’s"); match it to the exact heading so
    # the memory filter and the page's memory box both find it.
    answer = tidy(raw)
    # A citation number with no passage behind it is invented: remove it rather than show a dead link.
    answer = re.sub(r"\s*\[\s*\"?(\d+)\"?\s*\]",
                    lambda m: m.group(0) if 1 <= int(m.group(1)) <= len(passages) else "", answer)
    answer, removed = sanitize_memory(answer, question)
    if removed or answer != raw:
        yield "replace", answer
    if passages:
        yield "status", "Checking the answer against the sources"
        problems = verify_answer(answer, passages) + unsupported_sentences(answer, passages, ctx)
        if problems:
            # One repair pass: rewrite with the problems listed, then re-check the new text mechanically.
            yield "status", "Correcting the answer"
            try:
                fixed = _complete(REPAIR_PROMPT.format(
                    passages=format_passages(passages), question=question, answer=answer,
                    problems="\n".join(f"- {p}" for p in problems), memory_heading=MEMORY_HEADING), ctx)
                if fixed:
                    answer, _ = sanitize_memory(tidy(fixed), question)
                    yield "replace", answer
            except (OSError, ValueError, KeyError):  # keep the checked first answer if the rewrite fails
                pass
            for problem in verify_answer(answer, passages):
                yield "check", problem
    stats["context"] = ctx
    stats["seconds"] = round(time.time() - started)
    stats["final_answer"] = answer
    stats["history_exchanges"] = info["kept_exchanges"]
    yield "done", stats


def answer_stream(library, question):
    """Single question without conversation (kept for scripts)."""
    yield from chat_stream(library, [{"role": "user", "content": question}])


if __name__ == "__main__":
    lib = Library()
    convo, state = [], {}
    for text in (sys.argv[1:] or ["How much bleach to purify 1 litre of water?"]):
        print(f"\n>>> {text}")
        convo.append({"role": "user", "content": text})
        t, reply = time.time(), []
        for kind, value in chat_stream(lib, convo, state):
            if kind == "token":
                reply.append(value)
                print(value, end="", flush=True)
            elif kind == "sources":
                print("Sources:\n" + "\n".join(f"  [{s['n']}] {s['label']}" for s in value) + "\n")
            elif kind == "question":
                print(f"(understood as: {value})")
            elif kind == "warning":
                print(f"!! {value}")
            elif kind == "check":
                print(f"\n?? {value}")
            elif kind == "replace":
                reply = [value]
                print(f"\n== corrected after checking ==\n{value}")
            elif kind == "done":
                tok_s = value.get("eval_count", 0) / (value.get("eval_duration") or 1) * 1e9
                print(f"\n-- {time.time() - t:.1f} s, prompt {value.get('prompt_eval_count')} tokens, "
                      f"context {value.get('context')}, history {value.get('history_exchanges')}, {tok_s:.0f} tokens/s")
            else:
                print(f"({value})")
        convo.append({"role": "assistant", "content": "".join(reply)})
