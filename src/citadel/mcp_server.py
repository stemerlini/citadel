"""Citadel as an MCP server (stdio), for Claude Code and other agents.

    citadel mcp          # started by the agent, not by hand

Tools are small and typed: the read-only ones (search, get, read, cite,
list_references, topics) can be allowed once, while `add` changes the library
and reaches the network, so clients can keep asking before it runs. Full text is
served in bounded chunks or by section, so a 200-page standard never floods an
agent's context. stdout carries the protocol: nothing here may print to it.
"""

from __future__ import annotations

import re
import time
from collections import Counter

import mcp.types as types
from mcp.server.mcpserver import MCPServer

from . import __version__, cite, edit, paths, record, web
from .config import Config
from .index import Index

INSTRUCTIONS = """\
Citadel is the user's own reference library (papers, books, standards, slides), with
metadata, topic folders, PDFs and Markdown full text.
- Before searching the web for literature, search Citadel: the user may already have it.
- Cite with citekeys, Pandoc style: [@tylka1997creme96]. `cite` gives formatted
  references or BibTeX for them.
- Read papers through `get` (metadata + outline) and then `read` (a section or a chunk);
  do not open the PDF when Markdown exists.
- References may live in several libraries (e.g. Personal and a work library); each
  result says which (`library`). Never copy a paper from one library into another.
- Part datasheets live in their own library (type `datasheet`, citekey like
  ti-tps7a4501-slvs720f). `datasheet` gives a part's record by MPN: documents and the
  parameters already extracted. Read the datasheet's Markdown through `get` and `read`
  with that citekey, then write each value you find with `datasheet_set_parameter`,
  always with its page and the exact quote; the user reviews them.
- When you find or download a paper the user will want to keep, offer to `add` it
  (PDF path, DOI or arXiv id): it is then identified, named and filed.
"""

READ_LIMIT = 12_000  # characters per `read` call unless asked otherwise
REFRESH_SECONDS = 20  # how often the index is brought in line with the files


class State:
    """The libraries and their one index, refreshed when they may have changed."""

    def __init__(self) -> None:
        self.config = Config.load()
        self.index = Index(paths.INDEX_FILE, self.config.libraries())
        self.refreshed = 0.0

    def library(self, name: str = ""):
        """A library by name or tag; "" is the default (first) one."""
        return self.config.library_named(name)

    def fresh(self) -> Index:
        if time.monotonic() - self.refreshed > REFRESH_SECONDS:
            self.index.reindex()
            self.refreshed = time.monotonic()
        return self.index


