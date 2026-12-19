"""The master syllabus: subject, chapter, topic, the exams that include each topic, and keywords.

The source is the text files in syllabus/ (see syllabus/SOURCES.md for the official documents). At start-up they are
compiled into data/syllabus.db, the master table, which no institute can change. Each institute's file gets a copy of
the topics its exams include (topics.kind = 'master', with the master key), plus its own custom topics, plus one
'Unsorted' topic per subject for questions whose topic could not be decided.

Topic tagging picks a key from the fixed list and returns a confidence: keywords first, Gemini (text only) only when
the keywords are not enough, and the Unsorted topic when neither is sure.
"""
import hashlib
import json
import math
import os
import re
import sqlite3
import time

import db
import tenancy

SOURCE_DIR = os.path.join(db.BASE_DIR, "syllabus")
LETTERS = {"M": "JEE_MAIN", "A": "JEE_ADV", "C": "MHT_CET", "N": "NEET"}
# Board exams are Class XII. A Class XII topic is in the Maharashtra HSC board when MHT CET has it (MHT CET follows the
# state board syllabus), and in CBSE when JEE Main or NEET has it (both follow the NCERT syllabus). Check against the
# boards' current syllabus documents (see syllabus/SOURCES.md).
BOARDS = {"HSC": {"MHT_CET"}, "CBSE": {"JEE_MAIN", "NEET"}}
BOARD_RULE_VERSION = b"boards-1"
# NEET papers and banks treat Biology as two subjects, Botany and Zoology (45 questions each since 2025). The master
# list keeps one biology file; for NEET each of its topics belongs to one of the two, as below (the usual NCERT split).
# A NEET topic keeps its biology key, so PYQ library questions still match it. MHT CET and the boards keep Biology.
NEET_SPLIT = {
    "botany": ["Living world and taxonomy", "Biological classification", "Plant kingdom",
               "Morphology and anatomy of flowering plants", "Cell structure", "Cell cycle and cell division",
               "Photosynthesis", "Respiration in plants", "Plant growth and development",
               "Plant water relations and mineral nutrition", "Sexual reproduction in flowering plants",
               "Principles of inheritance and variation", "Molecular basis of inheritance", "Microbes in human welfare",
               "Enhancement of food production", "Organisms and populations", "Ecosystem", "Biodiversity and conservation"],
    "zoology": ["Animal kingdom", "Structural organisation in animals", "Biomolecules", "Breathing and exchange of gases",
                "Body fluids and circulation", "Excretion and osmoregulation", "Locomotion and movement",
                "Neural control and coordination", "Chemical coordination and regulation", "Human nutrition",
                "Human reproduction", "Reproductive health", "Evolution", "Human health and disease",
                "Biotechnology principles and processes", "Biotechnology applications"],
}
SPLIT_NAMES = {"botany": "Botany", "zoology": "Zoology"}
SPLIT_VERSION = b"neet-split-1"
# Names an institute may have typed for a subject; used to adopt its own subject as a master one, and for the PYQ
# library, whose questions are filed under physics, chemistry, mathematics or biology.
SUBJECT_ALIASES = {"physics": "physics", "chemistry": "chemistry", "mathematics": "mathematics", "maths": "mathematics",
                   "math": "mathematics", "biology": "biology", "botany": "biology", "zoology": "biology"}
UNSORTED = "Unsorted"
AUTO_CONFIDENCE = 0.8  # at or above: the topic is set; below: Gemini is asked, then Unsorted

STOP = set("""a an the of in on at to for from by with and or not as is are be been being its it this that these those
their there into onto than then which what when where who whom how why also only both each any all some such per
upto up its use uses used using given find calculate determine value values following correct statement statements
two three one first second simple general basic important elementary idea ideas concept concepts its type types
various different between among about under over through including include includes e.g. etc""".split())

_cache = {}


class SyllabusError(Exception):
    pass


