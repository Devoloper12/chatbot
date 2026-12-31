"""
=============================================================================
Plain-Text & Table Formatter for Terminal Output
=============================================================================
Converts raw Markdown responses (tables, headings, bold/code markers, and
non-ASCII spacing) into clean, readable, plain-text terminal output without
colors, Rich panels, or extra dependencies.
=============================================================================
"""

import re
import shutil
import textwrap
from typing import List, Optional, Tuple


# Unicode characters frequently emitted by LLMs that render poorly in plain terminals
_UNICODE_REPLACEMENTS = {
    "\u202f": " ",   # narrow no-break space
    "\u00a0": " ",   # non-breaking space
    "\u200b": "",    # zero-width space
    "\u2011": "-",   # non-breaking hyphen
    "\u2012": "-",   # figure dash
    "\u2013": "-",   # en dash
    "\u2014": " - ", # em dash
    "\u2018": "'",   # left single quote
    "\u2019": "'",   # right single quote
    "\u201c": '"',   # left double quote
    "\u201d": '"',   # right double quote
    "\u2026": "...", # ellipsis
}


def normalize_unicode(text: str) -> str:
    """Replaces non-ASCII punctuation/whitespace with clean ASCII equivalents."""
    for src, dst in _UNICODE_REPLACEMENTS.items():
        text = text.replace(src, dst)
    return text


_LATEX_SYMBOLS = {
    r"\pm": "±",
    r"\mp": "∓",
    r"\times": "×",
    r"\div": "÷",
    r"\cdot": "·",
    r"\leq": "≤",
    r"\le": "≤",
    r"\geq": "≥",
    r"\ge": "≥",
    r"\neq": "≠",
    r"\ne": "≠",
    r"\approx": "≈",
    r"\equiv": "≡",
    r"\infty": "∞",
    r"\to": "->",
    r"\rightarrow": "->",
    r"\Rightarrow": "=>",
    r"\pi": "π",
    r"\theta": "θ",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\Delta": "Δ",
    r"\lambda": "λ",
    r"\sigma": "σ",
    r"\mu": "μ",
    r"\sum": "∑",
    r"\int": "∫",
    r"\sin": "sin",
    r"\cos": "cos",
    r"\tan": "tan",
    r"\log": "log",
    r"\ln": "ln",
    r"\left": "",
    r"\right": "",
    r"\quad": " ",
    r"\qquad": "  ",
    r"\,": " ",
    r"\;": " ",
    r"\!": "",
}


def _format_latex_math(text: str) -> str:
    """Converts common LaTeX math syntax into clean plain-text equations."""
    # Remove standalone display/inline math delimiter lines and markers
    text = re.sub(r"\\\[\s*\n?", "", text)
    text = re.sub(r"\n?\s*\\\]", "", text)
    text = re.sub(r"\\\(\s*", "", text)
    text = re.sub(r"\s*\\\)", "", text)
    text = re.sub(r"\$\$\s*\n?", "", text)

    # Unwrap \text{...}, \mathrm{...}, \mathbf{...} first so inner braces don't block \frac
    text = re.sub(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}", r"\1", text)

    # Convert \sqrt{expr} -> √(expr) or √expr BEFORE \frac so nested \frac{...\sqrt{D}}{2a} resolves
    def _repl_sqrt(m: re.Match) -> str:
        inner = m.group(1).strip()
        if re.fullmatch(r"[A-Za-z0-9]+", inner):
            return f"√{inner}"
        return f"√({inner})"

    for _ in range(3):
        new_text = re.sub(r"\\sqrt\{([^{}]*)\}", _repl_sqrt, text)
        if new_text == text:
            break
        text = new_text

    # Convert \frac{num}{den} (and \dfrac/\tfrac), supporting nested expressions
    frac_pattern = re.compile(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}")
    for _ in range(4):
        def _repl_frac(m: re.Match) -> str:
            num = m.group(1).strip()
            den = m.group(2).strip()
            # Wrap multi-term expressions in parentheses for readability
            if re.search(r"[+\-\s±]", num) and not (num.startswith("(") and num.endswith(")")):
                num = f"({num})"
            if re.search(r"[+\-\s±]", den) and not (den.startswith("(") and den.endswith(")")):
                den = f"({den})"
            return f"{num} / {den}" if (len(num) > 2 or len(den) > 2) else f"{num}/{den}"

        new_text = frac_pattern.sub(_repl_frac, text)
        if new_text == text:
            break
        text = new_text

    # Replace common LaTeX commands/symbols (longest keys first)
    for cmd in sorted(_LATEX_SYMBOLS, key=len, reverse=True):
        val = _LATEX_SYMBOLS[cmd]
        if cmd[-1].isalpha():
            text = re.sub(re.escape(cmd) + r"(?![A-Za-z])", val, text)
        else:
            text = text.replace(cmd, val)

    # Normalize extra spaces introduced by removed LaTeX markers
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text


