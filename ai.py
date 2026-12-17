"""Difficulty tagging through the basic Gemini API (generateContent, standard library only).

Set GEMINI_API_KEY in the environment to turn this on. GEMINI_MODEL overrides the model
(default: Gemini 3.5 Flash-Lite, the cheap high-throughput model).

Nothing here stores or logs the key: it is read from the environment on every call and sent
only to generativelanguage.googleapis.com.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.request

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
TIMEOUT = 30
EXTRACT_TIMEOUT = 120  # reading pages takes longer than tagging
EXTRACT_MAX_TOKENS = 16384
CHUNK = 16  # questions per API call
LEVELS = {"easy": 1, "medium": 2, "hard": 3}
QTYPE_LABEL = {"mcq_single": "single correct MCQ", "mcq_multi": "multiple correct MCQ",
               "numerical": "numerical answer"}

SYSTEM = """You label the difficulty of Indian JEE coaching questions.
Judge only how hard the question is for a well-prepared JEE aspirant, not how long it looks.

easy   one direct step: recall of a definition, the units, or a single standard formula.
medium two or three steps: a standard formula applied with care, a small rearrangement, an
       interpretation of a graph or a standard numerical.
hard   several concepts combined, a trick or an unfamiliar setup, multi-step algebra or
       calculus, or a question that punishes a careless shortcut.

Answer for every question you are given, in the same order, and reply with JSON only."""

PROMPT_HEAD = """Subject: {subject}
Label each question below as easy, medium or hard.
Reply with JSON only, in this shape:
{{"levels":[{{"n":1,"difficulty":"easy","reason":"short reason"}}]}}

Questions:"""


class AiError(Exception):
    pass


def api_key():
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def model_name():
    return (os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()


def enabled():
    return bool(api_key())


def _prompt(subject, items):
    lines = [PROMPT_HEAD.format(subject=subject or "the subject")]
    for n, item in enumerate(items, start=1):
        meta = " | ".join(x for x in (item.get("topic") or "", QTYPE_LABEL.get(item.get("qtype"), "")) if x)
        block = f"{n}. [{meta}]\n{item.get('text', '').strip()}"
        options = [o for o in (item.get("options") or []) if str(o).strip()]
        if options:
            block += "\nOptions: " + "  ".join(f"({chr(65 + i)}) {o}" for i, o in enumerate(options[:4]))
        lines.append(block)
    return "\n\n".join(lines)


def _json_blob(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    return text


def _call(prompt, system=SYSTEM, inline=None, timeout=TIMEOUT, max_tokens=None):
    """One generateContent call. inline = {"mimeType": ..., "data": <base64>} sends a file with the prompt."""
    key = api_key()
    if not key:
        raise AiError("No Gemini API key is set. Add GEMINI_API_KEY to this deployment.")
    url = f"{API_ROOT}/{model_name()}:generateContent"
    parts = ([{"inlineData": inline}] if inline else []) + [{"text": prompt}]
    config = {"responseMimeType": "application/json"}
    if max_tokens:
        config["maxOutputTokens"] = max_tokens
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": config,
    }
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            pass
        if exc.code in (401, 403):
            raise AiError("Gemini rejected the API key. Check GEMINI_API_KEY.")
        if exc.code == 429:
            raise AiError("Gemini's rate limit was reached. Wait a minute and try again.")
        raise AiError(f"Gemini returned HTTP {exc.code}." + (f" {detail[:180]}" if detail else ""))
    except urllib.error.URLError:
        raise AiError("Could not reach the Gemini API. Check this machine's internet access.")
    except ValueError:
        raise AiError("Gemini sent a reply that could not be read.")
    candidates = data.get("candidates") or []
    if not candidates:
        raise AiError("Gemini returned no answer (the prompt may have been blocked).")
    reason = candidates[0].get("finishReason")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts)
    if not text.strip():
        raise AiError("Gemini returned an empty answer" + (f" ({reason})." if reason else "."))
    return text


def _parse(text, count):
    out = [None] * count
    try:
        data = json.loads(_json_blob(text))
    except ValueError:
        data = {}
    rows = data.get("levels") or data.get("questions") or data.get("results") or []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                index = int(row.get("n", row.get("index", 0))) - 1
            except (TypeError, ValueError):
                continue
            level = LEVELS.get(str(row.get("difficulty", "")).strip().lower())
            if 0 <= index < count and level and out[index] is None:
                out[index] = {"difficulty": level, "reason": str(row.get("reason", ""))[:200]}
    if any(item is None for item in out):
        # Fall back to reading the level words in order when the JSON was malformed.
        words = [w for w in re.findall(r"\b(easy|medium|hard)\b", text.lower())]
        for i, item in enumerate(out):
            if item is None and i < len(words):
                out[i] = {"difficulty": LEVELS[words[i]], "reason": ""}
    return [item or {"difficulty": 2, "reason": ""} for item in out]


def tag_questions(subject, items):
    """Tag a list of questions. Each item: {topic, qtype, text, options}.
    Returns [{difficulty: 1|2|3, reason: str}] aligned with the input order."""
    if not items:
        return []
    if not enabled():
        raise AiError("No Gemini API key is set. Add GEMINI_API_KEY to this deployment.")
    results = []
    for start in range(0, len(items), CHUNK):
        batch = items[start:start + CHUNK]
        results.extend(_parse(_call(_prompt(subject, batch)), len(batch)))
    return results


# ----------------------------------------------------------------------------------------------
# Reading question pages (PDF chunks and photos)
# ----------------------------------------------------------------------------------------------

SYSTEM_EXTRACT = """You read pages from Indian JEE (Main and Advanced) question papers and coaching material and
copy every complete question into structured data for a question bank.

