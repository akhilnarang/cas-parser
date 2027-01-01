"""Tests for the bilingual (English/Hindi, optional-content) NSDL CAS layout.

From late 2026 NSDL prints every heading in ``ENGLISH`` and ``HINDI``
optional-content layers on top of an unlayered English copy. After the
extractor drops layered characters, the remaining payload differs from the
older layout in a few table/text shapes. These tests derive a bilingual-shaped
payload from the synthetic NSDL fixture (no real statement data) and assert the
parser still produces the same result:

- every table gains a phantom blank first column;
- account headers are split down one column, one line per row;
- holder lines carry a pre-masked PAN in brackets (``NAME [AAXXXXXX0A]``);
- the statement-period line exists only in the ENGLISH layer text;
- an MF transaction block follows the demat transactions.
"""

import copy
import json
import re
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from cas_parser.extractor import extract_raw_pdf, layer_text_from_spans
from cas_parser.page_objects import TraceSpan
from cas_parser.parsers.extractors.tables import (
    cell_candidates,
    drop_leading_blank_columns,
)
from cas_parser.parsers.nsdl_cas import NsdlCasParser

_FIXTURE = Path(__file__).parent / "fixtures" / "nsdl_sample.json"
_PERIOD_LINE_RE = re.compile(r"^Statement for the period from .*$", re.MULTILINE)
_PAN_SUFFIX_RE = re.compile(r"\s*\(PAN:[A-Z0-9]{10}\)")


def _split_header_table(table: list[list[str | None]]) -> list[list[str | None]]:
    """Split a one-row multi-line header table into one row per line."""
    if len(table) != 1 or not any(
        cell and "Demat Account\n" in cell for cell in table[0]
    ):
        return table
    columns = [(cell or "").split("\n") for cell in table[0]]
    height = max(len(lines) for lines in columns)
    return [
        [lines[i] if i < len(lines) else None for lines in columns]
        for i in range(height)
    ]


def _bilingualize(raw: dict[str, Any]) -> dict[str, Any]:
    """Reshape the synthetic fixture into the bilingual-layout payload shape."""
    out = copy.deepcopy(raw)
    for page in out["pages"]:
        text = page["text"]
        period = _PERIOD_LINE_RE.search(text)
        page["layer_text"] = {"ENGLISH": period.group(0)} if period else {}
        text = _PERIOD_LINE_RE.sub("", text)
        page["text"] = _PAN_SUFFIX_RE.sub(" [AAXXXXXX0A]", text)
        page["tables"] = [
            [[None, *row] for row in _split_header_table(table)]
            for table in page["tables"]
        ]
    # An MF transaction block after the last demat account's transactions.
    out["pages"][-1]["tables"] += [
        [[None, "", "Summary of Transactions"], [None, "MUTUAL FUND FOLIOS (F)", ""]],
        [
            [
                None,
                "Date",
                "Transaction Details",
                "Amount",
                "Stamp Duty",
                "NAV",
                "Price",
                "Units",
            ],
            [None, "10-Mar-2026", "IDCW Paid", "10.00", "0.00", "", "", "1.000"],
        ],
    ]
    return out


@pytest.fixture
def raw() -> dict[str, Any]:
    """Load the synthetic NSDL extractor payload."""
    return json.loads(_FIXTURE.read_text())


def test_bilingual_layout_parses_like_original(raw: dict[str, Any]) -> None:
    original = NsdlCasParser().parse(raw)
    bilingual = NsdlCasParser().parse(_bilingualize(raw))

    assert [a.source_ref for a in bilingual.accounts] == [
        a.source_ref for a in original.accounts
    ]
    assert [a.dp_name for a in bilingual.accounts] == [
        a.dp_name for a in original.accounts
    ]
    assert [len(a.holdings) for a in bilingual.accounts] == [
        len(a.holdings) for a in original.accounts
    ]
    assert len(bilingual.folios) == len(original.folios)
    # The MF block's IDCW row must not leak into the last demat account.
    assert len(bilingual.transactions) == len(original.transactions)
    assert bilingual.summary == original.summary

    assert bilingual.meta.investor_name == original.meta.investor_name
    assert bilingual.meta.pan is None  # pre-masked in this layout
    assert bilingual.meta.statement_period_start == original.meta.statement_period_start
    assert bilingual.meta.statement_period_end == original.meta.statement_period_end

    recon = bilingual.reconciliation
    assert recon is not None
    assert recon.portfolio_ok is True
    assert all(scope.ok for scope in recon.holdings)


