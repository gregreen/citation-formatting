#!/usr/bin/env python3
"""
ads_to_html.py  —  Convert a NASA ADS BibTeX export to a formatted HTML
                   citation list.

Usage:
    python ads_to_html.py input.bib [output.html]

If output.html is omitted the file is written alongside the input with a
.html extension.
"""

import html
import re
import sys
from calendar import month_abbr
from pathlib import Path

import bibtexparser
from bibtexparser.bparser import BibTexParser
from pylatexenc.latex2text import LatexNodes2Text

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Authors whose names must always be shown and rendered in bold.
# Format: "FirstName LastName"  (middle names ignored in matching).
BOLD_AUTHORS = [
    "Gregory Green",
    "Xiangyu Zhang",
    "Taavet Kalda",
    "Soumavo Ghosh",
]

# Map from ADS journal macros / known strings → display names.
JOURNAL_MAP = {
    r"\apj":          "The Astrophysical Journal",
    r"\apjl":         "The Astrophysical Journal Letters",
    r"\apjs":         "The Astrophysical Journal Supplement Series",
    r"\mnras":        "Monthly Notices of the Royal Astronomical Society",
    r"\aap":          "Astronomy &amp; Astrophysics",
    r"\aanda":        "Astronomy &amp; Astrophysics",
    r"\aj":           "The Astronomical Journal",
    r"\araa":         "Annual Review of Astronomy and Astrophysics",
    "arXiv e-prints": "arXiv e-prints",
}

_latex = LatexNodes2Text()

# Month abbreviation → integer for sorting
_MONTH_ORDER = {m.lower(): i for i, m in enumerate(month_abbr) if m}

# ---------------------------------------------------------------------------
# Helper: LaTeX → plain Unicode
# ---------------------------------------------------------------------------

def _decode_latex(s: str) -> str:
    """Decode a LaTeX string to plain Unicode and strip residual braces."""
    if not s:
        return s
    # Replace bare BibTeX non-breaking spaces (~) with regular spaces, but
    # only when the tilde is NOT preceded by a backslash (which would make it
    # the LaTeX tilde-accent command, e.g. \~n → ñ).
    s = re.sub(r"(?<!\\)~", " ", s)
    # pylatexenc silently drops \ensuremath{...} content; unwrap it first so
    # that e.g. {\ensuremath{\Lambda}} becomes {\Lambda} and is rendered as Λ.
    s = re.sub(r"\\ensuremath\{", "{", s)
    try:
        s = _latex.latex_to_text(s)
    except Exception:
        pass
    # Strip any remaining { }
    s = s.replace("{", "").replace("}", "")
    return s.strip()


# ---------------------------------------------------------------------------
# Helper: abbreviate a first/middle name string
# ---------------------------------------------------------------------------

def _abbreviate(first_middle: str) -> str:
    """
    Turn "Gregory M." or "A. P." or "Wenlong" into "G. M." / "A. P." / "W."
    Each whitespace-separated token is reduced to its first character + ".".
    Tokens that are already a single letter followed by "." are left as-is.
    """
    tokens = first_middle.split()
    abbreviated = []
    for tok in tokens:
        # Already abbreviated (e.g. "M." or "A.")
        if re.fullmatch(r"[A-Za-z]\.", tok):
            abbreviated.append(tok)
        else:
            abbreviated.append(tok[0].upper() + ".")
    return " ".join(abbreviated)


# ---------------------------------------------------------------------------
# Author data structure
# ---------------------------------------------------------------------------