Rules:
- Copy the question text faithfully. Write all mathematics in LaTeX between single dollar signs, for example
  $v = u + at$ or $\\frac{1}{2}mv^2$. Chemistry formulas and units go in LaTeX too when they need sub- or superscripts.
  The same goes for every option, even a short one: write $\\sqrt{2}$, never \\sqrt{2} alone.
- Skip headings, general instructions, page numbers, advertisements, and any question that is cut off at the
  edge of the page. Do not repeat a question.
- type is one of: mcq_single (four options, exactly one correct), mcq_multi (four options, one or more correct),
  numerical (the answer is a number and there are no options), matrix (a "match the following" question).
- matrix: left lists the Column I items in order and right lists the Column II items in order, each as plain text
  without the labels (A, B, C or P, Q, R). options is []. answer gives the matches per row when the page shows
  them, like "A-P,Q;B-R;C-S;D-T".
- paragraph (comprehension) questions: when several questions follow one shared passage, write each question
  separately with the same passage_key (such as "P1") and the complete passage text in passage, repeated on
  each of them. Every such question has its own type (mcq_single, mcq_multi or numerical), options and answer.
  A question without a shared passage has "" for both passage_key and passage.
- options: exactly four strings for A, B, C, D without the letter label. Use [] for numerical questions.
- answer: fill it only when the page itself shows the correct answer (an answer key, a marked option, a printed
  solution). Use letters like "B" or "A,C" for MCQs and a plain number for numerical questions. Otherwise use "".
  Never solve a question yourself to fill the answer in.
- solution: the printed solution if the page has one, copied faithfully, otherwise "". Never write a solution
  yourself.
- number: the question number printed on the page (such as "12"), or "" if none is printed.
- answer_key: when the page shows an answer key or a solutions section (often at the back of a book), list its
  entries by question number, like {"number":"12","answer":"B","solution":""}. Copy what is printed; never
  work an answer out. Use [] when the page has none.
- topic: choose exactly one name from the allowed topics in the prompt and copy it exactly. Use "" if none fits.
- difficulty: easy, medium or hard, judged for a well-prepared JEE aspirant: easy is one direct step, medium is two
  or three steps, hard combines several concepts or has a trap.
- has_figure: true when the question depends on a diagram, graph, circuit or figure that the text cannot carry.
  Describe it in a few words in figure_note.

Reply with JSON only."""

PROMPT_EXTRACT = """Subject: {subject}
Allowed topics:
{topics}

