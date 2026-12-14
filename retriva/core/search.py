"""Offline "smart search": understands simple natural-language queries such as
``photos from last summer larger than 2 MB`` or ``deleted pdf invoice 2023``.
Runs entirely locally - no AI service, no network."""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

from .models import EXT_CATEGORY

CAT_WORDS = {
    "Photo": "photo photos picture pictures pic pics image images img jpg jpeg png raw selfie selfies screenshot screenshots",
    "Video": "video videos movie movies film films clip clips recording recordings footage dashcam",
    "Audio": "audio music song songs sound sounds recording voice mp3 podcast",
    "Document": "document documents doc docs pdf word excel spreadsheet spreadsheets presentation slides",
    "Archive": "archive archives zip zipped compressed backup",
    "Email": "email emails mail outlook",
    "Database": "database databases db",
    "Program": "program programs app apps executable installer",
}
WORD_CAT = {w: c for c, ws in CAT_WORDS.items() for w in ws.split()}
UNITS = {"b": 1, "kb": 1 << 10, "k": 1 << 10, "mb": 1 << 20, "m": 1 << 20, "gb": 1 << 30,
         "g": 1 << 30}
MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
SEASONS = {"spring": (3, 5), "summer": (6, 8), "autumn": (9, 11), "fall": (9, 11), "winter": (12, 2)}
STOP = set("a an the of from in on at with than and or my all any that which files file "
           "taken made created modified deleted lost show find me".split())


@dataclass
class Query:
    cats: set = field(default_factory=set)
    exts: set = field(default_factory=set)
    min_size: int | None = None
    max_size: int | None = None
    after: float | None = None
    before: float | None = None
    words: list = field(default_factory=list)
    smart: bool = False

    def describe(self) -> str:
        parts = []
        if self.cats:
            parts.append(", ".join(sorted(self.cats)))
        if self.exts:
            parts.append(", ".join("." + e for e in sorted(self.exts)))
        def hs(n):
            return f"{n / (1 << 20):g} MB" if n >= 1 << 20 else f"{n / 1024:g} KB"
        if self.min_size:
            parts.append(f"> {hs(self.min_size)}")
        if self.max_size:
            parts.append(f"< {hs(self.max_size)}")
        if self.after or self.before:
            a = _dt.date.fromtimestamp(self.after).isoformat() if self.after else "…"
            b = _dt.date.fromtimestamp(self.before).isoformat() if self.before else "…"
            parts.append(f"{a} → {b}")
        if self.words:
            parts.append("“" + " ".join(self.words) + "”")
        return " · ".join(parts)


def _ts(d: _dt.date) -> float:
    return _dt.datetime(d.year, d.month, d.day).timestamp()


def _month_range(y, m):
    a = _dt.date(y, m, 1)
    b = _dt.date(y + (m == 12), m % 12 + 1, 1)
    return _ts(a), _ts(b)


