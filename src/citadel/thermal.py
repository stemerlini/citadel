"""The JEDEC thermal-information table of a datasheet, read from the PDF's text layer.

Datasheets list thermal metrics (RθJA, RθJC(top), RθJB, ψJT, ψJB…) in a table with the
value and °C/W on the same line. Each line with exactly one value becomes a parameter,
with its page and the line as the quote. A line with several values is a table with a
column per package: which column belongs to the part is not guessed, it is left to the
agent (the result lists those lines as skipped).

A row with several values and one trailing °C/W is a table with a column per package
(TI: "DBV (SOT-23)  DCK (SC70)"). The column whose package code is in the MPN (or whose
package is the stored one) is taken, and the condition names it; with no such column the
row is skipped, and an N/A cell gives no value.
"""

from __future__ import annotations

import re

SYMBOLS = (
    ("theta_ja", "RTHJA"),
    ("theta_jb", "RTHJB"),
    ("theta_jc_top", "RTHJCTOP"),
    ("theta_jc_bot", "RTHJCBOT"),
    ("theta_jc", "RTHJC"),
    ("psi_jt", "PSIJT"),
    ("psi_jb", "PSIJB"),
)
VALUE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*(?:°\s*C|º\s*C|K|C)\s*/\s*W", re.IGNORECASE)
JEDEC = re.compile(r"JESD\s?51(?:-\d+[A-Z]?)?", re.IGNORECASE)
# The Symbol font often prints θ as a plain "q" (RqJA); a line may also start with its description.
THETA = re.compile(r"\bR[qθΘ](?=\s?J)")
RANGE = re.compile(
    r"((?:(?<!\d)(?<!\d\s)-\s*)?\d+(?:\.\d+)?)\s*(?:°\s*C)?\s*(?:to|\.\.\.|…)\s*\+?(-?\d+(?:\.\d+)?)\s*°\s*C",
    re.IGNORECASE,
)
# Hyphen, figure dash, en dash and minus all print a negative sign in a datasheet.
DASHES = re.compile("[\u2010\u2011\u2012\u2013\u2212]")
# A heading of a revision history, and the words a changelog entry uses.
HISTORY = re.compile(r"^\W*(?:revision|document|change|version)\s+(?:history|log)\b", re.IGNORECASE)
CHANGE = re.compile(
    r"\b(?:typo|added|changed|corrected?|corrections?|updated|removed|revised|replaced|modified)\b",
    re.IGNORECASE,
)
# A line that names a package: "Case 318H (SOT-223)", "DPAK Package".
SECTION = re.compile(r"\bcase\s+\w+|\bpackage\b|\([A-Z][A-Z0-9-]*\d[A-Z0-9-]*\)", re.IGNORECASE)


def _compact(line: str) -> str:
    """The line in a form that survives font and spacing differences: RθJC(top) → RTHJCTOP."""
    text = THETA.sub("RTH", line).upper().replace("Θ", "TH").replace("Ψ", "PSI")
    text = text.replace("BOTTOM", "BOT")
    return re.sub(r"[\s_()\[\],.:;|-]+", "", text)


def _symbol(line: str) -> str:
    """The thermal parameter whose symbol is in the line, wherever in the line it is."""
    compact = _compact(line.replace("\u2212", "-"))
    hits = [(compact.find(sym), -len(sym), name) for name, sym in SYMBOLS if sym in compact]
    return min(hits)[2] if hits else ""


CELL = re.compile(r"-?\d+(?:[.,]\d+)?|N/?A|[—–]", re.IGNORECASE)
HEADER_PAIR = re.compile(r"(?<![\w])([A-Z][A-Z0-9]{0,3})\s*\(([A-Z0-9\u2212-]{2,})\)")
HEADER_NAME = re.compile(r"\(([A-Z0-9\u2212-]{2,})\)")
NOT_CODES = {"UNIT", "UNITS", "PIN", "PINS", "BALL", "BALLS", "LEAD", "LEADS"}


def _header(line: str) -> list[tuple[str, str]]:
    """Package columns named on a header line: [("DBV", "SOT-23"), ...]; codes alone give
    names ''. Fewer than two columns is not a header."""
    pairs = [(c, n.replace("\u2212", "-")) for c, n in HEADER_PAIR.findall(line)]
    if len(pairs) >= 2:
        return pairs
    tokens = line.split()
    codes = [t for t in tokens if re.fullmatch(r"[A-Z][A-Z0-9]{0,3}", t) and t not in NOT_CODES]
    return [(c, "") for c in codes] if len(codes) >= 2 else []


def _cells(line: str) -> tuple[str, list[str]]:
    """(text before the cells, the run of cells before the trailing °C/W)."""
    match = re.search(r"\s*(?:°\s*C|º\s*C|K|C)\s*/\s*W\s*$", line, re.IGNORECASE)
    if not match:
        return line, []
    tokens = line[: match.start()].split()
    cells: list[str] = []
    while tokens and CELL.fullmatch(tokens[-1]):
        cells.insert(0, tokens.pop())
    return " ".join(tokens), cells


def _column(columns: list[tuple[str, str]], package: str, mpn: str) -> int:
    """Index of the column that is the part's package, -1 if none or not unique."""
    scores = []
    for code, name in columns:
        if package and name and _alnum(name) == package:
            scores.append(1000)
        elif len(code) >= 2 and code in mpn:
            scores.append(len(code))
        else:
            scores.append(0)
    best = max(scores)
    return scores.index(best) if best and scores.count(best) == 1 else -1


