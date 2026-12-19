"""Working out a past paper's subject, year, date and shift from its file name, e.g.
"25-06 MORNING CHEMISTRY 2022.pdf", "2402-Physics-Paper-With-Ans-Solution-Evening.pdf" or
"JEE-Main_Evening-Shift-2_05-04-2024.pdf". Morning is shift 1 and evening shift 2. For JEE Main, a name with no year
takes the year of that month's session (Feb/Mar 2021, Jun/Jul 2022, Jan/Apr 2023) and is marked "year guessed".

Used by the bulk past-paper upload (many PDFs or a zip at once) and by tools/library_pdfs.py.
"""
import os
import re

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]
JEE_MAIN_SESSIONS = {2: 2021, 3: 2021, 6: 2022, 7: 2022, 1: 2023, 4: 2023}
EXAM_NAMES = {"JEE_MAIN": "JEE Main", "JEE_ADV": "JEE Advanced", "MHT_CET": "MHT-CET", "NEET": "NEET", "HSC": "HSC Board",
              "CBSE": "CBSE Board"}
SUBJECTS = [("mathematics", r"math"), ("physics", r"phy"), ("chemistry", r"chem"), ("biology", r"bio|botany|zoology")]


def guess(name, exams):
    """{subject, year, date (day, month), shift, check} worked out from a file name."""
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"^\d{4,6}-(?=.*\d)", "", stem)        # the number some downloads put in front
    low = stem.lower().replace("+", " ").replace("_", " ")
    out = {"subject": "", "year": "", "day": 0, "month": 0, "shift": "", "check": []}
    for sub, pat in SUBJECTS:
        if re.search(pat, low):
            out["subject"] = sub
            break
    m = re.search(r"shift\s*-?\s*([12])", low)
    if m:
        out["shift"] = m.group(1)
    elif "morning" in low:
        out["shift"] = "1"
    elif "evening" in low:
        out["shift"] = "2"
    work = re.sub(r"shift\s*-?\s*[12]", " ", low)
    year = re.search(r"(?<!\d)(20[12]\d)(?!\d)", work)
    if year:
        out["year"] = year.group(1)
        work = work[:year.start()] + " " + work[year.end():]
    m = re.search(r"(?<!\d)(\d{1,2})\s*[-./ ]\s*(\d{1,2})(?:\s*[-./]\s*(\d{2}))?(?!\d)", work)
    named = re.search(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s*[-. ]?\s*(" + "|".join(MONTHS) + r")[a-z]*", work)
    four = re.search(r"(?<!\d)(\d{2})(\d{2})(?!\d)", work)
    if named:
        out["day"], out["month"] = int(named.group(1)), MONTHS[named.group(2)]
        yy = re.match(r"[\s-]*(\d{2})(?!\d)", work[named.end():])
        if yy and not out["year"]:
            out["year"] = "20" + yy.group(1)
    elif m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12:
        out["day"], out["month"] = int(m.group(1)), int(m.group(2))
        if m.group(3) and not out["year"]:
            out["year"] = "20" + m.group(3)
    elif four and 1 <= int(four.group(1)) <= 31 and 1 <= int(four.group(2)) <= 12:
        out["day"], out["month"] = int(four.group(1)), int(four.group(2))
    if not named and not out["year"]:
        y2 = re.search(r"(?<!\d)(\d{1,2})\s*[-./ ]\s*(\d{1,2})\s*[-./ ]\s*(\d{2})(?!\d)", low)
        if y2:
            out["year"] = "20" + y2.group(3)
    if not out["year"] and exams == ["JEE_MAIN"] and out["month"] in JEE_MAIN_SESSIONS:
        out["year"] = str(JEE_MAIN_SESSIONS[out["month"]])
        out["check"].append("year guessed")
    if not out["year"]:
        out["check"].append("no year")
    if not out["month"]:
        out["check"].append("no date")
    if not out["shift"]:
        out["check"].append("no shift")
    if not out["subject"]:
        out["check"].append("full paper, split by subject")
    return out


def source_ref(exams, g):
    parts = [" / ".join(EXAM_NAMES.get(e, e) for e in exams) + (f" {g['year']}" if g["year"] else "")]
    if g["month"]:
        parts.append(f"{g['day']} {MONTH_NAMES[g['month'] - 1]}")
    if g["shift"]:
        parts.append(f"Shift {g['shift']}")
    return ", ".join(parts)