Copy every complete question on the attached pages. Reply with JSON only, in this shape:
{{"questions":[{{"number":"","text":"","type":"mcq_single","options":["","","",""],"answer":"","solution":"","topic":"","difficulty":"medium","has_figure":false,"figure_note":"","left":[],"right":[],"passage_key":"","passage":""}}],"answer_key":[{{"number":"","answer":"","solution":""}}]}}"""


def _salvage_questions(text):
    """Pull every complete question object out of a reply that was cut off or is slightly malformed."""
    start = text.find("[", text.find("questions") if "questions" in text else 0)
    if start < 0:
        return []
    decoder, pos, rows = json.JSONDecoder(), start + 1, []
    while pos < len(text):
        brace = text.find("{", pos)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
        except ValueError:
            break
        if isinstance(obj, dict):
            rows.append(obj)
        pos = end
    return rows


def parse_extracted(text):
    """Turn Gemini's reply into a list of plain question dicts. Never raises on a bad row."""
    try:
        data = json.loads(_json_blob(text))
        rows = data.get("questions") if isinstance(data, dict) else data
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        rows = _salvage_questions(text or "")
    out = []
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("text", "")).strip():
            continue
        options = row.get("options") if isinstance(row.get("options"), list) else []
        options = [re.sub(r"^\(?[A-Da-d][\).:]\s+", "", str(o).strip()) for o in options][:4]
        options += [""] * (4 - len(options))
        out.append({
            "text": str(row["text"]).strip(),
            "qtype": str(row.get("type") or row.get("qtype") or "").strip().lower(),
            "options": options,
            "answer": str(row.get("answer") or "").strip(),
            "solution": str(row.get("solution") or "").strip(),
            "topic": str(row.get("topic") or "").strip(),
            "difficulty": str(row.get("difficulty") or "").strip().lower(),
            "has_figure": bool(row.get("has_figure")),
            "figure_note": str(row.get("figure_note") or "").strip()[:200],
            "left": [str(v).strip() for v in row.get("left") or [] if str(v).strip()][:6] if isinstance(row.get("left"), list) else [],
            "right": [str(v).strip() for v in row.get("right") or [] if str(v).strip()][:6] if isinstance(row.get("right"), list) else [],
            "passage_key": str(row.get("passage_key") or "").strip()[:40],
            "passage": str(row.get("passage") or "").strip(),
            "number": _number(row.get("number")),
        })
    return out


def _number(value):
    m = re.search(r"\d{1,4}", str(value or ""))
    return str(int(m.group(0))) if m else ""