class Author:
    """Represents one parsed author."""

    def __init__(self, raw: str):
        self.is_group = False   # True for "Gaia Collaboration"-style tokens
        self.last = ""
        self.first_abbrev = "" # abbreviated first+middle
        self.bold = False
        self.display = ""      # final display string (without <b> tags)

        decoded = _decode_latex(raw.strip())

        if "," not in decoded:
            # Group name — display verbatim
            self.is_group = True
            self.display = decoded
            return

        last, first_middle = decoded.split(",", 1)
        self.last = last.strip()
        first_middle = first_middle.strip()
        self.first_abbrev = _abbreviate(first_middle) if first_middle else ""

        if self.first_abbrev:
            self.display = f"{self.last}, {self.first_abbrev}"
        else:
            self.display = self.last

        # Bold check: compare last name and first initial to each entry in
        # BOLD_AUTHORS, ignoring middle names.
        for bold_entry in BOLD_AUTHORS:
            parts = bold_entry.split()
            bold_first = parts[0]
            bold_last = " ".join(parts[1:])
            first_initial = self.first_abbrev[0] if self.first_abbrev else ""
            if (self.last.lower() == bold_last.lower()
                    and first_initial.lower() == bold_first[0].lower()):
                self.bold = True
                break


# ---------------------------------------------------------------------------
# Phase 3: author list shortening
# ---------------------------------------------------------------------------

def _shorten_authors(authors: list[Author]) -> list:
    """
    Return a mixed list of Author objects and "[N authors]" strings.
    Rules (applied only when len > 10):
      - Anchor indices = {0, 1, 2} ∪ {index of every bold author}
      - Consecutive runs of non-anchor authors:
          run >= 3  →  "[N authors]"
          run <  3  →  included verbatim
    """
    n = len(authors)
    if n <= 10:
        return list(authors)

    anchors = {0, 1, 2} | {i for i, a in enumerate(authors) if a.bold}

    result = []
    run = []   # buffer for consecutive non-anchor authors

    def flush_run():
        if len(run) >= 3:
            result.append(f"[{len(run)} authors]")
        else:
            result.extend(run)
        run.clear()

    for i, author in enumerate(authors):
        if i in anchors:
            flush_run()
            result.append(author)
        else:
            run.append(author)

    # Handle trailing run
    flush_run()

    return result


# ---------------------------------------------------------------------------
# Phase 4: render author list to HTML string
# ---------------------------------------------------------------------------

def _render_authors(items: list) -> str:
    """
    Build the final author HTML string from a mixed list of Author objects
    and "[N authors]" strings.

    Joining rules:
      - Items are joined with ", ".
      - If the LAST item is an Author (not a bracket string), the final
        separator becomes " & ".
    """
    if not items:
        return ""

    # Build per-item display strings
    parts = []
    for item in items:
        if isinstance(item, str):
            # "[N authors]" string — render in italics to match image style
            parts.append(f"<i>{html.escape(item)}</i>")
        else:
            text = html.escape(item.display)
            if item.bold:
                text = f"<b>{text}</b>"
            parts.append(text)

    if len(parts) == 1:
        return parts[0]

    last_is_author = isinstance(items[-1], Author)

    if last_is_author:
        return ", ".join(parts[:-1]) + " &amp; " + parts[-1]
    else:
        return ", ".join(parts)


# ---------------------------------------------------------------------------
# Phase 6: journal name resolution
# ---------------------------------------------------------------------------

def _resolve_journal(raw: str) -> str:
    """
    Expand ADS journal macros to full display names (already HTML-safe where
    needed). Returns empty string if raw is empty/None.
    """
    if not raw:
        return ""
    stripped = raw.strip()
    # Direct lookup (macro or known literal)
    if stripped in JOURNAL_MAP:
        return JOURNAL_MAP[stripped]
    # Case-insensitive fallback for literal strings
    for key, val in JOURNAL_MAP.items():
        if key.lower() == stripped.lower():
            return val
    # Last resort: decode any LaTeX and HTML-escape
    return html.escape(_decode_latex(stripped))


# ---------------------------------------------------------------------------
# Phase 5 + 7 + 8: render a single entry to an HTML <li>
# ---------------------------------------------------------------------------

_MONTH_NUM = {name.lower(): num for num, name in enumerate(month_abbr) if name}