def build_server() -> MCPServer:
    state = State()
    server = MCPServer("citadel", title="Citadel", version=__version__, instructions=INSTRUCTIONS)
    read_only = types.ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    def search(query: str, limit: int = 10, topic: str = "", library: str = "") -> dict:
        """Full-text search of all libraries (titles, authors, abstracts, tags and the
        converted text), best matches first. `topic` limits it to a topic folder and its
        subtopics, e.g. "space-engineering/radiation-effects"; `library` to one library
        (by name, e.g. "Personal")."""
        index = state.fresh()
        try:
            name = state.library(library).name if library else ""
        except LookupError as error:
            return {"error": str(error)}
        rows = index.search(query, limit=max(limit * 3, 30) if topic else limit, library=name)
        if topic:
            rows = [r for r in rows if r["topic"] == topic or r["topic"].startswith(f"{topic}/")][
                :limit
            ]
        return {"query": query, "results": [_summary(r) | {"snippet": r["snippet"]} for r in rows]}

    @server.tool(annotations=read_only)
    def get(citekey: str) -> dict:
        """Everything about one reference: metadata, abstract, files, and an outline of
        its Markdown full text (section headings with their sizes) to choose what to
        `read`."""
        index = state.fresh()
        row = index.get(citekey)
        if row is None:
            return {"error": f"no reference {citekey}; use search"}
        folder = index.path(row)
        data = row["data"]
        body = _body(folder)
        text = record.fulltext(body)
        return {
            **{
                k: data[k]
                for k in (
                    "citekey",
                    "title",
                    "type",
                    "authors",
                    "year",
                    "journal",
                    "volume",
                    "issue",
                    "pages",
                    "publisher",
                    "doi",
                    "arxiv",
                    "isbn",
                    "url",
                    "abstract",
                    "topic",
                    "tags",
                    "status",
                    "attachments",
                )
                if data.get(k)
            },
            "citekey": row["citekey"],  # the index's key (unique across libraries)
            "library": row["library"],
            "online": {
                "publisher": web.publisher_url(data.get("doi", ""), data.get("arxiv", "")) or None,
                "search": web.search_url(data["title"], data.get("authors"), data.get("year")),
            },
            "files": {
                "folder": str(folder),
                "pdf": str(folder / f"{folder.name}.pdf") if row["has_pdf"] else None,
                "markdown": str(folder / f"{folder.name}.md"),
            },
            "markdown": {
                "available": bool(text),
                "characters": len(text),
                "outline": _outline(text),
            }
            if text
            else {
                "available": False,
                "note": "not converted yet (the user can run `citadel convert`)",
            },
        }

    @server.tool(annotations=read_only)
    def read(citekey: str, section: str = "", start: int = 0, max_chars: int = READ_LIMIT) -> dict:
        """Read a reference's Markdown full text. Give `section` (a heading from `get`'s
        outline, e.g. "3 Results" or just "3") to read that section, or `start` to page
        through the text; `next_start` tells where the following chunk begins. Equations
        are LaTeX; figures are referenced as figures/… images."""
        index = state.fresh()
        row = index.get(citekey)
        if row is None:
            return {"error": f"no reference {citekey}; use search"}
        text = record.fulltext(_body(index.path(row)))
        if not text:
            return {
                "error": f"{citekey} has no Markdown yet",
                "abstract": row["data"].get("abstract", ""),
            }
        max_chars = max(1000, min(max_chars, 50_000))
        if section:
            span = _section_span(text, section)
            if span is None:
                return {"error": f"no section {section!r}", "outline": _outline(text)}
            begin, end = span
            begin += start
        else:
            begin, end = start, len(text)
        chunk_end = min(end, begin + max_chars)
        return {
            "citekey": citekey,
            "section": section or None,
            "start": begin,
            "end": chunk_end,
            "total": len(text),
            "text": text[begin:chunk_end],
            "next_start": (chunk_end - (span[0] if section else 0)) if chunk_end < end else None,
        }

    @server.tool(name="cite", annotations=read_only)
    def cite_references(citekeys: list[str], style: str = "reference") -> dict:
        """Citations for references: style "reference" (formatted, APA-like), "bibtex"
        (entries for LaTeX/Pandoc), or "key" (the citekeys themselves)."""
        if style not in cite.FORMATS:
            return {"error": f"style must be one of {', '.join(cite.FORMATS)}"}
        index = state.fresh()
        found, missing = [], []
        for key in citekeys:
            try:
                ref = edit.load_indexed(index, key)
            except edit.EditError:
                missing.append(key)
                continue
            ref.citekey = key  # the index's key (unique across libraries)
            found.append(cite.format_ref(ref, style).rstrip("\n"))
        return {"style": style, "citations": found, "missing": missing}

    @server.tool(annotations=read_only)
    def list_references(
        topic: str = "",
        tag: str = "",
        type: str = "",
        status: str = "",
        sort: str = "added",
        limit: int = 50,
        library: str = "",
    ) -> dict:
        """List references, filtered by topic folder (subtopics included), tag, type
        (article, book, standard, slides…), reading status (unread, reading, read) or
        library (by name). sort: added (newest first), year, author or title."""
        index = state.fresh()
        try:
            name = state.library(library).name if library else ""
            rows = index.list(
                topic=topic,
                tag=tag,
                type=type,
                status=status,
                sort=sort,
                limit=limit,
                library=name,
            )
        except (ValueError, LookupError) as error:
            return {"error": str(error)}
        return {"count": len(rows), "references": [_summary(r) for r in rows]}

    @server.tool(annotations=read_only)
    def topics(library: str = "") -> dict:
        """A library's topic folders (the default library unless `library` names one)
        with descriptions and how many references each holds (subtopics included):
        useful to browse, or to pick a topic for `add`."""
        index = state.fresh()
        try:
            chosen = state.library(library)
        except LookupError as error:
            return {"error": str(error)}
        counts: Counter[str] = Counter()
        for row in index.list(library=chosen.name):
            topic = row["topic"]
            while topic:
                counts[topic] += 1
                topic = topic.rsplit("/", 1)[0] if "/" in topic else ""
        return {
            "library": chosen.name,
            "topics": [
                {"path": t.path, "description": t.description, "references": counts[t.path]}
                for t in chosen.topics()
            ],
        }

    @server.tool(annotations=types.ToolAnnotations(read_only_hint=True, open_world_hint=True))
    def references(
        citekey: str = "", doi: str = "", direction: str = "references", limit: int = 50
    ) -> dict:
        """The citation graph around a paper (from OpenAlex): direction "references" is
        what it cites, "cited_by" what cites it (most cited first). Give a library
        citekey, or a DOI for any paper. Each work says whether it is already in the
        library (in_library: its citekey) and whether an open-access PDF exists; `add`
        its DOI or arXiv id to fetch it."""
        from .graph import Graph
        from .sources import Http

        if direction not in ("references", "cited_by"):
            return {"error": 'direction must be "references" or "cited_by"'}
        index = state.fresh()
        http = Http(state.config.metadata.contact_email)
        try:
            graph = Graph(http, index)
            try:
                work = graph.work_for(citekey) if citekey else graph.lookup(doi=doi)
            except LookupError as error:
                return {"error": str(error)}
            if work is None:
                return {"error": "OpenAlex does not know this paper"}
            works = (
                graph.cited_by(work, limit)
                if direction == "cited_by"
                else graph.references(work)[:limit]
            )
        finally:
            http.close()
        return {
            "paper": work.as_dict(),
            "direction": direction,
            "count": len(works),
            "works": [w.as_dict() for w in works],
        }

    @server.tool(
        annotations=types.ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        )
    )
    def add(target: str, topic: str = "", agent: str = "claude", library: str = "") -> dict:
        """Add a paper to the library: a local PDF/office file path (copied, never moved),
        a DOI ("doi:10.…" or bare; its open-access PDF is fetched when one exists), or an
        arXiv id ("arxiv:2101.12345", downloaded).
        Citadel identifies, names and files it; if unsure it waits in the user's review
        queue. Give `topic` (see `topics`) when you know it. Duplicates are refused.
        `library` picks the library (default: the first one); ask the user when the
        paper is work material and there is a work library."""
        from .ingest import Ingester
        from .sources import Http, SourceError

        try:
            chosen = state.library(library)
        except LookupError as error:
            return {"status": "error", "reason": str(error)}
        if not chosen.exists():
            return {"status": "error", "reason": f"library {chosen.name} is not available"}
        index = state.fresh()
        http = Http(state.config.metadata.contact_email)
        try:
            result = Ingester(chosen, index, http, state.config).add(
                target, topic=topic, source=f"agent:{agent}"
            )
        except (OSError, ValueError, SourceError) as error:
            return {"status": "error", "reason": str(error)}
        finally:
            http.close()
        state.refreshed = 0.0
        return {k: v for k, v in result.as_dict().items() if v not in ("", 0.0, None)}

    @server.tool(annotations=read_only)
    def datasheet(mpn: str, revision: str = "") -> dict:
        """The datasheet record of a part by manufacturer part number: manufacturer, citekey,
        revision, documents (PDF and Markdown paths) and parameters, each with unit,
        condition, page, quote, state (extracted | reviewed) and who extracted it.
        `revision` picks an older one than the newest; `revisions` lists them."""
        from .datasheet import Datasheets

        try:
            data = Datasheets(state.config, state.fresh()).handover(mpn, revision)
        except LookupError as error:
            return {"status": "error", "reason": str(error)}
        return data or {"status": "error", "reason": f"no datasheet record for {mpn}"}

    @server.tool(
        annotations=types.ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=False
        )
    )
    def datasheet_set_parameter(
        mpn: str,
        name: str,
        value: float | str,
        unit: str,
        page: int,
        quote: str,
        condition: str = "",
        by: str = "agent",
        revision: str = "",
    ) -> dict:
        """Record one value read from a datasheet. `name` is from the fixed vocabulary
        (theta_jb, theta_ja, theta_jc, theta_jc_top, theta_jc_bot, psi_jb, psi_jt in K/W;
        tj_max, t_op_min, t_op_max, t_stg_min, t_stg_max, fit_t_c, htol_t_c in °C; package,
        msl, lead_finish, ecss_group (ECSS-Q-ST-30-11 family code, e.g. "10-09") as text;
        pins, htol_failures as counts; pitch_mm, body_l_mm, body_w_mm, body_h_mm in mm;
        mass_g; power_max_w; v_max (rated voltage of the main stress), vcc_max (supply
        absolute maximum), vcc_rec_max (supply maximum recommended) in V; fit in FIT;
        fit_cl in %; ea_ev; htol_device_hours
        in h). `page` is the PDF page and `quote` the exact words and number you read it
        from; `condition` says which variant (package, test) it holds for. The value is
        stored as `extracted` until the user reviews it; a reviewed one is never replaced.
        Several values of one name are fine when their conditions differ."""
        from .datasheet import DatasheetError, Datasheets

        try:
            return Datasheets(state.config, state.fresh()).set_parameter(
                mpn, name, value, unit, page, quote, condition, by=by, revision=revision
            )
        except (DatasheetError, LookupError) as error:
            return {"status": "error", "reason": str(error)}

    @server.tool(
        annotations=types.ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=False
        )
    )
    def datasheet_remove_parameter(
        mpn: str, name: str, condition: str | None = None, revision: str = ""
    ) -> dict:
        """Remove a wrong value from a part's record: every value of `name`, or only the one
        with this `condition`. Use it for a value you found to be wrong, then write the right
        one with `datasheet_set_parameter` if there is one."""
        from .datasheet import DatasheetError, Datasheets

        try:
            removed = Datasheets(state.config, state.fresh()).remove_parameter(
                mpn, name, condition, revision
            )
        except (DatasheetError, LookupError) as error:
            return {"status": "error", "reason": str(error)}
        return {"status": "ok" if removed else "not_found", "name": name}

    return server


