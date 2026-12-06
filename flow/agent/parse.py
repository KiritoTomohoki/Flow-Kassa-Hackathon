"""Offline Russian parser. Used as scripted replay when no LLM endpoint is set,
and as the reference for what the LLM output is validated against."""

import re

WORDS = {"один": 1, "одну": 1, "час": 1, "два": 2, "две": 2, "три": 3, "пять": 5,
         "шесть": 6, "семь": 7, "восемь": 8}
NUM = r"(\d{1,2}|один|одну|два|две|три|пять|шесть|семь|восемь)"


def _n(s):
    return int(s) if s.isdigit() else WORDS[s]


def parse(texts):
    """Later messages override earlier ones. Returns a dict of what was said."""
    out = dict(extend=False, start=None, hours=None, budget_rub=None, feature=None, end=None)
    for t in texts:
        t = t.lower().replace("\xa0", " ")
        if re.search(r"продл|после нас|ещё на час|еще на час|ещё час|еще час", t):
            out["extend"] = True
        if "бел" in t and "фон" in t:
            out["feature"] = "white"
        m = re.search(r"(?:с|в|после|к)\s*(\d{1,2})(?::00|\.00)?(?!\d|\s*(?:₽|руб|р\b|час))", t) or re.search(
            r"(?:с|в|после|к)\s*(пяти|шести|семи|восьми|четырёх|четырех)", t)
        if m:
            g = m.group(1)
            out["start"] = int(g) if g.isdigit() else {"пяти": 17, "шести": 18, "семи": 19, "восьми": 20, "четырёх": 16, "четырех": 16}[g]
        m = re.search(rf"(?:на\s+)?{NUM}\s*(?:час|ч\b)", t)
        if m and not re.search(r"\d\s*(?:₽|руб)", m.group(0)):
            out["hours"] = _n(m.group(1))
        elif re.search(r"на час\b|час подряд", t):
            out["hours"] = 1
        m = re.search(r"(?:до|бюджет|не больше|не дороже|максимум)\s*(\d[\d ]*)\s*(?:₽|руб|р\b|тыс)", t)
        if m:
            v = int(m.group(1).replace(" ", ""))
            out["budget_rub"] = v * 1000 if "тыс" in t[m.end() - 4 : m.end() + 1] and v < 100 else v
    return out