def test_fund_table_and_headerless_balance_table_are_read(raw: dict[str, Any]) -> None:
    payload = _bilingualize(raw)
    header = ["ISIN", "ISIN Description", "No. of\nUnits", "NAV\nin `", "Value\nin `"]
    payload["pages"][2]["tables"].append(
        [
            [None, "Mutual Funds (M)", None, None, None, None],
            [None, *header],
            [None, "INF000C01EF8", "EXAMPLE LIQUID ETF", "25", "40.00", "1,000.00"],
            [None, "Sub Total", None, None, None, "1,000.00"],
        ]
    )
    # A continuation page: no column header, and a blank column after the ISIN.
    nil = "0.000\n0.000\n0.000"
    fund = ["INF000C01EF8", "", "EXAMPLE FUND", "3.500\n1.500\n0.000", nil]
    sgb = ["IN0000000011", "", "GOI#2.50% SGB\nSERIES 1", "2.000\n2.000\n0.000", nil]
    payload["pages"][3]["tables"].append(
        [
            [*fund, "2.000\n0.000\n0.000", "100.00", "350.00"],
            [*sgb, nil, "6,000.00", "12,000.00"],
        ]
    )

    before = NsdlCasParser().parse(_bilingualize(raw)).accounts
    after = NsdlCasParser().parse(payload).accounts
    added = [
        [
            (h.isin, h.asset_class, h.name, *map(str, (h.quantity, h.price, h.value)))
            for h in new.holdings[len(old.holdings) :]
        ]
        for old, new in zip(before, after, strict=True)
    ]
    assert added == [
        [
            ("INF000C01EF8", "etf", "EXAMPLE LIQUID ETF", "25", "40.00", "1000.00"),
        ],
        [
            (
                "INF000C01EF8",
                "mutual_fund",
                "EXAMPLE FUND",
                "3.500",
                "100.00",
                "350.00",
            ),
            (
                "IN0000000011",
                "sgb",
                "GOI#2.50% SGB SERIES 1",
                "2.000",
                "6000.00",
                "12000.00",
            ),
        ],
        [],
    ]


def test_drop_leading_blank_columns() -> None:
    table = [[None, "A", "", "C"], ["  ", "1", None, "3"]]
    # Only the leading blank column goes; the interior blank column stays.
    assert drop_leading_blank_columns(table) == [["A", "", "C"], ["1", None, "3"]]
    unchanged = [["A", None], ["1", None]]
    assert drop_leading_blank_columns(unchanged) is unchanged
    assert drop_leading_blank_columns([[None, ""], [None]]) == [[], []]


def test_cell_candidates_join_columns() -> None:
    table = [
        [None, "NSDL Demat Account", "ACCOUNT HOLDER"],
        [None, "EXAMPLE DP", "HOLDER ONE"],
        [None, "DP ID : IN300000 Client ID: 10000001", None],
    ]
    candidates = cell_candidates(table)
    assert "NSDL Demat Account" in candidates
    assert (
        "NSDL Demat Account\nEXAMPLE DP\nDP ID : IN300000 Client ID: 10000001"
        in candidates
    )


def test_layers_and_annotations_keep_text_and_tables_clean(tmp_path: Path) -> None:
    form = pymupdf.open()
    form.new_page().insert_text((52, 62), "FORM COPY")

    document = pymupdf.open()
    page = document.new_page()
    layer = document.add_ocg("ENGLISH")
    hidden = document.add_ocg("HINDI", on=False)
    page.insert_text((50, 30), "Holdings")
    page.insert_text((52, 30), "LAYER COPY", oc=layer)
    # Borders come as lines and as thin filled rectangles.
    for y in (50, 70, 90):
        page.draw_line((50, y), (250, y))
    # The hidden layer holds the stroke that joins the two parts of the left border.
    strokes = {50: 0, 52.2: hidden, 54.4: 0, 150: 0, 154.4: 0, 250: 0}
    for x, oc in strokes.items():
        page.draw_rect((x, 50, x + 0.5, 90), color=None, fill=(0, 0, 0), oc=oc)
    # pdfplumber reads a slanted line as vertical, so the first one joins the middle
    # border. NSDL draws several of them in one path.
    shape = page.new_shape()
    shape.draw_line((152.2, 120), (170, 140))
    shape.draw_line((180, 120), (190, 140))
    shape.finish()
    shape.commit()
    for point, text in {
        (60, 62): "ISIN",
        (160, 62): "Value",
        (60, 82): "INF000000001",
        (160, 82): "1,000.00",
    }.items():
        page.insert_text(point, text, fontsize=8)
    page.show_pdf_page(page.rect, form, 0, oc=layer)
    page.add_freetext_annot((50, 200, 200, 230), "Signature valid")
    path = tmp_path / "layers.pdf"
    document.save(path)

    [extracted] = extract_raw_pdf(path, None)["pages"]

    assert extracted["text"] == "Holdings\nISIN Value\nINF000000001 1,000.00"
    assert extracted["tables"] == [[["ISIN", "Value"], ["INF000000001", "1,000.00"]]]
    assert extracted["layer_text"] == {"ENGLISH": "LAYER COPY\nFORM COPY"}


def test_layer_text_from_spans() -> None:
    def span(text: str, layer: str, top: float) -> TraceSpan:
        return {
            "layer": layer,
            "dir": (1.0, 0.0),
            "bbox": (0.0, top, 10.0, top + 8),
            "chars": [(ord(ch), 0, (0.0, 0.0), (0.0, 0.0, 0.0, 0.0)) for ch in text],
        }

    spans = [
        span("Unlayered", "", 10),
        span("Statement for the period from", "ENGLISH", 20),
        span("01-Mar-2026 to 31-Mar-2026", "ENGLISH", 20.5),
        span("Next line", "ENGLISH", 40),
        span("Hindi", "HINDI", 20),
    ]
    assert layer_text_from_spans(spans) == {
        "ENGLISH": "Statement for the period from 01-Mar-2026 to 31-Mar-2026\n"
        "Next line",
        "HINDI": "Hindi",
    }