def strip_inline_markdown(text: str) -> str:
    """Removes inline Markdown syntax (**bold**, *italic*, `code`) in prose."""
    # Bold: **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    # Italic: *text* (only when not preceded/followed by spaces like multiplication)
    text = re.sub(r"(?<!\S)\*(?!\s)(.+?)(?<!\s)\*(?!\S)", r"\1", text)
    # Inline code: `text`
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text


def _is_table_separator(line: str) -> bool:
    """Checks whether a line is a Markdown table header separator (e.g. |---|---|)."""
    stripped = line.strip()
    if "|" not in stripped:
        return False
    inner = stripped.strip("|").strip()
    if not inner:
        return False
    cells = [c.strip() for c in inner.split("|")]
    return all(bool(re.fullmatch(r":?-{2,}:?", c)) for c in cells)


def _parse_table_row(line: str) -> List[str]:
    """Splits a Markdown table row into stripped cell strings."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [strip_inline_markdown(cell.strip()) for cell in stripped.split("|")]


def _parse_alignments(sep_line: str, num_cols: int) -> List[str]:
    """Extracts column alignments ('left', 'center', 'right') from separator row."""
    raw = _parse_table_row(sep_line)
    aligns: List[str] = []
    for i in range(num_cols):
        token = raw[i] if i < len(raw) else "---"
        if token.startswith(":") and token.endswith(":"):
            aligns.append("center")
        elif token.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _align_text(text: str, width: int, align: str) -> str:
    """Pads text to the given width according to column alignment."""
    if align == "right":
        return text.rjust(width)
    if align == "center":
        return text.center(width)
    return text.ljust(width)


def render_ascii_table(rows: List[List[str]], alignments: Optional[List[str]] = None) -> str:
    """Renders a 2D list of rows into a neatly aligned, terminal-width-aware ASCII table."""
    if not rows:
        return ""

    num_cols = max(len(r) for r in rows)
    # Convert HTML <br> tags in table cells into real line breaks
    normalized_rows = [
        [re.sub(r"<br\s*/?>", "\n", cell, flags=re.IGNORECASE) for cell in r]
        + [""] * (num_cols - len(r))
        for r in rows
    ]

    if not alignments or len(alignments) < num_cols:
        alignments = (alignments or []) + ["left"] * (num_cols - len(alignments or []))

    # Determine available terminal width (bounded to sensible plain-text reading range)
    try:
        term_width = shutil.get_terminal_size((88, 24)).columns
    except Exception:
        term_width = 88
    max_table_width = max(54, min(term_width - 2, 108))

    # Border overhead per row: "| " + " | "*(n-1) + " |" = 3*n + 1 chars
    overhead = 3 * num_cols + 1
    available_content_width = max(num_cols * 6, max_table_width - overhead)

    # Natural max width of each column (measuring longest individual line per cell)
    col_widths = [
        max(
            (len(sub) for row in normalized_rows for sub in row[c].split("\n")),
            default=1,
        )
        for c in range(num_cols)
    ]
    col_widths = [max(w, 3) for w in col_widths]

    # Shrink widest columns proportionally if the table exceeds terminal width
    while sum(col_widths) > available_content_width:
        widest_idx = max(range(num_cols), key=lambda c: col_widths[c])
        if col_widths[widest_idx] <= 8:
            break
        col_widths[widest_idx] -= 1

    border = "+" + "+".join("-" * (w + 2) for w in col_widths) + "+"

    out_lines: List[str] = [border]
    for row_idx, row in enumerate(normalized_rows):
        wrapped_cells = []
        for c in range(num_cols):
            cell_text = row[c]
            lines: List[str] = []
            for segment in cell_text.split("\n"):
                seg_lines = textwrap.wrap(segment, width=col_widths[c]) if segment.strip() else [""]
                lines.extend(seg_lines or [""])
            wrapped_cells.append(lines or [""])

        row_height = max(len(wc) for wc in wrapped_cells)
        for line_i in range(row_height):
            parts = []
            for c in range(num_cols):
                val = wrapped_cells[c][line_i] if line_i < len(wrapped_cells[c]) else ""
                parts.append(_align_text(val, col_widths[c], alignments[c]))
            out_lines.append("| " + " | ".join(parts) + " |")

        # Add separator line after header row and after the final row
        if row_idx == 0 or row_idx == len(normalized_rows) - 1:
            out_lines.append(border)

    return "\n".join(out_lines)


def _format_prose_block(block: str) -> str:
    """Formats non-code Markdown text (LaTeX math, tables, headings, lists, inline styles)."""
    block = _format_latex_math(block)
    lines = block.splitlines()
    result: List[str] = []
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Detect Markdown table: current line has pipes and next line is separator
        if (
            "|" in stripped
            and i + 1 < len(lines)
            and _is_table_separator(lines[i + 1])
        ):
            header = _parse_table_row(lines[i])
            aligns = _parse_alignments(lines[i + 1], len(header))
            table_rows = [header]
            j = i + 2
            while j < len(lines):
                row_stripped = lines[j].strip()
                if "|" not in row_stripped or not row_stripped:
                    break
                table_rows.append(_parse_table_row(lines[j]))
                j += 1

            # Ensure blank line separation around table
            if result and result[-1] != "":
                result.append("")
            result.append(render_ascii_table(table_rows, aligns))
            result.append("")
            i = j
            continue

        # Remove standalone Markdown horizontal rules (---, ***, ___)
        if re.fullmatch(r"[-*_]{3,}", stripped):
            if result and result[-1] != "":
                result.append("")
            i += 1
            continue

        # Clean Markdown headings: ### Title -> Title:
        heading_match = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if heading_match:
            title = strip_inline_markdown(heading_match.group(1)).strip()
            if title and not title.endswith(":"):
                title = f"{title}:"
            result.append(title)
            i += 1
            continue

        # Normalize unordered bullet '* ' -> '- '
        if re.match(r"^\s*\*\s+", line):
            line = re.sub(r"^(\s*)\*\s+", r"\1- ", line)

        result.append(strip_inline_markdown(line))
        i += 1

    return "\n".join(result)


def format_response(text: str) -> str:
    """
    Formats an AI response for clean plain-text terminal display:
    - Converts Markdown tables into aligned ASCII tables
    - Preserves fenced code blocks without stray ``` markers or altered syntax
    - Strips ugly inline Markdown (**bold**, ### headings) in prose
    - Normalizes Unicode spaces/dashes for Windows/Linux/macOS compatibility
    """
    if not text:
        return ""

    text = normalize_unicode(text.replace("\r\n", "\n"))

    # Split into prose vs fenced code blocks (```lang\n...\n```)
    fence_pattern = re.compile(r"```[a-zA-Z0-9_+\- ]*\n(.*?)```", re.DOTALL)

    output_parts: List[str] = []
    last_end = 0

    for match in fence_pattern.finditer(text):
        prose = text[last_end:match.start()]
        if prose.strip():
            output_parts.append(_format_prose_block(prose))

        code_body = match.group(1).strip("\n")
        if code_body:
            output_parts.append(code_body)

        last_end = match.end()

    tail = text[last_end:]
    if tail.strip():
        output_parts.append(_format_prose_block(tail))

    formatted = "\n\n".join(part.strip("\n") for part in output_parts if part.strip())
    # Collapse 3+ consecutive newlines to 2
    formatted = re.sub(r"\n{3,}", "\n\n", formatted)
    return formatted.strip()