def _render_entry(entry: dict) -> str:
    raw_authors = entry.get("author", "")
    title       = _decode_latex(entry.get("title", ""))
    journal_raw = entry.get("journal", "")
    year        = entry.get("year", "")
    doi         = entry.get("doi", "").strip()
    adsurl      = entry.get("adsurl", "").strip()

    # --- Authors ---
    author_tokens = [a.strip() for a in raw_authors.split(" and ") if a.strip()]
    authors = [Author(t) for t in author_tokens]
    items = _shorten_authors(authors)
    author_html = _render_authors(items)

    # --- Year / submitted label ---
    # For @INPROCEEDINGS (conference papers), fall back to booktitle when the
    # journal field is absent — these are published works, not submitted ones.
    entry_type = entry.get("ENTRYTYPE", "").lower()
    booktitle = entry.get("booktitle", "").strip()
    if not journal_raw.strip() and entry_type in ("inproceedings", "proceedings") and booktitle:
        journal_raw = booktitle  # use booktitle as the display journal
    is_submitted = not journal_raw.strip()
    if is_submitted:
        year_label = "(<i>submitted</i>)"
    else:
        year_label = f"({html.escape(year)})"
    # Re-read journal_raw in case it was updated above (already done in-place)

    # --- Title ---
    title_html = html.escape(title)

    # --- Journal ---
    journal_display = _resolve_journal(journal_raw)

    # --- DOI link ---
    if doi:
        link_href = f"https://doi.org/{doi}"
        link_text = f"DOI:{html.escape(doi)}"
    elif adsurl:
        link_href = html.escape(adsurl)
        link_text = "ADS"
    else:
        link_href = link_text = ""

    # --- Assemble ---
    # Format: Authors (year), "Title." <i>Journal</i>. DOI:xxx
    parts = [f'{author_html} {year_label}, &#8220;{title_html}.&#8221;']

    if journal_display:
        parts.append(f" <i>{journal_display}</i>.")

    if link_href:
        parts.append(f' <a href="{link_href}">{link_text}</a>')

    return "<li>" + "".join(parts) + "</li>"


# ---------------------------------------------------------------------------
# Sorting helper
# ---------------------------------------------------------------------------

def _sort_key(entry: dict):
    """Return a sort key for reverse-chronological ordering."""
    year = int(entry.get("year", 0) or 0)
    month_raw = entry.get("month", "jan").strip().lower()[:3]
    month = _MONTH_ORDER.get(month_raw, 1)
    return (year, month)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) < 2:
        print("Usage: ads_to_html.py input.bib [output.html]", file=sys.stderr)
        sys.exit(1)

    bib_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2]) if len(sys.argv) >= 3 else bib_path.with_suffix(".html")

    # --- Parse ---
    # Do NOT use convert_to_unicode: it corrupts ADS journal macros like \aap
    # (parsing \aa as å then appending p).  We decode LaTeX ourselves via
    # pylatexenc where needed, and resolve journal macros via our own table.
    parser = BibTexParser(common_strings=True)
    with bib_path.open(encoding="utf-8") as fh:
        db = bibtexparser.load(fh, parser=parser)

    entries = db.entries

    # --- Sort: reverse chronological ---
    entries.sort(key=_sort_key, reverse=True)

    # --- Render ---
    li_items = "\n  ".join(_render_entry(e) for e in entries)

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  body {{ font-family: Arial, sans-serif; font-size: 11pt; max-width: 750px; margin: 2em auto; }}
  ol {{ padding-left: 1.5em; }}
  li {{ margin-bottom: 0.6em; line-height: 1.4; }}
  a {{ color: #1a0dab; }}
</style>
</head>
<body>
<ol>
  {li_items}
</ol>
</body>
</html>
"""

    out_path.write_text(html_doc, encoding="utf-8")
    print(f"Written: {out_path}")


if __name__ == "__main__":
    main()
