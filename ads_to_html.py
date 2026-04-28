#!/usr/bin/env python3
"""
ads_to_html.py  —  Convert a NASA ADS BibTeX export to a formatted HTML
                   citation list.

Usage:
    python ads_to_html.py [--bold 'First Last'] INPUT.bib [OUTPUT.html]

If OUTPUT.html is omitted the file is written alongside the input with a
.html extension.  Use --bold (repeatable) to specify which author names
should be rendered in bold; defaults to Gregory Green, Xiangyu Zhang,
Taavet Kalda, and Soumavo Ghosh.
"""

import argparse
import html
import re
from calendar import month_abbr
from pathlib import Path

import bibtexparser
from bibtexparser.bparser import BibTexParser
from pylatexenc.latex2text import LatexNodes2Text

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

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
        # Already abbreviated single letter (e.g. "M." or "A.")
        if re.fullmatch(r"[A-Za-z]\.", tok):
            abbreviated.append(tok)
        elif "-" in tok:
            # Hyphenated given name, e.g. "Hans-Walter" → "H.-W."
            parts = tok.split("-")
            abbreviated.append("-".join(
                p[0].upper() + "." if not re.fullmatch(r"[A-Za-z]\.", p) else p
                for p in parts if p
            ))
        else:
            abbreviated.append(tok[0].upper() + ".")
    return " ".join(abbreviated)


# ---------------------------------------------------------------------------
# Title rendering with superscript support
# ---------------------------------------------------------------------------

# Sentinel that survives pylatexenc processing (plain ASCII, no LaTeX meaning)
_SUP_OPEN  = "\x00SUPOPEN\x00"
_SUP_CLOSE = "\x00SUPCLOSE\x00"

# Matches $^{content}$ or $^c$ (single-char un-braced) from inline math
_RE_MATH_SUP   = re.compile(r"\$\^\{([^}]*)\}\$|\$\^([^$\s])\$")
# Matches ^{content} outside dollar signs (rare in ADS but possible)
_RE_BARE_SUP   = re.compile(r"(?<!\\)\^\{([^}]*)\}")


def _render_title(raw: str) -> str:
    """Decode LaTeX in a title string and return an HTML-safe string.
    Superscripts encoded as $^{...}$ or ^{...} are converted to <sup>.</sup>.
    """
    if not raw:
        return ""
    s = raw
    # Replace superscript patterns with sentinels before LaTeX decoding so
    # that pylatexenc doesn't mangle the caret.
    def _math_sup_repl(m):
        content = m.group(1) if m.group(1) is not None else m.group(2)
        return _SUP_OPEN + content + _SUP_CLOSE
    s = _RE_MATH_SUP.sub(_math_sup_repl, s)
    s = _RE_BARE_SUP.sub(lambda m: _SUP_OPEN + m.group(1) + _SUP_CLOSE, s)
    # Decode remaining LaTeX
    s = _decode_latex(s)
    # HTML-escape the whole string (sentinels are plain ASCII, safe to escape)
    s = html.escape(s)
    # Restore superscript tags (sentinels contain no HTML-special chars)
    s = s.replace(_SUP_OPEN, "<sup>").replace(_SUP_CLOSE, "</sup>")
    return s


# ---------------------------------------------------------------------------
# Author data structure
# ---------------------------------------------------------------------------

class Author:
    """Represents one parsed author."""

    def __init__(self, raw: str, bold_authors: list):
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
            self.display = f"{self.first_abbrev} {self.last}"
        else:
            self.display = self.last

        # Bold check: compare last name and first initial, ignoring middle names.
        for bold_entry in bold_authors:
            parts = bold_entry.split()
            if len(parts) < 2:
                continue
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

def _render_entry(entry: dict, bold_authors: list) -> str:
    raw_authors = entry.get("author", "")
    journal_raw = entry.get("journal", "")
    year        = entry.get("year", "")
    doi         = entry.get("doi", "").strip()
    adsurl      = entry.get("adsurl", "").strip()

    # --- Authors ---
    author_tokens = [a.strip() for a in raw_authors.split(" and ") if a.strip()]
    authors = [Author(t, bold_authors) for t in author_tokens]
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
    # --- Title ---
    title_html = _render_title(entry.get("title", ""))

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
    parser = argparse.ArgumentParser(
        description="Convert a NASA ADS BibTeX export to a formatted HTML citation list."
    )
    parser.add_argument(
        "input_bib",
        metavar="INPUT.bib",
        type=Path,
        help="BibTeX file exported from NASA ADS",
    )
    parser.add_argument(
        "output_html",
        metavar="OUTPUT.html",
        type=Path,
        nargs="?",
        default=None,
        help="Output HTML file (default: same name as input with .html extension)",
    )
    parser.add_argument(
        "--bold",
        metavar="'First Last'",
        action="append",
        dest="bold_authors",
        default=None,
        help=(
            "Author to render in bold (can be repeated). "
            "Format: 'FirstName LastName' — middle names are ignored."
        ),
    )
    args = parser.parse_args()

    bib_path = args.input_bib
    out_path = args.output_html if args.output_html is not None else bib_path.with_suffix(".html")
    bold_authors = args.bold_authors if args.bold_authors is not None else []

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
    li_items = "\n  ".join(_render_entry(e, bold_authors) for e in entries)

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
