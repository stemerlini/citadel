<p align="center"><img src="assets/banner.png" alt="Citadel: a reference library for scientists, in the terminal" width="100%"></p>

# Citadel

A reference library for scientists, in the terminal: a keyboard-driven Mendeley for
[Omarchy](https://omarchy.org) whose library is plain files on your OneDrive.

- **Drop it in the inbox, it gets filed.** PDFs (and slides, standards, theses) are
  identified from their DOI, arXiv id or text through Crossref, OpenAlex and arXiv,
  renamed, and filed under a topic folder. Anything uncertain waits in a review queue;
  with `review_all = true` in `[ingest]` everything does, until you accept it.
- **Cite without leaving the keyboard.** Stable citekeys, formatted references, BibTeX
  and a `library.bib` for LaTeX and Pandoc.
- **Read it as text.** PDFs become Markdown with equations and figures (Marker, on the
  GPU), so search covers the full text and agents can quote it.
- **Follow the citations.** A paper's references and citing works, with open-access
  PDFs fetched in one keystroke; paywalled ones through your library's sign-in.
- **Built for agents.** An MCP server and an agent skill let Claude Code and Copilot
  search, read and cite your library.
- **Your files stay yours.** No paid services and no lock-in: every reference is a
  folder holding the PDF and a Markdown file with YAML metadata.

See [PLAN.md](PLAN.md) for the design and the phases.

## Install (Omarchy)

```sh
tools/install-omarchy     # safe to re-run after pulling changes
```

This sets up the Python environment, the `citadel` command (`~/.local/bin`), an
apps-menu entry with icon, the inbox watcher (systemd user service
`citadel-watch`) and the desktop conversion widget (shell plugin
`smerlini.citadel`). `tools/uninstall-omarchy` removes all of it; the library is
never touched.

A library is a folder named `Citadel-<tag>`, always lower case: `Citadel-personal`,
`Citadel-work`, `Citadel-local`. The tag comes from the folder name, not from the drive
it sits on, and the TUI marks each reference with the tag's first letter (`p`, `w`, `l`),
so no two tags may start with the same letter. Set it up in the app (below), or change
`library` in `data/config.toml` (or set `CITADEL_LIBRARY`). The topic tree lives in the
library's `topics.toml`.

A topic can claim documents whatever their words, by type or by file name; keywords then
choose among its subtopics, and papers that only mention a standard stay with their subject:

```toml
["standards"]
types = ["standard"]          # also slides, poster, book, thesis…
["training/trad-course"]
files = ["*TRAD_FOR_*"]       # globs on the name a file arrived with; beat types
```

After changing topics, `R` in the review retries what waits there.

Several libraries (say a personal one and one on a work OneDrive) are searched as one.
Files never move between them: each library has its own inbox, review queue, topics and
`library.bib`.

```toml
[[libraries]]
path = "/home/me/OneDrive-Personal/Citadel-personal"
[[libraries]]
path = "/home/me/OneDrive-SES/Citadel-work"
```

An older folder named otherwise (`Citadel`) still works; the app offers once to rename
it `Citadel-<tag>`. On OneDrive the rename is made on OneDrive itself (after any
uploads finish, guarded against a concurrent change), and another computer whose config
still points at the old name follows the new folder by itself.

The first library is the default for `add`. A library whose folder is missing (account
not mounted) is skipped and shown by `citadel doctor`. After adding one:
`citadel init && citadel reindex`.

## Install (another machine)

The library is shared through OneDrive; each machine keeps its own index. The inbox
watcher can run on every machine: before filing a PDF a watcher claims it, moving it
into `_inbox/.claimed/<host>/`. When the library folder is
on an rclone mount of OneDrive (`rclone mount onedrive-personal: ~/OneDrive-Personal`),
Citadel makes the claim on OneDrive itself, a move guarded by the file's eTag, so only
one machine wins. Elsewhere it is only a local rename: keep the watcher on one machine there (`--no-watch` on the others; later
runs of the installer keep it off, `--watch` turns it back on).

```sh
gh repo clone stemerlini/citadel ~/Projects/citadel
~/Projects/citadel/tools/install-omarchy            # or --no-watch
citadel reindex   # builds this machine's index from the library
```

On Ubuntu or another Linux without Omarchy, an agent can follow
[INSTALL-LINUX.md](INSTALL-LINUX.md) step by step. In short, with
[uv](https://docs.astral.sh/uv/) and access to this repository:

```sh
uv tool install git+https://github.com/stemerlini/citadel   # `uv tool upgrade citadel` later
citadel init --library ~/OneDrive/Citadel-personal                # wherever OneDrive syncs it
citadel reindex   # builds this machine's index from the library
citadel           # the TUI; `citadel mcp` serves the library to agents
```

`init` writes the config to `~/.local/share/citadel/data/config.toml`. Opening PDFs
and pages uses `xdg-open` (Linux).

Fixing or changing Citadel from any machine: see [AGENTS.md](AGENTS.md).

## PDF → Markdown (Marker, on the GPU)

Marker runs in its own environment, and its OCR model is served by llama.cpp:

```sh
omarchy pkg add llama-cpp ggml-cuda                  # official Arch packages
mise install python@3.13
$(mise where python@3.13)/bin/python3 -m venv .venv-convert
.venv-convert/bin/pip install marker-pdf
citadel convert --all                                # models download on the first run
```

While converting, a card on the desktop shows the progress and the GPU at work
(installed by `tools/install-omarchy`).

## The app

```sh
citadel          # opens the TUI
```

The first time, it asks where your library should live: it lists the synced folders it
finds (OneDrive, Dropbox…, also under `~/Cloud`), your home folder (this computer only)
and any `Citadel-<tag>` library already there, and asks for a tag (`personal`). The folder
is `<location>/Citadel-<tag>`. **Settings** (`S`) adds more libraries, each with its own
tag (`work`, `local`…), renames a tag (and its folder, `e`), and sets the optional
paywall sign-in.
The list opens at once from the index; Citadel then reads the library folder in the
background. On OneDrive that can take minutes (after a rename, or on a new computer):
references not read back yet are greyed out with `…`, and opening, editing or citing them
waits until they are. Settings are saved to `data/config.toml`, comments kept. Colours follow the Omarchy
theme; elsewhere Citadel uses Omarchy's default, Tokyo Night.

| Key | Action | Key | Action |
|---|---|---|---|
| `Space` | preview: PDF page + details (`←/→` pages, `Tab` full text) | `Enter` | open the PDF |
| `/` | search titles, authors, abstracts, tags and full text | `Esc` | clear the search |
| `c` / `b` / `k` | copy the reference / BibTeX / citekey | `r` | unread → reading → read |
| `e` | edit metadata (`Ctrl+S` saves) | `t` | move to another topic |
| `m` | convert to Markdown (GPU) | `a` | add a PDF, `doi:…` or `arxiv:…` |
| `i` | read every library's inbox, then their review queues (`a` accept, `t` other topic, `d` DOI, `x` reject, `v` mark, `R` retry) | `D` | duplicates: keep one copy |
| `f` | citation tree: references / cited by, step in (`Enter`) and back (`←`), `a` add | | |
| `w` | open the publisher page (DOI) | `g` | Google search for the paper |
| `L` / 🔑 | sign in to your library (paywalled papers) | `S` | settings: libraries, sign-in |
| `?` | about | `K` | re-key: new citekey and file names from corrected metadata |

No PDF for a reference (MD column `—`)? Press `w` (or `g`), download it with your
institutional access, and drop it into `_inbox/`: Citadel recognises it and attaches it to
that reference. `citadel attach CITEKEY file.pdf` does the same by hand.

Filed under the wrong paper (a wrong DOI match)? Correct the metadata with `e` (title,
authors, year, DOI, abstract), then press `K` (or `citadel rekey CITEKEY`): the reference
gets the citekey and folder name its corrected metadata implies, and `library.bib`
follows. The old key stops working, so it refuses while a note in the Obsidian vault
still cites it (`--force` to do it anyway; LaTeX documents elsewhere are not checked).

### Paywalled papers: sign-in accounts

Optional. Click 🔑 in the top bar (or `L`, or Settings `S` then `s`) for the list of
accounts: `a` adds one, `e` edits, `x` removes, Enter signs in. An account is anything that
gives you access to papers: your university library (Imperial:
`https://library-search.imperial.ac.uk/`), a company, a publisher account (IEEE,
Springer…). Give it a name and its sign-in page, then sign in once (or `citadel login
[name]`). All accounts share one Chromium profile of Citadel's own, so a publisher's page
loads with every access you have. From then on `w`, `g` and `citadel web` open pages
there, and every download lands in `_inbox/`. On a publisher's page, use "Access through
your institution" the first time, then click the PDF button: the watcher attaches the
file to its reference. You do the clicking and Citadel never sees your password; the
sessions stay in `data/browser/citadel/` on this machine. The profile reopens where it
left off, so sign-ins survive closing the window; on Microsoft's sign-in page answer
**Yes** to "Stay signed in?". For a library that uses EZproxy, also set its proxy prefix
and publisher links go through it.

Slides, posters, books, standards and reports stay filed under their topic and are also
gathered in the sidebar by kind; datasheets (which have no topics) get their own Datasheets entry. Slides and posters are recognised from their pages (landscape,
presentation software, few words) and described from the deck itself.

The **MD** column: `✓` Markdown ready · `⟳` converting now · `·` not converted yet · `—` no PDF.

Office documents (`.docx`, `.odt`, `.pptx`, …) are converted to PDF with LibreOffice and
filed with the original kept next to the PDF; annexes and supplements of a filed
reference (e.g. `ECSS-…-Annex-A.docx`) are attached to it under `attachments/`.

## Daily use

```sh
citadel ingest              # file what is in <library>/_inbox (or send it to review)
citadel review              # what is waiting, with Citadel's proposal
citadel review accept NAME [--topic T] [--doi D]
citadel add arxiv:2101.12345 | doi:10.… | paper.pdf [--library SES]
citadel convert [CITEKEY…] [--all] [--force] [--ocr]
citadel search "kelvin helmholtz" [--library SES] ; citadel get CITEKEY
citadel list [--library Personal]
citadel cite CITEKEY… [--format reference|bibtex|key]   # from the index: works with the library offline
citadel refs CITEKEY [--cited-by] [--add N…]      # citation tree (OpenAlex); adds fetch open-access PDFs
citadel web CITEKEY [--google]                     # publisher page / Google search
citadel attach CITEKEY file.pdf                    # give a reference its PDF
citadel rekey CITEKEY [--force]                    # new citekey + names from corrected metadata
citadel duplicates [keep|ignore CITEKEY-or-file]   # deleted copies go to OneDrive's recycle bin
```

Every command takes `--json`.

## Agents

`tools/install-omarchy` registers the Citadel MCP server with Claude Code (user scope) and
GitHub Copilot CLI (`~/.copilot/mcp-config.json`), and links the `citadel` skill into
`~/.claude/skills/` and `~/.copilot/skills/`, so any agent session can use your library:

| MCP tool | Does |
|---|---|
| `search` | full-text search (optionally within a topic) |
| `get` | metadata, file paths, and an outline of the Markdown full text |
| `read` | the full text by section (`"2.1"`, `"Results"`) or in chunks (`next_start`) |
| `cite` | formatted references, BibTeX or citekeys |
| `list_references`, `topics` | browse the library |
| `references` | the citation tree: what a paper cites or what cites it, with library and open-access marks |
| `datasheet` | a part's datasheet record by MPN: documents, parameters with page, quote and state |
| `datasheet_set_parameter` | record a value read from a datasheet (name, unit, page, quote); stays `extracted` until reviewed |
| `add` | add a PDF, DOI or arXiv id (recorded as `agent:NAME`; a DOI brings its open-access PDF); the only tool that writes |

Other agents: run `citadel mcp` as a stdio MCP server. Results carry the reference's
`library`; `search`, `list_references`, `topics` and `add` take an optional `library`.
`library.bib` in each library's root holds that library's references as BibTeX (kept
current by the watcher; `citadel bib` on demand; `citadel bib --output FILE` writes
all libraries into one file).

## Datasheets

A second library, `Citadel-datasheets`, holds part datasheets keyed by manufacturer part
number and revision (citekey `ti-tps7a4501-slvs720f`). Add the folder to `[[libraries]]`
(after the others), run `citadel init`, and put your free DigiKey and Mouser keys in
`[datasheets]` of `config.toml` (or `DIGIKEY_CLIENT_ID`, `DIGIKEY_CLIENT_SECRET`,
`MOUSER_API_KEY`).

```sh
citadel datasheet fetch bom.csv --convert   # one record per distinct MPN; Markdown via Marker
citadel datasheet fetch TPS7A4501DCQR LT3045
citadel datasheet get TPS7A4501DCQR --json  # what Endura reads: documents and parameters
citadel datasheet file MPN report.pdf --type reliability-report
citadel datasheet extract MPN               # θ, ψ, Tj max, storage/operating range from the PDF;
                                            # one section or column per package: the record's `package`
                                            # or the MPN's package code picks it (named in the condition)
                                            # a range with min > max is skipped, never stored
                                            # changelog lines and revision-history pages are not read as ranges
citadel datasheet unset MPN name [--condition C]   # remove a wrong value
citadel datasheet review MPN [name…]        # mark extracted values reviewed
citadel datasheet set MPN v_max 50 --page 3 --quote "…"   # by hand; also vcc_max, vcc_rec_max (V),
                                            # ecss_group (text, e.g. 10-09), power_max_w, t_op_max
```

A BOM is a CSV with a manufacturer part number column (and optionally manufacturer and
datasheet URL). Each MPN is looked up in your `_inbox`, then the BOM's URL, DigiKey, Mouser.
If a manufacturer's site blocks scripted downloads, Citadel opens the page for you: save the
PDF into the datasheets `_inbox` and run `fetch` again. Every parameter keeps its page and
quote; agents write them with the MCP tool `datasheet_set_parameter`, and they stay
`extracted` until you accept them (`p` on a datasheet in the app, or `datasheet review`).

## Development

```sh
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```
