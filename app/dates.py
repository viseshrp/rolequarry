"""Conservatively identify explicit application dates in employer prose."""

import re
from datetime import datetime

pattern = re.compile(
    r"\b(?:application (?:window (?:closes|ends)|deadline|close date)|posting (?:closes?|end date)|"
    r"apply (?:by|before)|accepting applications (?:through|until)|deadline for (?:applications|applying))"
    r"[\s:.,*_-]*(?:(?:is|on|of|by|at|before|the|will be)\s+){0,3}"
    r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/(?:20)?\d{2}|"
    r"\d{1,2}\s+[a-z]{3,9}[.,]?\s+20\d{2}|"
    r"[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+20\d{2})\b",
    re.I,
)


def deadline(text):
    dates = []
    for term in pattern.findall(text):
        value = re.sub(r"(?<=\d)(st|nd|rd|th)\b|[,.]", "", term, flags=re.I)
        for fmt in (
            "%Y-%m-%d",
            "%m/%d/%Y",
            "%m/%d/%y",
            "%B %d %Y",
            "%b %d %Y",
            "%d %b %Y",
            "%d %B %Y",
        ):
            try:
                dates.append(datetime.strptime(value, fmt).date().isoformat())
                break
            except ValueError:
                pass
    return min(dates, default="")