def _summary(row: dict) -> dict:
    authors = row["authors"].split("; ") if row["authors"] else []
    return {
        "citekey": row["citekey"],
        "library": row["library"],
        "title": row["title"],
        "year": row["year"],
        "authors": authors[:3] + (["et al."] if len(authors) > 3 else []),
        "type": row["type"],
        "topic": row["topic"],
        "has_markdown": bool(row["has_fulltext"]),
        "has_pdf": bool(row["has_pdf"]),
    }


def _body(folder) -> str:
    try:
        return record.split((folder / f"{folder.name}.md").read_text(encoding="utf-8"))[1]
    except (OSError, record.RecordError):
        return ""


HEADING = re.compile(r"^(#{1,6}) +(.+?)[ \t]*$", re.MULTILINE)


def _headings(text: str) -> list[tuple[int, int, str]]:
    """(position, level, heading) of every heading outside display maths."""
    maths = [(m.start(), m.end()) for m in re.finditer(r"\$\$.+?\$\$", text, re.DOTALL)]
    return [
        (m.start(), len(m.group(1)), m.group(2).strip())
        for m in HEADING.finditer(text)
        if not any(a <= m.start() < b for a, b in maths)
    ]


def _outline(text: str) -> list[dict]:
    heads = _headings(text)
    outline = []
    for i, (pos, level, heading) in enumerate(heads):
        end = next((p for p, lv, _ in heads[i + 1 :] if lv <= level), len(text))
        outline.append({"section": heading, "level": level, "characters": end - pos})
    return outline


def _section_span(text: str, wanted: str) -> tuple[int, int] | None:
    """Where a section starts and ends (its subsections included). Matches the whole
    heading or its number ("3", "2.1") or a case-insensitive prefix of its title."""
    wanted_l = wanted.strip().lower().rstrip(".")
    heads = _headings(text)
    for i, (pos, level, heading) in enumerate(heads):
        h = heading.lower()
        number = h.split()[0].rstrip(".") if h.split() else ""
        title = h[len(number) :].strip() if number[:1].isdigit() else h
        if wanted_l in (h, number) or (len(wanted_l) > 3 and title.startswith(wanted_l)):
            end = next((p for p, lv, _ in heads[i + 1 :] if lv <= level), len(text))
            return pos, end
    return None


def main() -> None:
    build_server().run("stdio")
