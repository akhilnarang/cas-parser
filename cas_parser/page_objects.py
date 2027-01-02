"""Page objects for pdfplumber, read with PyMuPDF.

pdfplumber finds words and tables from the characters and lines on a page. It
normally gets them from pdfminer, which takes most of the extraction time. PyMuPDF
reads them much faster and knows the layer of each character. This module converts
them, so that pdfplumber's text and table code stays in use.
"""

from collections.abc import Iterable, Iterator
from itertools import pairwise
from typing import Any, TypedDict

import pymupdf
from pdfplumber.page import Page

type Point = tuple[float, float]
type Rect = tuple[float, float, float, float]


class TraceSpan(TypedDict):
    """The fields of a PyMuPDF ``page.get_texttrace()`` span that we read.

    The real span carries more keys (font, color, ...). ``chars`` holds
    ``(unicode, glyph, origin, bbox)`` tuples.
    """

    layer: str  # optional-content layer name; "" for unlayered content
    dir: Point
    bbox: Rect
    chars: list[tuple[int, int, Point, Rect]]


def trace_pages(
    document: pymupdf.Document,
) -> Iterator[tuple[list[TraceSpan], list[dict[str, Any]]]]:
    """Read the text and drawings of every page, with every layer shown.

    Annotations are left out. A signature stamp, for example, is not part of the
    statement. The borders of one table can be spread over several layers.

    Args:
        document: The document. It is changed in memory, so open it only for
            this call.

    Yields:
        ``page.get_texttrace()`` and ``page.get_cdrawings()`` output of each page.
    """
    document.xref_set_key(document.pdf_catalog(), "OCProperties", "null")
    for number in range(document.page_count):
        document.xref_set_key(document.page_xref(number), "Annots", "null")
    for page in document:
        yield page.get_texttrace(), page.get_cdrawings()


def _box(x0: float, top: float, x1: float, bottom: float) -> dict[str, float]:
    """Return the position keys that pdfplumber expects on an object."""
    return {
        "x0": x0,
        "x1": x1,
        "top": top,
        "bottom": bottom,
        "width": x1 - x0,
        "height": bottom - top,
    }


def _subpaths(items: Iterable[tuple[Any, ...]]) -> Iterator[list[tuple[Point, Point]]]:
    """Split a PyMuPDF drawing into connected runs of sides.

    Args:
        items: Lines (``l``), rectangles (``re``), quads (``qu``) and curves (``c``).

    Yields:
        The start and end point of each side. A curve gives its two end points.
    """
    run: list[tuple[Point, Point]] = []
    for item in items:
        match item:
            case ("l", start, end, *_) | ("c", start, _, _, end):
                sides = [(start, end)]
            case ("re", (x0, y0, x1, y1), *_):
                corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                sides = list(pairwise([*corners, corners[0]]))
            case ("qu", (upper_left, upper_right, lower_left, lower_right)):
                corners = [upper_left, upper_right, lower_right, lower_left]
                sides = list(pairwise([*corners, corners[0]]))
            case _:
                continue
        if run and run[-1][1] != sides[0][0]:
            yield run
            run = []
        run += sides
    if run:
        yield run


def border_lines(drawings: Iterable[dict[str, Any]]) -> Iterator[dict[str, float]]:
    """Convert the lines that pdfplumber uses to find tables.

    These are all horizontal and vertical sides, in any layer. A slanted line is
    kept when it stands alone: pdfplumber reads it as vertical, and it can join two
    borders that are close together. Without it a table can gain a column. One
    drawing can hold several of these lines.

    Args:
        drawings: ``page.get_cdrawings()`` output.

    Yields:
        pdfplumber ``line`` objects.
    """
    for drawing in drawings:
        for run in _subpaths(drawing.get("items", ())):
            # A closed line comes back over itself.
            alone = len({frozenset(side) for side in run}) == 1
            for (ax, ay), (bx, by) in run[:1] if alone else run:
                if alone or ax == bx or ay == by:
                    yield _box(min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))


def use_trace(
    page: Page, spans: Iterable[TraceSpan], drawings: Iterable[dict[str, Any]]
) -> None:
    """Give a pdfplumber page its objects from PyMuPDF, so pdfminer does not run.

    Bilingual NSDL statements (from late 2026) draw each heading three times: a
    plain, unlayered English copy (in the legacy wording) plus copies inside
    ``ENGLISH`` and ``HINDI`` layers. The copies overlap, so together they extract
    as interleaved text. Only the unlayered characters are kept.

    Args:
        page: The page, opened with pdfplumber.
        spans: ``page.get_texttrace()`` output of the same page.
        drawings: ``page.get_cdrawings()`` output of the same page.
    """
    chars = [
        {
            "text": chr(code),
            "upright": span["dir"][0] > 0 and span["dir"][1] == 0,
            "doctop": page.initial_doctop + box[1],
            **_box(*box),
        }
        for span in spans
        if not span["layer"]
        for code, _glyph, _origin, box in span["chars"]
    ]
    page._objects = {"char": chars, "line": list(border_lines(drawings))}


__all__ = ["TraceSpan", "border_lines", "trace_pages", "use_trace"]