# ----------------------------------------------------------------------------------------------
# Reading the source files
# ----------------------------------------------------------------------------------------------

def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64]


def _parse_file(path):
    subject, chapters, chapter = None, [], None
    with open(path, encoding="utf-8") as fh:
        for number, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            if line.startswith("# subject:"):
                key, _, name = line[len("# subject:"):].partition("|")
                subject = {"key": key.strip(), "name": name.strip()}
                continue
            if line.startswith("#"):
                continue
            if line.startswith("=="):
                name, _, cls = line[2:].partition("|")
                chapter = {"name": name.strip(), "class": int(cls.strip() or 0), "topics": []}
                chapters.append(chapter)
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) != 3 or chapter is None or subject is None:
                raise SyllabusError(f"{os.path.basename(path)} line {number}: expected 'Topic | exams | keywords'.")
            name, letters, words = parts
            fixed = re.search(r"\{([a-z0-9.-]+)\}", name)
            name = re.sub(r"\s*\{[^}]*\}", "", name).strip()
            exams = sorted({LETTERS[c] for c in letters if c in LETTERS})
            if not exams or any(c not in LETTERS for c in letters):
                raise SyllabusError(f"{os.path.basename(path)} line {number}: exams are letters from MACN.")
            if chapter["class"] == 12:
                exams = sorted(set(exams) | {b for b, src in BOARDS.items() if src & set(exams)})
            official, _, extra = words.partition("+")
            split = lambda s: [w.strip() for w in s.split(";") if w.strip()]  # noqa: E731
            chapter["topics"].append({
                "key": fixed.group(1) if fixed else f"{subject['key']}.{slug(chapter['name'])}.{slug(name)}",
                "name": name, "exams": exams, "keywords": split(official), "extra": split(extra)})
    if subject is None:
        raise SyllabusError(f"{os.path.basename(path)} has no '# subject:' line.")
    return subject, chapters


def load(source_dir=None):
    """The master list: {"hash", "subjects": {key: {key, name, chapters}}, "topics": {key: topic}}. Cached."""
    source_dir = source_dir or SOURCE_DIR
    files = sorted(f for f in os.listdir(source_dir) if f.endswith(".txt"))
    digest = hashlib.sha256(BOARD_RULE_VERSION + SPLIT_VERSION + json.dumps(NEET_SPLIT, sort_keys=True).encode())
    for f in files:
        with open(os.path.join(source_dir, f), "rb") as fh:
            digest.update(f.encode() + b"\0" + fh.read())
    key = (source_dir, digest.hexdigest())
    if key in _cache:
        return _cache[key]
    subjects, topics, pos = {}, {}, 0
    for f in files:
        subject, chapters = _parse_file(os.path.join(source_dir, f))
        names = set()
        for ch in chapters:
            for t in ch["topics"]:
                if t["key"] in topics:
                    raise SyllabusError(f"Topic id {t['key']} appears twice.")
                if t["name"].lower() in names:
                    raise SyllabusError(f"{subject['name']} has two topics called {t['name']}.")
                names.add(t["name"].lower())
                pos += 1
                topics[t["key"]] = dict(t, subject=subject["key"], chapter=ch["name"], cls=ch["class"], pos=pos)
        subjects[subject["key"]] = dict(subject, chapters=chapters)
    master = {"hash": digest.hexdigest()[:16], "subjects": subjects, "topics": topics}
    master["views"] = _views(subjects, topics)
    for key, name in SPLIT_NAMES.items():
        if master["views"].get(key):
            subjects[key] = {"key": key, "name": name, "chapters": _chapters(master["views"][key])}
    master["index"] = {s: _Index(v) for s, v in master["views"].items()}
    _cache.clear()
    _cache[key] = master
    return master