def _alnum(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper().replace("\u2212", "-"))


def _package_label(section: str) -> str:
    inner = re.search(r"\(([A-Z][A-Z0-9\u2212-]{2,})\)", section)
    return (inner.group(1) if inner else section).replace("\u2212", "-").strip()


def _ranges(line: str, page: int, quote: str) -> list[dict]:
    """Temperature limits printed as 'a to b °C' on one line (maximum junction, storage,
    operating); each becomes its minimum and maximum, or tj_max."""
    lowered = line.lower()
    found = RANGE.findall(DASHES.sub("-", line))
    if len(found) != 1:
        return []
    low, high = (float(re.sub(r"\s+", "", x)) for x in found[0])
    if low > high:  # a sign lost or misread: better no value than a wrong one
        return [{"name": "temperature range", "page": page, "quote": quote, "skipped": True}]
    if "storage" in lowered:
        if "packaging" in lowered or "storage conditions" in lowered:
            return []  # advice on keeping the parts, not a device limit
        names = (("t_stg_min", low), ("t_stg_max", high))
    elif "junction" in lowered and ("maximum" in lowered or "absolute" in lowered):
        names = (("tj_max", high),)
    elif "operating" in lowered and "junction" not in lowered:
        names = (("t_op_min", low), ("t_op_max", high))
    else:
        return []
    return [
        {"name": n, "value": v, "unit": "°C", "condition": "", "page": page, "quote": quote}
        for n, v in names
    ]


def parse(pages: list[str], package: str = "", mpn: str = "") -> tuple[list[dict], list[dict]]:
    """(parameters, skipped) from the text of each page (page 1 first). A table with one
    section per package (SOT-223, DPAK) gives the section of `package`; without a match
    its rows are skipped, left to the agent."""
    wanted = _alnum(package)
    mpn = _alnum(mpn)
    by_column: dict[str, list[dict]] = {}
    unmatched: list[dict] = []
    candidates: dict[str, dict[str, dict]] = {}  # name → section → parameter
    found: dict[str, dict] = {}
    skipped: list[dict] = []
    for number, text in enumerate(pages, start=1):
        jedec = JEDEC.search(text)
        section = ""
        columns: list[tuple[str, str]] = []
        history = False
        for line in text.splitlines():
            quote = re.sub(r"\s+", " ", line).strip()
            history = history or bool(HISTORY.match(line))
            for item in [] if history or CHANGE.search(line) else _ranges(line, number, quote):
                if item.pop("skipped", False):
                    skipped.append(item)
                else:
                    found.setdefault(item["name"], item)
            if "thermal" not in text.lower():
                continue
            name = _symbol(line)
            if not name:
                header = _header(line)
                if header:
                    columns = header
                elif columns and not columns[0][1]:
                    names = HEADER_NAME.findall(line)
                    if len(names) == len(columns):
                        columns = [
                            (c, n.replace("\u2212", "-"))
                            for (c, _), n in zip(columns, names, strict=True)
                        ]
                if SECTION.search(line) and not VALUE.search(line) and len(quote) < 60:
                    section = quote
                continue
            values = VALUE.findall(line)
            _, cells = _cells(line)
            if len(cells) > 1 and len(values) <= 1:
                index = _column(columns, wanted, mpn) if len(columns) == len(cells) else -1
                if index < 0:
                    unmatched.append({"name": name, "page": number, "quote": quote})
                elif CELL.fullmatch(cells[index]) and cells[index][0] not in "Nn—–":
                    code, label = columns[index]
                    condition = [f"{code} ({label})" if label else code, "matched to the MPN"]
                    if jedec:
                        condition.append(re.sub(r"\s+", "", jedec.group(0)).upper())
                    by_column.setdefault(name, []).append(
                        {
                            "name": name,
                            "value": float(cells[index].replace(",", ".")),
                            "unit": "K/W",
                            "condition": ", ".join(condition),
                            "page": number,
                            "quote": quote,
                        }
                    )
            elif len(values) > 1:
                skipped.append({"name": name, "page": number, "quote": quote})
            elif len(values) == 1:
                condition = [_package_label(section)] if section else []
                if jedec:
                    condition.append(re.sub(r"\s+", "", jedec.group(0)).upper())
                candidates.setdefault(name, {}).setdefault(
                    section,
                    {
                        "name": name,
                        "value": float(values[0].replace(",", ".")),
                        "unit": "K/W",
                        "condition": ", ".join(condition),
                        "page": number,
                        "quote": quote,
                    },
                )
    for name, items in by_column.items():
        if len(items) == 1:
            found.setdefault(name, items[0])
        else:
            skipped.extend({"name": name, "page": i["page"], "quote": i["quote"]} for i in items)
    skipped.extend(unmatched)
    for name, sections in candidates.items():
        if name in by_column:
            continue
        chosen = [
            item
            for section, item in sections.items()
            if not section or not wanted or wanted in _alnum(section)
        ]
        if wanted and not chosen:
            continue
        if len(chosen) == 1 and (wanted or len(sections) == 1):
            found.setdefault(name, chosen[0])
        else:
            skipped.extend(
                {"name": name, "page": i["page"], "quote": i["quote"]} for i in sections.values()
            )
    return list(found.values()), [s for s in skipped if s["name"] not in found]