def parse_answer_key(text):
    """The answer_key entries of an extraction reply: [{number, answer, solution}] (only numbered ones)."""
    try:
        data = json.loads(_json_blob(text))
    except ValueError:
        return []
    rows = data.get("answer_key") if isinstance(data, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not _number(row.get("number")):
            continue
        answer, solution = str(row.get("answer") or "").strip()[:60], str(row.get("solution") or "").strip()
        if answer or solution:
            out.append({"number": _number(row.get("number")), "answer": answer, "solution": solution})
    return out


def extract_questions(subject, topics, mime, data):
    """Read one PDF chunk or photo (vision, once): {"questions": [...] (see parse_extracted), "answer_key": [...]}."""
    if not enabled():
        raise AiError("No Gemini API key is set. Add GEMINI_API_KEY to this deployment.")
    prompt = PROMPT_EXTRACT.format(subject=subject or "the subject",
                                   topics="\n".join("- " + t for t in topics) or "- (none)")
    inline = {"mimeType": mime, "data": base64.b64encode(data).decode("ascii")}
    text = _call(prompt, system=SYSTEM_EXTRACT, inline=inline, timeout=EXTRACT_TIMEOUT, max_tokens=EXTRACT_MAX_TOKENS)
    return {"questions": parse_extracted(text), "answer_key": parse_answer_key(text)}


# ----------------------------------------------------------------------------------------------
# Solution drafts: only when a teacher asks, text only, always returned as unverified.
# ----------------------------------------------------------------------------------------------

DRAFT_SYSTEM = """You write a short worked solution for an Indian entrance-exam question (JEE, NEET, MHT CET) as a
draft that a teacher will check. Work step by step, briefly. Write mathematics in LaTeX between single dollar
signs. If the question cannot be solved from the text (a figure is missing, data is missing), say so in one line
instead of guessing. Reply with JSON only: {"solution": "...", "answer": "..."}"""


def draft_solution(subject, question):
    """question: {qtype, text, options, left, right, answer}. Returns {"solution", "answer"}; the caller must label
    it unverified. Text only."""
    if not enabled():
        raise AiError("No Gemini API key is set. Add GEMINI_API_KEY to this deployment.")
    parts = [f"Subject: {subject}", f"Type: {QTYPE_LABEL.get(question.get('qtype'), question.get('qtype'))}",
             "Question: " + str(question.get("text") or "").strip()[:4000]]
    for letter, opt in zip("ABCD", question.get("options") or []):
        if str(opt).strip():
            parts.append(f"({letter}) {str(opt).strip()[:500]}")
    if question.get("left"):
        parts.append("Column I: " + " | ".join(map(str, question["left"]))[:1500])
        parts.append("Column II: " + " | ".join(map(str, question.get("right") or []))[:1500])
    if str(question.get("answer") or "").strip():
        parts.append("The key gives the answer: " + str(question["answer"]).strip()[:60] + ". Explain how to reach it.")
    text = _call("\n".join(parts), system=DRAFT_SYSTEM, max_tokens=2048)
    try:
        data = json.loads(_json_blob(text))
    except ValueError:
        data = {"solution": (text or "").strip()}
    solution = str((data or {}).get("solution") or "").strip() if isinstance(data, dict) else ""
    if not solution:
        raise AiError("Gemini gave no solution. Try again or write it yourself.")
    return {"solution": solution[:6000], "answer": str(data.get("answer") or "").strip()[:60]}


# ----------------------------------------------------------------------------------------------
# Topic tagging: pick one id from a fixed list. Text only, never pictures.
# ----------------------------------------------------------------------------------------------

TOPIC_SYSTEM = """You sort Indian entrance-exam questions (JEE, NEET, MHT CET) into syllabus topics.
You are given a fixed list of topics with ids. For every question pick the one topic it mainly tests, using only
an id from the list, and say how sure you are (a number from 0 to 1). If none fits, answer the id "none".
Never invent a topic. Reply with JSON only."""

TOPIC_PROMPT = """Subject: {subject}
Topics (id: chapter / topic):
{topics}

Reply with JSON only, in this shape:
{{"topics":[{{"n":1,"id":"<topic id>","confidence":0.8}}]}}

Questions:"""
TOPIC_CHUNK = 20


def pick_topics(subject, topics, texts):
    """topics: [{id, chapter, name}]; texts: question texts. Returns [(id or None, confidence)] in order.
    Ids that are not in the list come back as (None, 0)."""
    allowed = {str(t["id"]) for t in topics}
    listing = "\n".join(f"{t['id']}: {t['chapter']} / {t['name']}" for t in topics)
    out = []
    for start in range(0, len(texts), TOPIC_CHUNK):
        part = texts[start:start + TOPIC_CHUNK]
        prompt = TOPIC_PROMPT.format(subject=subject, topics=listing) + "\n\n" + "\n\n".join(
            f"{n}. {str(t).strip()[:1500]}" for n, t in enumerate(part, start=1))
        text = _call(prompt, system=TOPIC_SYSTEM)
        try:
            data = json.loads(_json_blob(text))
        except ValueError:
            data = {}
        got = [(None, 0.0)] * len(part)
        for row in (data.get("topics") or []) if isinstance(data, dict) else []:
            if not isinstance(row, dict):
                continue
            try:
                n, conf = int(row.get("n")), float(row.get("confidence") or 0)
            except (TypeError, ValueError):
                continue
            tid = str(row.get("id") or "")
            if 1 <= n <= len(part) and tid in allowed:
                got[n - 1] = (tid, max(0.0, min(conf, 1.0)))
        out.extend(got)
    return out
