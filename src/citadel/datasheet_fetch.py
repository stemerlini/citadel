"""From a BOM to datasheet records: `citadel datasheet fetch <bom.csv|MPN…>`.

One record per distinct MPN. Where a datasheet comes from, in order: a file you saved in
the datasheet library's _inbox, the URL in the BOM, DigiKey, then Mouser (their own links
to the manufacturer's PDF). The distributor's parametrics (package, temperature range,
lifecycle) are stored with the record whichever source gave the PDF.

Some manufacturer sites check for bots and refuse scripted downloads. Citadel does not
get around that: as for publishers (access.py) it opens the page in your browser, you
click the PDF, and the next `fetch` finds the file in _inbox and files it.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from . import access, paths
from .config import Config
from .datasheet import DatasheetError, Datasheets, norm, temporary_pdf
from .distributors import DistributorError, Distributors, Part

MAX_PDF = 80 * 1024 * 1024
BLOCKED = {401, 403, 429, 503}
COLUMNS = {
    "mpn": (
        "mpn",
        "manufacturer part number",
        "manufacturer part no",
        "manufacturer part no.",
        "mfr part number",
        "mfr part no",
        "mfr. part number",
        "manufacturer_part_number",
        "manufacturerpartnumber",
        "part number",
        "partnumber",
    ),
    "manufacturer": ("manufacturer", "mfr", "mfr.", "manufacturer name", "manufacturer_name"),
    "url": ("datasheet", "datasheet url", "datasheet_url", "datasheeturl", "url"),
}


@dataclass
class BomLine:
    mpn: str
    manufacturer: str = ""
    url: str = ""


@dataclass
class Fetched:
    mpn: str
    status: str  # filed | linked | exists | manual | not-found | error
    citekey: str = ""
    source: str = ""  # inbox | bom | digikey | mouser
    reason: str = ""
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in ("", [])}


def read_bom(path: Path) -> list[BomLine]:
    """Distinct MPNs of a BOM CSV (comma or semicolon, any common header spelling)."""
    text = path.read_text(encoding="utf-8-sig")
    delimiter = ";" if text.splitlines()[0].count(";") > text.splitlines()[0].count(",") else ","
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    headers = {(h or "").strip().casefold(): h for h in reader.fieldnames or []}
    column = {
        key: next((headers[name] for name in names if name in headers), "")
        for key, names in COLUMNS.items()
    }
    if not column["mpn"]:
        raise DatasheetError(
            f"{path.name} has no manufacturer part number column (looked for "
            f"{', '.join(COLUMNS['mpn'][:4])}…); columns are {', '.join(reader.fieldnames or [])}"
        )
    lines: dict[str, BomLine] = {}
    for row in reader:
        mpn = (row.get(column["mpn"]) or "").strip()
        if not mpn:
            continue
        line = lines.setdefault(norm(mpn), BomLine(mpn))
        for key in ("manufacturer", "url"):
            value = (row.get(column[key]) or "").strip() if column[key] else ""
            if value and not getattr(line, key):
                setattr(line, key, value)
    return list(lines.values())


def lines_from(targets: list[str]) -> list[BomLine]:
    lines: dict[str, BomLine] = {}
    for target in targets:
        path = Path(target).expanduser()
        found = (
            read_bom(path)
            if path.suffix.lower() == ".csv" and path.is_file()
            else [BomLine(target)]
        )
        for line in found:
            lines.setdefault(norm(line.mpn), line)
    return list(lines.values())


class Fetcher:
    def __init__(
        self,
        config: Config,
        sheets: Datasheets,
        distributors: Distributors | None = None,
        transport: httpx.BaseTransport | None = None,
        open_page=None,
    ):
        self.config = config
        self.sheets = sheets
        self.distributors = distributors or Distributors(config.datasheets, transport)
        self.client = httpx.Client(
            headers={"User-Agent": paths.USER_AGENT},
            timeout=60,
            follow_redirects=True,
            transport=transport,
        )
        self._open = open_page or self._open_in_browser

    def close(self) -> None:
        self.client.close()
        self.distributors.close()

    def _open_in_browser(self, url: str) -> bool:
        return access.open_page(self.config.access, self.sheets.library.inbox, url, publisher=False)

    # -- the flow ---------------------------------------------------------------------

    def fetch(self, line: BomLine) -> Fetched:
        existing = self.sheets.find(line.mpn)
        if existing:
            return Fetched(line.mpn, "exists", existing["citekey"])
        result = Fetched(line.mpn, "not-found")
        parts: dict[str, Part | None] = {}

        def part(name: str) -> Part | None:
            if name not in parts:
                try:
                    parts[name] = self.distributors.lookup(name, line.mpn)
                except DistributorError as error:
                    parts[name] = None
                    result.notes.append(str(error))
            return parts[name]

        blocked: list[str] = []
        pdf, source, url = self._inbox_file(line.mpn), "inbox", ""
        for name in ("bom", "digikey", "mouser"):
            if pdf:
                break
            found = part(name) if name != "bom" else None
            urls = [line.url] if name == "bom" else (found.datasheet_urls if found else [])
            for candidate in filter(None, urls):
                data, why = self.download(candidate)
                if data is not None:
                    pdf, source, url = temporary_pdf(data), name, candidate
                    break
                if why == "blocked":
                    blocked.append(candidate)
                else:
                    result.notes.append(f"{name}: {candidate}: {why}")
        if pdf is None:
            return self._unavailable(line, result, blocked, parts)
        # The distributor's parametrics are kept whichever source gave the PDF.
        info = next((p for n in ("digikey", "mouser") if (p := part(n))), None)
        manufacturer = line.manufacturer or (info.manufacturer if info else "")
        try:
            status, citekey = self.sheets.file_pdf(
                line.mpn,
                pdf,
                manufacturer,
                url=url,
                source=source,
                distributor=info.parametrics() if info else None,
            )
        except DatasheetError as error:
            return Fetched(line.mpn, "error", reason=str(error), notes=result.notes)
        finally:
            if source != "inbox":
                pdf.unlink(missing_ok=True)
        if source == "inbox":
            pdf.unlink(missing_ok=True)  # filed from the inbox: it is the library's now
        result.status, result.citekey, result.source = status, citekey, source
        if status == "filed":
            try:
                self.sheets.extract_tables(line.mpn)
            except (DatasheetError, OSError) as error:
                result.notes.append(f"thermal table: {error}")
        return result

    def _unavailable(self, line, result, blocked, parts) -> Fetched:
        info = next((p for p in parts.values() if p), None)
        page = (blocked or [""])[0] or (info.product_url if info else "") or line.url
        if page:
            opened = self._open(page)
            where = f"opened {page}" if opened else f"open {page}"
            result.status = "manual"
            result.reason = (
                f"{where} and save the PDF into {self.sheets.library.inbox}, then fetch again"
            )
        else:
            result.reason = "no datasheet link from the BOM, DigiKey or Mouser"
            if not any(self.distributors.configured(n) for n in ("digikey", "mouser")):
                result.reason += " (no distributor key is set: see [datasheets] in config.toml)"
        return result

    def download(self, url: str) -> tuple[bytes | None, str]:
        """(PDF bytes, "") or (None, why). why is "blocked" when the site refuses scripted
        downloads or answers with a web page instead of the PDF."""
        try:
            with self.client.stream("GET", url) as response:
                if response.status_code in BLOCKED:
                    return None, "blocked"
                if response.status_code != 200:
                    return None, f"answered {response.status_code}"
                data = b""
                for chunk in response.iter_bytes():
                    data += chunk
                    if len(data) > MAX_PDF:
                        return None, "larger than 80 MB"
        except httpx.HTTPError as error:
            return None, type(error).__name__
        if data[:5] == b"%PDF-":
            return data, ""
        return None, "blocked" if b"<html" in data[:2000].lower() else "not a PDF"

    def _inbox_file(self, mpn: str) -> Path | None:
        """A PDF saved in the inbox whose name holds the part number."""
        inbox = self.sheets.library.inbox
        if not inbox.is_dir():
            return None
        wanted = norm(mpn)
        for file in sorted(inbox.glob("*.pdf")):
            if wanted and (
                wanted in norm(file.stem) or norm(file.stem) in wanted and len(file.stem) >= 5
            ):
                return file
        return None
