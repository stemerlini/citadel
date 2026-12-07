"""`citadel datasheet …`: the datasheet library from the command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .datasheet import VOCABULARY, DatasheetError, Datasheets


def _open():
    """(config, index, sheets), with the index brought up to date."""
    from . import paths
    from .config import Config
    from .index import Index

    config = Config.load()
    try:
        config.datasheet_library()
    except LookupError as error:
        raise DatasheetError(str(error)) from error
    index = Index(paths.INDEX_FILE, config.libraries())
    index.reindex()
    return config, index, Datasheets(config, index)


def _emit(data, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False) if as_json else text)


def _run(args: argparse.Namespace, work) -> int:
    try:
        config, index, sheets = _open()
    except DatasheetError as error:
        _emit({"error": str(error)}, args.json, f"Error: {error}")
        return 1
    try:
        return work(config, index, sheets)
    except DatasheetError as error:
        _emit({"error": str(error)}, args.json, f"Error: {error}")
        return 1
    finally:
        index.close()


def cmd_fetch(args: argparse.Namespace) -> int:
    from .datasheet_fetch import Fetcher, lines_from

    def work(config, index, sheets):
        lines = lines_from(args.targets)
        if not lines:
            _emit({"results": []}, args.json, "No part numbers.")
            return 0
        fetcher = Fetcher(config, sheets)
        results = []
        try:
            for line in lines:
                result = fetcher.fetch(line)
                results.append(result)
                if not args.json:
                    print(_fetch_line(result), flush=True)
        finally:
            fetcher.close()
        converted = []
        if args.convert:
            converted = _convert([r.citekey for r in results if r.status == "filed"], config, index)
        if args.json:
            _emit({"results": [r.as_dict() for r in results], "converted": converted}, True, "")
        failed = [r for r in results if r.status in ("error", "not-found")]
        return 1 if failed else 0

    return _run(args, work)


def _fetch_line(result) -> str:
    where = f" from {result.source}" if result.source else ""
    line = f"{result.status:<9} {result.mpn}  {result.citekey}{where}".rstrip()
    if result.reason:
        line += f"\n          {result.reason}"
    for note in result.notes:
        line += f"\n          note: {note}"
    return line


def _convert(citekeys: list[str], config, index) -> list[dict]:
    from .convert import Converter, ConvertError

    if not citekeys:
        return []
    converter = Converter(index, config)
    try:
        results = converter.run(converter.pending(citekeys))
    except ConvertError as error:
        print(f"Error: {error}", file=sys.stderr)
        return []
    return [r.as_dict() for r in results]


def cmd_get(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        data = sheets.handover(args.mpn, args.revision)
        if data is None:
            _emit(
                {"error": f"no datasheet record for {args.mpn}"},
                args.json,
                f"No datasheet for {args.mpn}.",
            )
            return 1
        _emit(data, args.json, _describe(data))
        return 0

    return _run(args, work)


def _describe(data: dict) -> str:
    lines = [
        f"{data['mpn']}  {data['manufacturer']}  {data['citekey']}  rev {data['revision']}"
        + (f"  {data['date']}" if data["date"] else ""),
    ]
    lines += [f"  {d['type']}: {d['pdf']}" for d in data["documents"]]
    if data["distributor"]:
        lines.append(
            "  distributor: "
            + ", ".join(f"{k}={v}" for k, v in data["distributor"].items() if k != "product_url")
        )
    for p in data["parameters"]:
        unit = f" {p['unit']}" if p["unit"] else ""
        cond = f" [{p['condition']}]" if p["condition"] else ""
        mark = "✓" if p["state"] == "reviewed" else "·"
        lines.append(
            f"  {mark} {p['name']:<18} {p['value']}{unit}{cond}  p.{p['page']}  ({p['by']})"
        )
    return "\n".join(lines)


def cmd_list(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        rows = [
            {
                "citekey": r["citekey"],
                "mpns": r["data"].get("mpns") or [r["data"].get("mpn", "")],
                "revision": r["data"].get("revision", ""),
                "parameters": len(r["data"].get("parameters") or []),
                "unreviewed": sum(
                    1 for p in r["data"].get("parameters") or [] if p.get("state") != "reviewed"
                ),
                "markdown": bool(r["has_fulltext"]),
            }
            for r in sheets.rows()
        ]
        text = "\n".join(
            f"{r['citekey']:<40} {', '.join(r['mpns'])}  {r['parameters']} values, "
            f"{r['unreviewed']} to review" + ("" if r["markdown"] else ", no Markdown yet")
            for r in rows
        )
        _emit({"datasheets": rows}, args.json, text or "No datasheets yet.")
        return 0

    return _run(args, work)


def cmd_set(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        result = sheets.set_parameter(
            args.mpn,
            args.name,
            args.value,
            args.unit if args.unit is not None else VOCABULARY.get(args.name, ("",))[0],
            args.page,
            args.quote,
            condition=args.condition,
            by=args.by,
            revision=args.revision,
            state="reviewed" if args.reviewed else "extracted",
            override_review=True,  # the user's own command
        )
        _emit(result, args.json, f"{args.name} set on {result['citekey']}")
        for warning in result["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
        return 0

    return _run(args, work)


def cmd_unset(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        if not sheets.remove_parameter(args.mpn, args.name, args.condition, args.revision):
            raise DatasheetError(f"{args.mpn} has no {args.name} value to remove")
        _emit({"removed": args.name}, args.json, f"{args.name} removed")
        return 0

    return _run(args, work)


def cmd_review(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        count = sheets.review(args.mpn, args.names or None, args.revision)
        _emit({"reviewed": count}, args.json, f"{count} values marked reviewed")
        return 0

    return _run(args, work)


def cmd_extract(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        result = sheets.extract_tables(args.mpn, args.revision)
        text = f"stored: {', '.join(result['stored']) or 'nothing'}"
        text += "".join(f"\n  left: {line}" for line in result["left"])
        text += "".join(
            f"\n  several columns, for the agent: {m['name']} p.{m['page']}: {m['quote']}"
            for m in result["multi_column"]
        )
        _emit(result, args.json, text)
        return 0

    return _run(args, work)


def cmd_file(args: argparse.Namespace) -> int:
    def work(config, index, sheets):
        pdf = Path(args.pdf).expanduser()
        if args.type == "datasheet":
            status, citekey = sheets.file_pdf(args.mpn, pdf, args.manufacturer, source="manual")
        else:
            status, citekey = "attached", sheets.attach(args.mpn, pdf, args.type)
        _emit({"status": status, "citekey": citekey}, args.json, f"{status} {citekey}")
        return 0

    return _run(args, work)


def register(sub, common: argparse.ArgumentParser) -> None:
    parser = sub.add_parser(
        "datasheet", help="datasheets and part parameters (the Citadel-datasheets library)"
    )
    commands = parser.add_subparsers(dest="datasheet_command", required=True)

    fetch = commands.add_parser(
        "fetch", parents=[common], help="datasheets for a BOM (CSV) or part numbers"
    )
    fetch.add_argument("targets", nargs="+", help="a BOM .csv, or MPNs")
    fetch.add_argument("--convert", action="store_true", help="convert new ones to Markdown")
    fetch.set_defaults(func=cmd_fetch)

    get = commands.add_parser("get", parents=[common], help="a part's record (--json: handover)")
    get.add_argument("mpn")
    get.add_argument("--revision", default="", help="a revision other than the newest")
    get.set_defaults(func=cmd_get)

    commands.add_parser("list", parents=[common], help="every datasheet").set_defaults(
        func=cmd_list
    )

    setter = commands.add_parser("set", parents=[common], help="set a parameter by hand")
    setter.add_argument("mpn")
    setter.add_argument("name", choices=sorted(VOCABULARY))
    setter.add_argument("value")
    setter.add_argument("--unit", help="default: the parameter's own unit")
    setter.add_argument("--page", type=int, required=True)
    setter.add_argument("--quote", required=True)
    setter.add_argument("--condition", default="")
    setter.add_argument("--by", default="user")
    setter.add_argument("--revision", default="")
    setter.add_argument("--reviewed", action="store_true", help="mark it reviewed at once")
    setter.set_defaults(func=cmd_set)

    unsetter = commands.add_parser(
        "unset", parents=[common], help="remove a wrong value (reviewed ones too)"
    )
    unsetter.add_argument("mpn")
    unsetter.add_argument("name", choices=sorted(VOCABULARY))
    unsetter.add_argument(
        "--condition", default=None, help="only the value with this condition (default: all)"
    )
    unsetter.add_argument("--revision", default="")
    unsetter.set_defaults(func=cmd_unset)

    review = commands.add_parser("review", parents=[common], help="mark values reviewed")
    review.add_argument("mpn")
    review.add_argument("names", nargs="*", help="only these (default: all)")
    review.add_argument("--revision", default="")
    review.set_defaults(func=cmd_review)

    extract = commands.add_parser(
        "extract", parents=[common], help="read the thermal table from the PDF"
    )
    extract.add_argument("mpn")
    extract.add_argument("--revision", default="")
    extract.set_defaults(func=cmd_extract)

    filing = commands.add_parser(
        "file", parents=[common], help="file a PDF you have: a datasheet or a reliability report"
    )
    filing.add_argument("mpn")
    filing.add_argument("pdf")
    filing.add_argument("--type", choices=("datasheet", "reliability-report"), default="datasheet")
    filing.add_argument("--manufacturer", default="")
    filing.set_defaults(func=cmd_file)
