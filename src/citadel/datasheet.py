"""Datasheets of parts: a library of records keyed by manufacturer part number (MPN).

The library is a folder called Citadel-datasheets, listed in config.toml beside the
others. Each record is one datasheet revision in the usual Citadel layout:

    Citadel-datasheets/ti-tps7a4501-slvs720f/
        ti-tps7a4501-slvs720f.pdf    the datasheet
        ti-tps7a4501-slvs720f.md     the record: frontmatter, Marker's Markdown, notes
        reliability-report.pdf       other documents of the part, when attached

Beyond the usual frontmatter a record holds `mpn` and `mpns` (every part number the one
datasheet covers), `manufacturer`, `revision`, `date`, `documents`, `distributor` (the
distributor's parametrics) and `parameters`: values from a fixed vocabulary, each with
unit, condition, page, the quote it came from, a state (extracted until the user marks it
reviewed) and who extracted it. `handover()` is what the Reliability project's Endura reads.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import tempfile
from pathlib import Path

from . import edit, paths, record, thermal
from .config import Config
from .index import Index
from .library import Library
from .pdf import pdftotext, sha256
from .record import Reference

# name: (unit, kind). Units are fixed so that Endura never has to guess; "" is no unit.
VOCABULARY: dict[str, tuple[str, type]] = {
    "theta_jb": ("K/W", float),
    "theta_ja": ("K/W", float),
    "theta_jc": ("K/W", float),
    "theta_jc_top": ("K/W", float),
    "theta_jc_bot": ("K/W", float),
    "psi_jb": ("K/W", float),
    "psi_jt": ("K/W", float),
    "tj_max": ("°C", float),
    "t_op_min": ("°C", float),
    "t_op_max": ("°C", float),
    "t_stg_min": ("°C", float),
    "t_stg_max": ("°C", float),
    "package": ("", str),
    "pins": ("", int),
    "pitch_mm": ("mm", float),
    "body_l_mm": ("mm", float),
    "body_w_mm": ("mm", float),
    "body_h_mm": ("mm", float),
    "mass_g": ("g", float),
    "power_max_w": ("W", float),
    "v_max": ("V", float),
    "vcc_max": ("V", float),
    "vcc_rec_max": ("V", float),
    "ecss_group": ("", str),
    "fit": ("FIT", float),
    "fit_t_c": ("°C", float),
    "fit_cl": ("%", float),
    "ea_ev": ("eV", float),
    "htol_device_hours": ("h", float),
    "htol_failures": ("", int),
    "htol_t_c": ("°C", float),
    "msl": ("", str),
    "lead_finish": ("", str),
}
UNIT_ALIASES = {
    "°c/w": "K/W",
    "c/w": "K/W",
    "degc/w": "K/W",
    "°c": "°C",
    "c": "°C",
    "degc": "°C",
    "hours": "h",
    "hrs": "h",
    "percent": "%",
    "volt": "V",
    "volts": "V",
    "v": "V",
}
STATES = ("extracted", "reviewed")
DOCUMENT_TYPES = ("datasheet", "reliability-report")
MANUFACTURERS = {
    "texas instruments": "ti",
    "analog devices": "adi",
    "linear technology": "adi",
    "maxim": "maxim",
    "stmicroelectronics": "st",
    "on semiconductor": "onsemi",
    "onsemi": "onsemi",
    "semiconductor components industries": "onsemi",
    "microchip": "microchip",
    "infineon": "infineon",
    "nxp": "nxp",
}
DISPLAY_NAMES = {
    "ti": "Texas Instruments",
    "adi": "Analog Devices",
    "maxim": "Maxim",
    "st": "STMicroelectronics",
    "onsemi": "onsemi",
    "microchip": "Microchip",
    "infineon": "Infineon",
    "nxp": "NXP",
}
MONTHS = (
    "january february march april may june july august september october november december"
).split()
TI_NUMBER = re.compile(r"\bS[A-Z]{3}\d{3,4}[A-Z]?\b")
REVISION = re.compile(r"\b(?i:rev(?:ision)?|version)\.?\s+([A-Z]|\d+(?:\.\d+)*[A-Za-z]?)\b")
DATE = re.compile(r"\b(" + "|".join(MONTHS) + r"),?\s+(\d{4})\b", re.IGNORECASE)


class DatasheetError(ValueError):
    """A request about a datasheet record that cannot be done; the message says why."""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def norm(mpn: str) -> str:
    return "".join(c for c in mpn.casefold() if c.isalnum())


def manufacturer_key(name: str) -> str:
    lowered = name.casefold().strip()
    for long, short in MANUFACTURERS.items():
        if lowered.startswith(long):
            return short
    return slug(lowered.split()[0]) if lowered else "unknown"


def detect_manufacturer(text: str) -> str:
    """The manufacturer named earliest in the first pages (as a whole word), by its usual
    name, or ''."""
    lowered = text.casefold()
    hits = [
        (m.start(), short)
        for long, short in MANUFACTURERS.items()
        if (m := re.search(rf"\b{re.escape(long)}\b", lowered))
    ]
    return DISPLAY_NAMES[min(hits)[1]] if hits else ""


def family(mpn: str, text: str) -> str:
    """The part's family name as the datasheet prints it (TPS7A4501DCQR → TPS7A4501):
    the longest start of the MPN that is about as common in the first pages as its first
    five characters. The ordering code is mentioned rarely, the family name everywhere."""
    haystack = text.casefold()
    base = haystack.count(mpn[:5].casefold())
    if len(mpn) < 6 or not base:
        return mpn
    for size in range(len(mpn), 4, -1):
        if haystack.count(mpn[:size].casefold()) * 2 >= base:
            return mpn[:size]
    return mpn


def identify(text: str, digest: str) -> tuple[str, str]:
    """(revision, date as YYYY-MM) of a datasheet from its first pages. The revision is the
    manufacturer's literature number (TI: SLVS720F) or "Rev. B"; without either, a short
    fingerprint of the file, so that different files never share a record."""
    revision = ""
    if found := TI_NUMBER.search(text):
        revision = found.group(0)
    elif found := REVISION.search(text):
        revision = found.group(1)
    date = ""
    if found := DATE.search(text):
        date = f"{found.group(2)}-{MONTHS.index(found.group(1).casefold()) + 1:02d}"
    return revision or f"r{digest[:8]}", date


class Datasheets:
    """The datasheet library and what is in it, through one index."""

    def __init__(self, config: Config, index: Index):
        self.config = config
        self.index = index
        self.library: Library = config.datasheet_library()

    # -- finding ----------------------------------------------------------------------

    def rows(self) -> list[dict]:
        keys = [
            r["citekey"]
            for r in self.index.conn.execute(
                "SELECT citekey FROM refs WHERE type = 'datasheet' AND library = ?",
                (self.library.name,),
            )
        ]
        return [row for key in keys if (row := self.index.get(key))]

    def find(self, mpn: str, revision: str = "") -> dict | None:
        """The record covering mpn (the newest revision, or the one asked for)."""
        wanted = norm(mpn)
        hits = [
            row
            for row in self.rows()
            if wanted in {norm(m) for m in _mpns(row["data"])}
            and (
                not revision
                or str(row["data"].get("revision", "")).casefold() == revision.casefold()
            )
        ]
        if not hits:
            return None
        hits.sort(key=lambda r: (str(r["data"].get("date", "")), r["added"]))
        return hits[-1]

    def revisions(self, mpn: str) -> list[str]:
        wanted = norm(mpn)
        return [
            str(row["data"].get("revision", ""))
            for row in self.rows()
            if wanted in {norm(m) for m in _mpns(row["data"])}
        ]

    def folder(self, row: dict) -> Path:
        return self.index.path(row)

    # -- filing -----------------------------------------------------------------------

    def file_pdf(
        self,
        mpn: str,
        pdf: Path,
        manufacturer: str = "",
        url: str = "",
        source: str = "manual",
        distributor: dict | None = None,
    ) -> tuple[str, str]:
        """File a datasheet PDF (copied, the original is left alone) as the record of mpn.
        Returns (status, citekey): "filed", or "linked" when the same file is already
        there and mpn was added to its record."""
        mpn = mpn.strip()
        if not mpn:
            raise DatasheetError("a datasheet needs a part number")
        if pdf.read_bytes()[:5] != b"%PDF-":
            raise DatasheetError(f"{pdf.name} is not a PDF")
        digest = sha256(pdf)
        existing = self.index.find_sha256(digest, self.library.name)
        if existing:
            ref, path = edit.load(self.index, existing)
            mpns = _mpns(ref.extra)
            if norm(mpn) not in {norm(m) for m in mpns}:
                ref.extra["mpns"] = [*mpns, mpn]
                if distributor:
                    ref.extra.setdefault("distributor", distributor)
                self._save(ref, path)
            return "linked", ref.citekey
        text = pdftotext(pdf, ["-l", "2"])
        revision, date = identify(text, digest)
        manufacturer = manufacturer.strip() or detect_manufacturer(text)
        name = family(mpn, text)
        citekey = "-".join(
            p for p in (manufacturer_key(manufacturer), slug(name), slug(revision)) if p
        )
        if self.index.get(citekey):  # same name, different file
            citekey = f"{citekey}-{digest[:6]}"
        ref = Reference(
            citekey=citekey,
            title=f"{manufacturer} {name} datasheet".strip(),
            type="datasheet",
            year=int(date[:4]) if date else None,
            publisher=manufacturer,
            url=url,
            added=dt.date.today().isoformat(),
            source=f"datasheet:{source}",
            pdf_sha256=digest,
            basename=citekey,
            extra={
                "mpn": mpn,
                "mpns": [mpn],
                "manufacturer": manufacturer,
                "revision": revision,
                "date": date,
                "distributor": distributor or {},
                "parameters": [],
            },
        )
        ref.extra = {k: v for k, v in ref.extra.items() if v not in ("", {}) or k == "parameters"}
        folder = self.library.root / citekey
        folder.mkdir(parents=True)
        shutil.copyfile(pdf, folder / f"{citekey}.pdf")
        record.write_new(folder / f"{citekey}.md", ref)
        self.index.add(folder / f"{citekey}.md")
        return "filed", citekey

    def attach(self, mpn: str, pdf: Path, kind: str = "reliability-report", url: str = "") -> str:
        """Add another document (a reliability report) to the record of mpn."""
        if kind not in DOCUMENT_TYPES or kind == "datasheet":
            raise DatasheetError("attach adds a reliability-report; datasheets are filed")
        row = self.find(mpn)
        if row is None:
            raise DatasheetError(f"no datasheet record for {mpn}: file its datasheet first")
        if pdf.read_bytes()[:5] != b"%PDF-":
            raise DatasheetError(f"{pdf.name} is not a PDF")
        ref, path = edit.load(self.index, row["citekey"])
        documents = list(ref.extra.get("documents") or [])
        digest = sha256(pdf)
        if any(d.get("sha256") == digest for d in documents):
            return ref.citekey
        name = (
            f"{kind}.pdf"
            if not any(d.get("type") == kind for d in documents)
            else (f"{kind}-{len(documents) + 1}.pdf")
        )
        shutil.copyfile(pdf, path.parent / name)
        documents.append(
            {
                "type": kind,
                "file": name,
                "sha256": digest,
                "url": url,
                "added": dt.date.today().isoformat(),
            }
        )
        ref.extra["documents"] = [{k: v for k, v in d.items() if v} for d in documents]
        self._save(ref, path)
        return ref.citekey

    # -- parameters -------------------------------------------------------------------

    def set_parameter(
        self,
        mpn: str,
        name: str,
        value,
        unit: str,
        page: int,
        quote: str,
        condition: str = "",
        by: str = "agent",
        revision: str = "",
        state: str = "extracted",
        override_review: bool = False,
    ) -> dict:
        """Record one value with its provenance. A value is identified by name and
        condition: setting it again replaces it, except a reviewed one (the user has
        checked it) unless override_review. Returns the stored parameter and warnings."""
        if name not in VOCABULARY:
            raise DatasheetError(f"unknown parameter {name!r}; use one of: {', '.join(VOCABULARY)}")
        expected, kind = VOCABULARY[name]
        unit = UNIT_ALIASES.get(unit.strip().casefold(), unit.strip())
        if unit != expected:
            raise DatasheetError(f"{name} is in {expected or 'no unit'}, not {unit!r}")
        try:
            number = kind(value) if kind is str else kind(float(value))
            if kind is int and float(value) != number:
                raise ValueError
        except (TypeError, ValueError):
            raise DatasheetError(f"{name} must be a {kind.__name__}, not {value!r}") from None
        if state not in STATES:
            raise DatasheetError(f"state must be one of {', '.join(STATES)}")
        if not isinstance(page, int) or page < 1:
            raise DatasheetError("page must be the datasheet page number (1 or more)")
        quote = " ".join(str(quote).split())
        if not quote:
            raise DatasheetError("a value needs the quote it was read from")
        row = self.find(mpn, revision)
        if row is None:
            raise DatasheetError(f"no datasheet record for {mpn}")
        ref, path = edit.load(self.index, row["citekey"])
        parameters = list(ref.extra.get("parameters") or [])
        condition = condition.strip()
        old = next(
            (p for p in parameters if p["name"] == name and p.get("condition", "") == condition),
            None,
        )
        if old and old.get("state") == "reviewed" and not override_review:
            raise DatasheetError(
                f"{name} ({condition or 'no condition'}) is already reviewed; "
                "the user changes it in the app"
            )
        parameter = {
            "name": name,
            "value": number,
            "unit": expected,
            "condition": condition,
            "page": page,
            "quote": quote,
            "state": state,
            "by": by,
        }
        parameters = [p for p in parameters if p is not old] + [parameter]
        ref.extra["parameters"] = _ordered(parameters)
        self._save(ref, path)
        warnings = []
        if kind is not str and not _quotes_value(quote, number):
            warnings.append(f"the quote does not show the value {number:g}: check the page")
        return {"citekey": ref.citekey, "parameter": parameter, "warnings": warnings}

    def remove_parameter(
        self, mpn: str, name: str, condition: str | None = "", revision: str = ""
    ) -> bool:
        """Drop a value; `condition` None drops every value of that name."""
        row = self.find(mpn, revision)
        if row is None:
            raise DatasheetError(f"no datasheet record for {mpn}")
        ref, path = edit.load(self.index, row["citekey"])
        parameters = list(ref.extra.get("parameters") or [])
        kept = [
            p
            for p in parameters
            if not (p["name"] == name and condition in (None, p.get("condition", "")))
        ]
        if len(kept) == len(parameters):
            return False
        ref.extra["parameters"] = kept
        self._save(ref, path)
        return True

    def review(self, mpn: str, names: list[str] | None = None, revision: str = "") -> int:
        """Mark extracted values reviewed (the named ones, or all). Returns how many."""
        row = self.find(mpn, revision)
        if row is None:
            raise DatasheetError(f"no datasheet record for {mpn}")
        ref, path = edit.load(self.index, row["citekey"])
        changed = 0
        for parameter in ref.extra.get("parameters") or []:
            if parameter.get("state") != "reviewed" and (not names or parameter["name"] in names):
                parameter["state"] = "reviewed"
                changed += 1
        if changed:
            self._save(ref, path)
        return changed

    def extract_tables(self, mpn: str, revision: str = "") -> dict:
        """Read the thermal-information table from the PDF into the record."""
        row = self.find(mpn, revision)
        if row is None:
            raise DatasheetError(f"no datasheet record for {mpn}")
        pdf = self.folder(row) / f"{self.folder(row).name}.pdf"
        pages = pdftotext(pdf, ["-layout"]).split("\f")
        package = next(
            (
                str(p["value"])
                for p in row["data"].get("parameters") or []
                if p.get("name") == "package"
            ),
            "",
        )
        found, skipped = thermal.parse(pages, package, mpn)
        stored, refused = [], []
        for item in found:
            try:
                self.set_parameter(mpn, by="table-parser", revision=revision, **item)
                stored.append(item["name"])
            except DatasheetError as error:  # already reviewed: left as it is
                refused.append(f"{item['name']}: {error}")
        return {"stored": stored, "left": refused, "multi_column": skipped}

    def _save(self, ref: Reference, path: Path) -> None:
        record.update_metadata(path, ref)
        self.index.add(path)

    # -- handover ---------------------------------------------------------------------

    def handover(self, mpn: str, revision: str = "") -> dict | None:
        """The JSON Endura reads (datasheet-1 schema of the Reliability project)."""
        row = self.find(mpn, revision)
        if row is None:
            return None
        data = row["data"]
        folder = self.folder(row)
        documents = []
        if row["has_pdf"]:
            document = {"type": "datasheet", "pdf": str(folder / f"{folder.name}.pdf")}
            if row["has_fulltext"]:
                document["markdown"] = str(folder / f"{folder.name}.md")
            documents.append(document)
        for item in data.get("documents") or []:
            documents.append(
                {"type": item.get("type", ""), "pdf": str(folder / item.get("file", ""))}
            )
        return {
            "mpn": mpn,
            "manufacturer": data.get("manufacturer", ""),
            "citekey": row["citekey"],
            "library": row["library"],
            "revision": data.get("revision", ""),
            "date": data.get("date", ""),
            "revisions": self.revisions(mpn),
            "mpns": _mpns(data),
            "distributor": data.get("distributor") or {},
            "documents": documents,
            "parameters": _ordered(data.get("parameters") or []),
        }


def _mpns(data: dict) -> list[str]:
    values = [data.get("mpn", ""), *(data.get("mpns") or [])]
    seen: list[str] = []
    for value in values:
        if value and str(value) not in seen:
            seen.append(str(value))
    return seen


def _ordered(parameters: list[dict]) -> list[dict]:
    names = list(VOCABULARY)
    return sorted(
        parameters,
        key=lambda p: (
            names.index(p["name"]) if p["name"] in names else len(names),
            p.get("condition", ""),
        ),
    )


def _quotes_value(quote: str, number) -> bool:
    text = quote.replace(",", "")
    shown = {f"{number:g}", f"{number:.1f}", f"{number:.2f}", str(number)}
    return any(re.search(rf"(?<![\d.]){re.escape(s)}(?![\d])", text) for s in shown)


def scratch_dir() -> Path:
    folder = paths.CACHE_DIR / "datasheets"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def temporary_pdf(data: bytes) -> Path:
    handle = tempfile.NamedTemporaryFile(
        suffix=".pdf", dir=scratch_dir(), delete=False, prefix="download-"
    )
    with handle:
        handle.write(data)
    return Path(handle.name)
