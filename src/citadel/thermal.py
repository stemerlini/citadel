"""The JEDEC thermal-information table of a datasheet, read from the PDF's text layer.

Datasheets list thermal metrics (RθJA, RθJC(top), RθJB, ψJT, ψJB…) in a table with the
value and °C/W on the same line. Each line with exactly one value becomes a parameter,
with its page and the line as the quote. A line with several values is a table with a
column per package: which column belongs to the part is not guessed, it is left to the
agent (the result lists those lines as skipped).
"""

from __future__ import annotations

import re

SYMBOLS = (
    ("theta_ja", "RTHJA"),
    ("theta_jb", "RTHJB"),
    ("theta_jc_top", "RTHJCTOP"),
    ("theta_jc_bot", "RTHJCBOT"),
    ("psi_jt", "PSIJT"),
    ("psi_jb", "PSIJB"),
)
VALUE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*(?:°\s*C|º\s*C|K|C)\s*/\s*W", re.IGNORECASE)
JEDEC = re.compile(r"JESD\s?51(?:-\d+[A-Z]?)?", re.IGNORECASE)


def _compact(line: str) -> str:
    """The line in a form that survives font and spacing differences: RθJC(top) → RTHJCTOP."""
    text = line.upper().replace("Θ", "TH").replace("Ψ", "PSI")
    text = text.replace("BOTTOM", "BOT")
    return re.sub(r"[\s_()\[\],.:;|-]+", "", text)


def parse(pages: list[str]) -> tuple[list[dict], list[dict]]:
    """(parameters, skipped) from the text of each page (page 1 first)."""
    found: dict[str, dict] = {}
    skipped: list[dict] = []
    for number, text in enumerate(pages, start=1):
        if "thermal" not in text.lower():
            continue
        jedec = JEDEC.search(text)
        for line in text.splitlines():
            compact = _compact(line)
            name = next((n for n, sym in SYMBOLS if compact.startswith(sym)), "")
            if not name or name in found:
                continue
            values = VALUE.findall(line)
            quote = re.sub(r"\s+", " ", line).strip()
            if len(values) == 1:
                found[name] = {
                    "name": name,
                    "value": float(values[0].replace(",", ".")),
                    "unit": "K/W",
                    "condition": re.sub(r"\s+", "", jedec.group(0)).upper() if jedec else "",
                    "page": number,
                    "quote": quote,
                }
            elif len(values) > 1:
                skipped.append({"name": name, "page": number, "quote": quote})
    return list(found.values()), [s for s in skipped if s["name"] not in found]