def parse(text: str, today: _dt.date | None = None) -> Query:
    q = Query()
    today = today or _dt.date.today()
    s = " " + text.lower().strip() + " "
    # sizes
    for pat, kind in ((r"(?:larger|bigger|more|over|above|>)\s*(?:than)?\s*(\d+(?:\.\d+)?)\s*(kb|mb|gb|k|m|g|b)\b", "min"),
                      (r"(?:smaller|less|under|below|<)\s*(?:than)?\s*(\d+(?:\.\d+)?)\s*(kb|mb|gb|k|m|g|b)\b", "max")):
        m = re.search(pat, s)
        if m:
            v = int(float(m.group(1)) * UNITS[m.group(2)])
            if kind == "min":
                q.min_size = v
            else:
                q.max_size = v
            s = s.replace(m.group(0), " ")
            q.smart = True
    # relative dates
    rel = {"today": 0, "yesterday": 1}
    for w, d in rel.items():
        if f" {w} " in s:
            day = today - _dt.timedelta(days=d)
            q.after, q.before = _ts(day), _ts(day + _dt.timedelta(days=1))
            s = s.replace(f" {w} ", " ")
            q.smart = True
    m = re.search(r"(?:last|past)\s+(\d+)?\s*(day|days|week|weeks|month|months|year|years)", s)
    if m:
        n = int(m.group(1) or 1)
        unit = m.group(2).rstrip("s")
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * n
        if not m.group(1) and unit == "year":
            q.after, q.before = _ts(_dt.date(today.year - 1, 1, 1)), _ts(_dt.date(today.year, 1, 1))
        else:
            q.after = _ts(today - _dt.timedelta(days=days))
        s = s.replace(m.group(0), " ")
        q.smart = True
    m = re.search(r"this\s+(week|month|year)", s)
    if m:
        u = m.group(1)
        start = {"week": today - _dt.timedelta(days=today.weekday()),
                 "month": today.replace(day=1), "year": today.replace(month=1, day=1)}[u]
        q.after = _ts(start)
        s = s.replace(m.group(0), " ")
        q.smart = True
    # seasons / months / years
    year = None
    m = re.search(r"\b(19[89]\d|20[0-4]\d)\b", s)
    if m:
        year = int(m.group(1))
        s = s.replace(m.group(0), " ")
        q.smart = True
    m = re.search(r"\b(last\s+)?(spring|summer|autumn|fall|winter)\b", s)
    if m:
        a, b = SEASONS[m.group(2)]
        y = year or (today.year - 1 if m.group(1) or (today.month < a) else today.year)
        start = _dt.date(y, a, 1)
        end_y = y + 1 if b < a else y
        q.after = _ts(start)
        q.before = _month_range(end_y, b)[1]
        s = s.replace(m.group(0), " ")
        q.smart = True
        year = None
    for w in re.findall(r"[a-z]+", s):
        if w in MONTHS:
            y = year or (today.year if MONTHS[w] <= today.month else today.year - 1)
            q.after, q.before = _month_range(y, MONTHS[w])
            s = re.sub(rf"\b{w}\b", " ", s)
            year = None
            q.smart = True
            break
    if year:
        q.after, q.before = _ts(_dt.date(year, 1, 1)), _ts(_dt.date(year + 1, 1, 1))
    # categories, extensions and remaining words
    for w in re.findall(r"[\w.\-]+", s):
        lw = w.lstrip(".")
        if w in WORD_CAT:
            q.cats.add(WORD_CAT[w])
            if lw in EXT_CATEGORY and lw not in ("doc", "file", "raw"):
                q.cats.discard(WORD_CAT[w]) if lw in ("pdf", "jpg", "jpeg", "png", "mp3", "zip") else None
                if lw in ("pdf", "jpg", "jpeg", "png", "mp3", "zip"):
                    q.exts.add(lw)
            q.smart = True
        elif w.startswith(".") and lw in EXT_CATEGORY or (lw in EXT_CATEGORY and len(lw) >= 3
                                                          and lw not in STOP):
            q.exts.add(lw)
            q.smart = True
        elif w not in STOP and len(w) > 1:
            q.words.append(w)
    if q.exts and q.cats:
        # "photos jpg": extension wins inside that category
        q.cats = {c for c in q.cats if not any(EXT_CATEGORY.get(e) == c for e in q.exts)}
    return q


def matches(f, q: Query) -> bool:
    if q.cats or q.exts:
        if not (f.category in q.cats or f.ext in q.exts or
                (f.ext in ("jpeg",) and "jpg" in q.exts)):
            return False
    if q.min_size is not None and f.size < q.min_size:
        return False
    if q.max_size is not None and f.size > q.max_size:
        return False
    t = f.captured or f.mtime
    if q.after is not None and (t is None or t < q.after):
        return False
    if q.before is not None and (t is None or t >= q.before):
        return False
    if q.words:
        hay = (f.path + "/" + f.name + " " + f.camera).lower()
        return all(w in hay for w in q.words)
    return True
