"""Helpers for working with pdfplumber-extracted tables."""


def clean_cell(cell: str | None) -> str:
    """Normalize a raw table cell: None -> "", collapse newlines, trim."""
    if cell is None:
        return ""
    return " ".join(cell.split())


def normalize_table(rows: list[list[str | None]]) -> list[list[str]]:
    """Clean every cell in a pdfplumber table.

    Args:
        rows: Raw table rows (cells may be None or contain embedded newlines).

    Returns:
        Rows with each cell cleaned via `clean_cell`.
    """
    return [[clean_cell(cell) for cell in row] for row in rows]


def drop_leading_blank_columns(
    rows: list[list[str | None]],
) -> list[list[str | None]]:
    """Remove leading columns whose every cell is None or whitespace-only.

    Some layouts (the bilingual NSDL CAS) emit a phantom first column that is
    blank in every row, shifting real columns right by one. Only *leading* blank
    columns are removed: an interior column can legitimately be blank throughout
    a header-less continuation table (e.g. no credits on that page), and dropping
    it would shift the remaining columns into the wrong positions. Ragged rows are
    tolerated: a missing cell counts as blank.

    Args:
        rows: Raw table rows.

    Returns:
        The rows without their leading all-blank columns (cells otherwise
        untouched). An entirely blank table comes back with empty rows.
    """
    width = max((len(row) for row in rows), default=0)
    skip = 0
    while skip < width and not any(
        skip < len(row) and clean_cell(row[skip]) for row in rows
    ):
        skip += 1
    if skip == 0:
        return rows
    return [row[skip:] for row in rows]


def cell_candidates(rows: list[list[str | None]]) -> list[str]:
    """Return every non-empty cell plus each column's cells joined by newlines.

    Multi-line headers are printed in one cell by some layouts and split down
    one column (one line per row) by others — e.g. the NSDL account header
    ``NSDL Demat Account / <DP NAME> / DP ID: ... Client ID: ...``. Matching a
    pattern against these candidates handles both shapes.

    Args:
        rows: Raw table rows.

    Returns:
        Non-empty cells in row order, then the newline-joined non-empty cells of
        each column that has more than one.
    """
    candidates = [cell for row in rows for cell in row if cell]
    width = max((len(row) for row in rows), default=0)
    for col in range(width):
        column = (row[col] for row in rows if col < len(row))
        parts = [cell.strip() for cell in column if cell]
        if len(parts) > 1:
            candidates.append("\n".join(parts))
    return candidates


__all__ = [
    "cell_candidates",
    "clean_cell",
    "drop_leading_blank_columns",
    "normalize_table",
]
