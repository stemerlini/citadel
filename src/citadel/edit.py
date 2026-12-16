"""Changing a filed reference: metadata, status, tags, and its topic folder.

Every change goes through the record (the .md frontmatter), then the index is
refreshed. Moving to another topic moves the whole reference folder. The
basename (folder and file names) and the citekey do not change on an edit: links
to them, in Obsidian notes or LaTeX documents, keep working. A reference filed under a
wrong identification gets new ones from its corrected metadata only when asked (rekey).
"""

from __future__ import annotations

import re
from dataclasses import fields
from pathlib import Path

from . import naming, record
from .index import Index
from .record import STATUSES, TYPES, Reference

EDITABLE = {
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
    "tags",
    "projects",
    "collections",
    "status",
    "rating",
}


class EditError(ValueError):
    """A change that cannot be made (unknown reference, topic, or value)."""


def record_path(index: Index, citekey: str) -> Path:
    row = index.get(citekey)
    if row is None:
        raise EditError(f"no reference {citekey}")
    folder = index.path(row)
    return folder / f"{folder.name}.md"


def load(index: Index, citekey: str) -> tuple[Reference, Path]:
    path = record_path(index, citekey)
    ref, _ = record.read(path)
    return ref, path


def load_indexed(index: Index, citekey: str) -> Reference:
    """The reference as the index holds it: no file is read, so it works with the library
    folder absent (a OneDrive mount that is down). For read-only uses such as cite."""
    row = index.get(citekey)
    if row is None:
        raise EditError(f"no reference {citekey}")
    return Reference.from_dict(row["data"])


def update(index: Index, citekey: str, topics: set[str] | None = None, **changes) -> Reference:
    """Apply field changes (and a topic move, with topic=…). Returns the new reference."""
    ref, path = load(index, citekey)
    unknown = set(changes) - EDITABLE - {"topic"}
    if unknown:
        raise EditError(f"cannot edit {', '.join(sorted(unknown))}")
    if "status" in changes and changes["status"] not in STATUSES:
        raise EditError(f"status must be one of {', '.join(STATUSES)}")
    if "type" in changes and changes["type"] not in TYPES:
        raise EditError(f"type must be one of {', '.join(TYPES)}")
    if "rating" in changes and changes["rating"] not in (None, 1, 2, 3, 4, 5):
        raise EditError("rating must be 1-5 (or empty)")

    new_topic = changes.pop("topic", ref.topic)
    known = {f.name for f in fields(Reference)}
    for name, value in changes.items():
        if name in known:
            setattr(ref, name, value)

    if new_topic != ref.topic:
        if topics is not None and new_topic not in topics:
            raise EditError(f"unknown topic {new_topic!r}")
        path = _move(index, path, new_topic)
        ref.topic = new_topic
    record.update_metadata(path, ref)
    index.add(path)  # just this record: a whole reindex reads every file in the library
    return ref


def cycle_status(index: Index, citekey: str) -> str:
    ref, _ = load(index, citekey)
    following = (
        STATUSES[(STATUSES.index(ref.status) + 1) % len(STATUSES)]
        if ref.status in STATUSES
        else STATUSES[0]
    )
    update(index, citekey, status=following)
    return following


def _move(index: Index, md_path: Path, topic: str) -> Path:
    folder = md_path.parent
    target = index.library_of(folder).root / topic / folder.name  # never another library
    if target.exists():
        raise EditError(f"{topic}/{folder.name} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    folder.rename(target)  # same filesystem: one rename, also on the OneDrive mount
    return target / md_path.name


def rekey(index: Index, citekey: str, vault: Path | None = None, force: bool = False) -> Reference:
    """Give a reference the citekey and basename its metadata implies now: for one
    filed under a wrong identification and corrected since. The folder and the files
    named after it are renamed. Links to the old key and name break, so it refuses
    while notes in the vault still use them, unless forced."""
    ref, path = load(index, citekey)
    folder = path.parent
    key = naming.unique(
        naming.citekey(ref.year, ref.title, ref.authors), index.citekeys() - {citekey}
    )
    taken = index.basenames() | {p.name for p in folder.parent.iterdir()}
    name = naming.unique(
        naming.basename(ref.year, ref.title, ref.authors), taken - {folder.name}, "-"
    )
    if key == ref.citekey and name == folder.name:
        raise EditError(f"{citekey} already has the key and name its metadata implies")
    if not force:
        users = cited_in(vault, ref.citekey, folder.name)
        if users:
            listed = ", ".join(p.name for p in users[:5])
            raise EditError(f"{ref.citekey} is still used in {listed}: update them or force")
    if name != folder.name:
        for file in folder.iterdir():
            if file.is_file() and file.stem == folder.name:
                file.rename(folder / f"{name}{file.suffix}")
        folder = folder.rename(folder.parent / name)
    ref.citekey, ref.basename = key, name
    record.update_metadata(folder / f"{name}.md", ref)
    index.forget(citekey)
    index.add(folder / f"{name}.md")
    return ref


def cited_in(vault: Path | None, citekey: str, basename: str) -> list[Path]:
    """Notes in the vault that cite the key ([@key]) or link the reference's files."""
    if vault is None or not vault.is_dir():
        return []
    pattern = re.compile(rf"@{re.escape(citekey)}(?![\w-])|{re.escape(basename)}")
    found = []
    for note in sorted(vault.rglob("*.md")):
        try:
            if pattern.search(note.read_text(encoding="utf-8", errors="ignore")):
                found.append(note)
        except OSError:
            continue
    return found