def _views(subjects, topics):
    """Each subject's topics as institutes get them: {subject key: [topic]}. Biology topics in NEET are copied into
    Botany and Zoology (same key, exams ["NEET"]); the biology topic keeps its other exams and goes when none is left."""
    branch = {name.lower(): key for key, names in NEET_SPLIT.items() for name in names}
    views = {s: [] for s in subjects}
    views.update({k: [] for k in NEET_SPLIT})
    for t in sorted(topics.values(), key=lambda x: x["pos"]):
        if t["subject"] != "biology" or "NEET" not in t["exams"]:
            views[t["subject"]].append(t)
            continue
        key = branch.get(t["name"].lower())
        if key is None:
            raise SyllabusError(f"Biology topic {t['name']} is in NEET but not in Botany or Zoology (NEET_SPLIT).")
        views[key].append(dict(t, subject=key, exams=["NEET"]))
        rest = [e for e in t["exams"] if e != "NEET"]
        if rest:
            views["biology"].append(dict(t, exams=rest))
    unknown = {n for names in NEET_SPLIT.values() for n in names} - {t["name"] for t in topics.values() if t["subject"] == "biology"}
    if unknown:
        raise SyllabusError("NEET_SPLIT names topics the biology file does not have: " + ", ".join(sorted(unknown)))
    return views


def _chapters(view):
    chapters = []
    for t in view:
        if not chapters or chapters[-1]["name"] != t["chapter"]:
            chapters.append({"name": t["chapter"], "class": t["cls"], "topics": []})
        chapters[-1]["topics"].append(t)
    return chapters


def topics_of(skey, master=None):
    """The topics an institute's subject (master key) gets, in syllabus order."""
    return (master or load())["views"].get(skey, [])


def topic_in_exam(topic_exams, exam):
    """Whether a topic (its list of exam codes) is part of one exam domain."""
    return exam in (topic_exams.split(",") if isinstance(topic_exams, str) else topic_exams)


def subjects_for(exams, master=None):
    """Master subject keys that have at least one topic in these exams."""
    master = master or load()
    exams = set(exams)
    return sorted(s for s, view in master["views"].items() if any(exams & set(t["exams"]) for t in view))


def master_subject(name):
    """The PYQ library subject of a name (Botany and Zoology are filed under biology there)."""
    return SUBJECT_ALIASES.get(str(name or "").strip().lower())


def institute_subject(name, master=None):
    """The master subject an institute's own subject of this name is (Botany is botany here, not biology)."""
    name = str(name or "").strip().lower()
    master = master or load()
    exact = next((k for k, s in master["subjects"].items() if s["name"].lower() == name), None)
    return exact or master_subject(name)


# ----------------------------------------------------------------------------------------------
# The master table: data/syllabus.db
# ----------------------------------------------------------------------------------------------

def db_path():
    return os.path.join(tenancy.data_dir(), "syllabus.db")


def build(path=None, master=None):
    """Write the master table when the source files changed. Returns True when it was rebuilt."""
    master = master or load()
    path = path or db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS subjects (key TEXT PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS topics (
                key TEXT PRIMARY KEY, subject TEXT NOT NULL REFERENCES subjects(key), chapter TEXT NOT NULL,
                class INTEGER NOT NULL, name TEXT NOT NULL, exams TEXT NOT NULL, keywords TEXT NOT NULL,
                extra_keywords TEXT NOT NULL, pos INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_topics_subject ON topics (subject, pos);""")
        row = conn.execute("SELECT value FROM meta WHERE key = 'hash'").fetchone()
        if row and row[0] == master["hash"]:
            return False
        with conn:
            conn.execute("DELETE FROM topics")
            conn.execute("DELETE FROM subjects")
            conn.executemany("INSERT INTO subjects (key, name) VALUES (?, ?)",
                             [(s["key"], s["name"]) for s in master["subjects"].values()])
            conn.executemany(
                "INSERT INTO topics (key, subject, chapter, class, name, exams, keywords, extra_keywords, pos) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(t["key"], t["subject"], t["chapter"], t["cls"], t["name"], ",".join(t["exams"]),
                  json.dumps(t["keywords"]), json.dumps(t["extra"]), t["pos"]) for t in master["topics"].values()])
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('hash', ?)", (master["hash"],))
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('built_at', ?)", (str(time.time()),))
        return True
    finally:
        conn.close()


# ----------------------------------------------------------------------------------------------
# Bringing an institute's topics in line with its exams
# ----------------------------------------------------------------------------------------------

SYNC_VERSION = "banks2"  # bump to make every institute sync again (banks1: banks per exam and subject; banks2: NEET Botany and Zoology)


def signature(exams, master=None):
    return (master or load())["hash"] + ":" + ",".join(sorted(exams)) + ":" + SYNC_VERSION


def sync_institute(conn, exams, master=None):
    """Give the institute every master topic of its exams (inactive ones are kept for old questions but cannot be
    picked), one Unsorted topic per subject, and adopt a custom topic that has exactly a master topic's name.
    Custom topics are never touched. Returns a summary."""
    master = master or load()
    exams = set(exams)
    added = adopted = changed = 0
    wanted = set(subjects_for(exams, master))
    by_key = {r["master_key"]: r["id"] for r in conn.execute("SELECT id, master_key FROM subjects WHERE master_key IS NOT NULL")}
    for r in conn.execute("SELECT id, name FROM subjects WHERE master_key IS NULL").fetchall():
        key = institute_subject(r["name"], master)
        if key and key in master["subjects"] and key not in by_key:
            conn.execute("UPDATE subjects SET master_key = ? WHERE id = ?", (key, r["id"]))
            by_key[key] = r["id"]
    for key in sorted(wanted):
        if key not in by_key:
            name = master["subjects"][key]["name"]
            row = conn.execute("SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()
            if row:
                conn.execute("UPDATE subjects SET master_key = ? WHERE id = ?", (key, row["id"]))
                by_key[key] = row["id"]
            else:
                by_key[key] = conn.execute("INSERT INTO subjects (name, master_key) VALUES (?, ?)", (name, key)).lastrowid
    for skey, sid in by_key.items():
        existing = {r["master_key"]: r for r in conn.execute(
            "SELECT id, master_key, name, chapter, exams, active, pos FROM topics WHERE subject_id = ? AND kind = 'master'", (sid,))}
        customs = {r["name"].lower(): r["id"] for r in conn.execute(
            "SELECT id, name FROM topics WHERE subject_id = ? AND kind = 'custom'", (sid,))}
        for t in topics_of(skey, master):
            active = 1 if exams & set(t["exams"]) else 0
            fields = (t["name"], t["chapter"], ",".join(t["exams"]), active, t["pos"])
            row = existing.pop(t["key"], None)
            if row:
                if (row["name"], row["chapter"], row["exams"], row["active"], row["pos"]) != fields:
                    conn.execute("UPDATE topics SET name = ?, chapter = ?, exams = ?, active = ?, pos = ? WHERE id = ?",
                                 fields + (row["id"],))
                    changed += 1
            elif t["name"].lower() in customs:
                conn.execute("UPDATE topics SET kind = 'master', master_key = ?, name = ?, chapter = ?, exams = ?, "
                             "active = ?, pos = ? WHERE id = ?", (t["key"],) + fields + (customs[t["name"].lower()],))
                adopted += 1
            elif active:
                conn.execute("INSERT INTO topics (subject_id, name, kind, master_key, chapter, exams, active, pos) "
                             "VALUES (?, ?, 'master', ?, ?, ?, ?, ?)", (sid, t["name"], t["key"], t["chapter"],
                                                                         ",".join(t["exams"]), active, t["pos"]))
                added += 1
        for gone in existing.values():  # no longer in the master list: keep for old questions, never offer it
            if gone["active"]:
                conn.execute("UPDATE topics SET active = 0 WHERE id = ?", (gone["id"],))
                changed += 1
    for r in conn.execute("SELECT id FROM subjects").fetchall():
        unsorted_topic(conn, r["id"])
    import neetsplit  # NEET Biology became NEET Botany and NEET Zoology (Dec 2026); runs once
    neetsplit.run(conn, exams, by_key, master)
    # one question bank per subject of each exam (JEE Main Physics, NEET Biology, ...); existing banks are kept
    banks = 0
    for exam in sorted(exams):
        for skey in subjects_for([exam], master):
            sid = by_key.get(skey)
            if sid and not conn.execute("SELECT 1 FROM workspaces WHERE exam = ? AND subject_id = ?", (exam, sid)).fetchone():
                conn.execute("INSERT INTO workspaces (exam, subject_id) VALUES (?, ?)", (exam, sid))
                banks += 1
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('syllabus', ?)", (signature(exams, master),))
    return {"added": added, "adopted": adopted, "changed": changed, "banks": banks}


def ensure_synced(conn, slug, exams, master=None):
    """Sync when the master list or the institute's exams changed since the last sync (cheap otherwise)."""
    sig = signature(exams, master)
    path = tenancy.db_path(slug)
    try:
        ident = ("synced", path, os.stat(path).st_ino)
    except OSError:
        ident = ("synced", path, None)
    if _cache.get(ident) == sig:
        return False
    row = conn.execute("SELECT value FROM meta WHERE key = 'syllabus'").fetchone()
    if not row or row["value"] != sig:
        sync_institute(conn, exams, master)
        conn.commit()
    _cache[ident] = sig
    return True


def unsorted_topic(conn, subject_id):
    row = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND kind = 'unsorted'", (subject_id,)).fetchone()
    if row:
        return row["id"]
    clash = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND name = ?", (subject_id, UNSORTED)).fetchone()
    if clash:  # a custom topic someone called "Unsorted" becomes the Unsorted topic
        conn.execute("UPDATE topics SET kind = 'unsorted', chapter = '' WHERE id = ?", (clash["id"],))
        return clash["id"]
    return conn.execute("INSERT INTO topics (subject_id, name, kind, chapter, active, pos) VALUES (?, ?, 'unsorted', '', 1, 0)",
                        (subject_id, UNSORTED)).lastrowid


# ----------------------------------------------------------------------------------------------
# Matching a question to a topic
# ----------------------------------------------------------------------------------------------

def tokens(text):
    text = str(text or "").lower()
    text = re.sub(r"\\[a-z]+", " ", text)  # LaTeX commands
    out = []
    for w in re.findall(r"[a-z][a-z0-9]*(?:'[a-z]+)?", text):
        w = re.sub(r"'s$", "", w)
        if len(w) > 6 and w.endswith("ally"):  # isothermally -> isothermal
            w = w[:-2]
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            w = w[:-1]
        if w not in STOP and len(w) > 1:
            out.append(w)
    return out


class _Index:
    """Keyword weights for one subject's topics."""

    def __init__(self, topics):
        self.topics = topics
        self.words, self.phrases = {}, {}
        df = {}
        for t in topics:
            words = set()
            phrases = []
            for kw in t["keywords"] + t["extra"] + [t["name"]]:
                toks = tokens(kw)
                words.update(toks)
                if len(toks) > 1:
                    phrases.append(tuple(toks))
            self.words[t["key"]] = words
            self.phrases[t["key"]] = phrases
            for w in words:
                df[w] = df.get(w, 0) + 1
        n = max(len(topics), 1)
        self.idf = {w: math.log(1 + n / c) for w, c in df.items()}
        sizes = [len(w) for w in self.words.values()] or [1]
        self.avg = sum(sizes) / len(sizes)

    def scores(self, text, allowed=None):
        q = tokens(text)
        qset, qtext = set(q), " " + " ".join(q) + " "
        out = []
        for t in self.topics:
            if allowed is not None and t["key"] not in allowed:
                continue
            words = self.words[t["key"]]
            score = sum(self.idf[w] for w in qset & words)
            for ph in self.phrases[t["key"]]:
                if " " + " ".join(ph) + " " in qtext:
                    score += 0.5 * sum(self.idf[w] for w in ph)
            score /= math.sqrt(0.5 + 0.5 * len(words) / self.avg)
            if score > 0:
                out.append((score, t["key"]))
        out.sort(reverse=True)
        return out


STRONG = 8.0  # a score at which a match is strong enough on its own
ALSO_SHARE = 0.6  # another topic scoring at least this share of the best one is tagged as well
SUGGEST_MIN = 3.0  # weaker keyword hits (one common word) are not offered as suggestions
CLEAR = 0.6  # the winner's lead over the runner-up (as a share of its score) that counts as clear


def match(subject_key, text, allowed=None, master=None):
    """Keyword match. Returns {"key", "confidence", "candidates": [(key, score)...]}; key is None with no match."""
    master = master or load()
    index = master["index"].get(subject_key)
    if not index:
        return {"key": None, "confidence": 0.0, "candidates": []}
    ranked = index.scores(text, allowed)
    if not ranked:
        return {"key": None, "confidence": 0.0, "candidates": []}
    s1 = ranked[0][0]
    s2 = ranked[1][0] if len(ranked) > 1 else 0.0
    confidence = min(1.0, s1 / STRONG) * min(1.0, (s1 - s2) / s1 / CLEAR)
    return {"key": ranked[0][1], "confidence": round(confidence, 3),
            "candidates": [(k, round(s, 2)) for s, k in ranked[:5]]}


def tag_questions(conn, subject_id, texts, use_ai=True):
    """Pick a topic for each text from the institute's active topics of this subject.
    Returns [{"topic_id", "confidence", "how": "keywords" | "ai" | "unsorted", "suggestions": [topic ids],
    "also": [other topics the question clearly covers too, by keywords]}].
    Gemini is called once, text only, for the questions the keywords could not settle."""
    import ai  # noqa: WPS433 (kept local: the matcher works without the AI module's settings)
    master = load()
    subj = conn.execute("SELECT name, master_key FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    rows = conn.execute("SELECT id, master_key, name, chapter FROM topics WHERE subject_id = ? AND kind = 'master' AND active = 1",
                        (subject_id,)).fetchall()
    by_key = {r["master_key"]: r["id"] for r in rows}
    unsorted = unsorted_topic(conn, subject_id)
    results = []
    for text in texts:
        m = match(subj["master_key"], text, set(by_key), master) if subj and subj["master_key"] else {"key": None, "confidence": 0, "candidates": []}
        suggestions = [by_key[k] for k, score in m["candidates"] if k in by_key and score >= SUGGEST_MIN][:3]
        if m["key"] in by_key and m["confidence"] >= AUTO_CONFIDENCE:
            top = m["candidates"][0][1] if m["candidates"] else 0
            # a question that joins topics (say rotation with friction) matches its other topics almost as strongly
            also = [by_key[k] for k, score in m["candidates"][1:]
                    if k in by_key and k != m["key"] and score >= max(SUGGEST_MIN, ALSO_SHARE * top)][:3]
            results.append({"topic_id": by_key[m["key"]], "confidence": m["confidence"], "how": "keywords",
                            "suggestions": suggestions, "also": also})
        else:
            results.append({"topic_id": unsorted, "confidence": m["confidence"], "how": "unsorted", "suggestions": suggestions})
    need = [i for i, r in enumerate(results) if r["how"] == "unsorted"]
    if need and use_ai and ai.enabled() and rows:
        listing = [{"id": r["master_key"], "chapter": r["chapter"], "name": r["name"]} for r in rows]
        try:
            picks = ai.pick_topics(subj["name"], listing, [texts[i] for i in need])
        except ai.AiError:
            picks = []
        for i, (key, conf) in zip(need, picks):
            if key in by_key and conf >= AUTO_CONFIDENCE:
                results[i].update(topic_id=by_key[key], confidence=round(conf, 3), how="ai")
            elif key in by_key:
                results[i]["suggestions"] = [by_key[key]] + [s for s in results[i]["suggestions"] if s != by_key[key]][:2]
    return results


def upload_topics(conn, banks, prompts, use_ai=True):
    """Choose the closest real topic and other plausible topics within that same subject bank.
    A prompt is (question text, printed topic hint). No evidence and no AI match means review, not a random tag.
    """
    import ai

    labels, indexes = {}, []
    master = load()
    for bank in banks:
        rows = list(bank_topics(conn, bank))
        key = conn.execute("SELECT master_key FROM subjects WHERE id = ?", (bank["subject_id"],)).fetchone()[0]
        standard = master["index"].get(key)
        keys = {r["master_key"]: r["id"] for r in rows if r["kind"] == "master"}
        # Add names of institute-authored topics, which are not indexed in the master syllabus.
        local = _Index([{"key": r["id"], "name": r["name"], "keywords": [], "extra": []}
                        for r in rows if r["kind"] != "master"])
        indexes.append((standard, keys, local))
        for r in rows:
            labels[r["id"]] = (bank["id"], r["chapter"], r["name"], bank["subject_name"])

    def match_upload(prompt):
        question, hint = prompt
        ranked = {}
        for standard, keys, local in indexes:
            for value, boost in ((question, 1), (hint, 2)):
                if not value:
                    continue
                scores = local.scores(value)
                if standard and keys:
                    scores += [(score, keys[key]) for score, key in standard.scores(value, set(keys))]
                for score, tid in scores:
                    ranked[tid] = ranked.get(tid, 0) + score * boost
        return sorted(ranked.items(), key=lambda p: (-p[1], p[0]))

    ranked = [match_upload(p) for p in prompts]
    need = [i for i, hits in enumerate(ranked) if not hits or hits[0][1] < STRONG]
    picks = {}
    if need and use_ai and ai.enabled() and labels:
        listing = [{"id": tid, "chapter": f"{subject} / {chapter}", "name": name}
                   for tid, (_, chapter, name, subject) in labels.items()]
        try:
            out = ai.pick_topics(", ".join(dict.fromkeys(b["subject_name"] for b in banks)), listing,
                                 [("Topic in the source: " + prompts[i][1] + "\n" if prompts[i][1] else "")
                                  + prompts[i][0] for i in need], closest=True)
            picks = dict(zip(need, out))
        except ai.AiError:
            pass
    results = []
    for i, hits in enumerate(ranked):
        key, confidence, extra = picks.get(i, (None, 0, []))
        key = int(key) if str(key).isdigit() and int(key) in labels else None
        main = key or (hits[0][0] if hits else None)
        if main is None:
            results.append({"topic_id": None, "ws_id": None, "how": "unsorted", "confidence": 0, "also": []})
            continue
        bank = labels[main][0]
        top = hits[0][1] if hits else 0
        other = [int(t) for t in extra if str(t).isdigit()] + [tid for tid, score in hits
                if score >= max(SUGGEST_MIN, ALSO_SHARE * top)]
        extras = list(dict.fromkeys(t for t in other if t != main and t in labels and labels[t][0] == bank))
        results.append({"topic_id": main, "ws_id": bank, "how": "ai" if key else "keywords",
                        "confidence": confidence if key else min(top / STRONG, 1), "also": extras})
    return results


def bank_topics(conn, bank):
    """Active, selectable topics of this bank (without Unsorted)."""
    for row in conn.execute("SELECT * FROM topics WHERE subject_id = ? AND active = 1 AND kind != 'unsorted' "
                            "ORDER BY pos, name, id", (bank["subject_id"],)):
        if not bank["exam"] or not row["exams"] or topic_in_exam(row["exams"].split(","), bank["exam"]):
            yield row
