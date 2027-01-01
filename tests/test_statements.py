"""Parser tests on made-up statements. ``*_expected.json`` is the full output."""

import copy
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cas_parser.models import CasSummary, DematAccount, DematHolding
from cas_parser.parsers.factory import get_parser_for
from cas_parser.parsers.reconciliation import build_reconciliation
from cas_parser.parsers.sections.transactions import parse_transactions

_PERIOD_LINE_RE = re.compile(r"^Statement for the period from .*$", re.MULTILINE)
_PAN_SUFFIX_RE = re.compile(r"\s*\(PAN:[A-Z0-9]{10}\)")


def load(name: str) -> dict[str, Any]:
    """Load a JSON file from ``fixtures/``."""
    path = Path(__file__).parent / "fixtures" / f"{name}.json"
    return json.loads(path.read_text())


def parse(raw: dict[str, Any]) -> dict[str, Any]:
    """Detect the source, parse the payload and return the JSON output."""
    return get_parser_for(raw).parse(raw).model_dump(mode="json")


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


@pytest.mark.parametrize("source", ["cdsl", "nsdl"])
def test_sample_statement(source: str) -> None:
    assert parse(load(f"{source}_sample")) == load(f"{source}_expected")


def test_bilingual_layout_parses_like_the_older_one() -> None:
    result = load("nsdl_expected")
    result["meta"]["pan"] = None  # pre-masked in this layout

    assert parse(_bilingualize(load("nsdl_sample"))) == result


def test_fund_table_and_headerless_balance_table_are_read() -> None:
    raw = _bilingualize(load("nsdl_sample"))
    header = ["ISIN", "ISIN Description", "No. of\nUnits", "NAV\nin `", "Value\nin `"]
    fund = ["INF000C01EF8", "EXAMPLE LIQUID ETF", "25", "40.00", "1,000.00"]
    raw["pages"][2]["tables"].append([[None, *header], [None, *fund]])
    # A continuation page: no column header, and a blank column after the ISIN.
    balances = ["3.500\n1.500\n0.000", "0.000\n0.000\n0.000", "2.000\n0.000\n0.000"]
    raw["pages"][3]["tables"].append(
        [
            ["INF000C01EF8", "", "EXAMPLE\nFUND", *balances, "100.00", "350.00"],
            ["IN0000000011", "", "GOI SGB 2030", *balances, "6,000.00", "21,000.00"],
        ]
    )

    nsdl, cdsl, _ = parse(raw)["accounts"]

    fields = ("asset_class", "name", "quantity", "price", "value")
    added = [nsdl["holdings"][-1], *cdsl["holdings"][-2:]]
    assert [[holding[key] for key in fields] for holding in added] == [
        ["etf", "EXAMPLE LIQUID ETF", "25", "40.00", "1000.00"],
        ["mutual_fund", "EXAMPLE FUND", "3.500", "100.00", "350.00"],
        ["sgb", "GOI SGB 2030", "3.500", "6000.00", "21000.00"],
    ]


def test_transactions_of_two_accounts_on_one_page() -> None:
    _, _, _, first, _, second, _ = load("cdsl_sample")["pages"]
    page = {
        "text": f"{first['text']}INE000A01012 10.000\n{second['text']}INE000C01034 20.000\n",
        "tables": [first["tables"][0], second["tables"][0]],
    }

    transactions = parse_transactions([page])

    assert [(txn.source_ref, txn.isin) for txn in transactions] == [
        ("12345678/11111111", "INE000A01012"),
        *[("12345678/22222222", "INE000C01034")] * 3,
    ]


def test_transaction_signs_with_a_spacer_column() -> None:
    raw = load("nsdl_sample")
    table = raw["pages"][6]["tables"][1]
    table[1].insert(2, "")
    table.append(["12-Mar-2026", "PAYOUT-CR CM M1 789", "", "7.000", "", "17.000"])

    transactions = parse(raw)["transactions"]

    assert [txn["quantity"] for txn in transactions[-2:]] == ["-5.000", "7.000"]


@pytest.mark.parametrize(
    ("values", "reported", "grand_total", "warnings"),
    [
        # The two errors cancel out, so the grand total alone looks right.
        (["300"], ["350", "250"], "600", ["0' off by 50", "1' off by -50"]),
        # The known values match the total, but one value is missing.
        (["300", None], ["300"], "300", ["no parsed value"]),
        (["300"], ["300"], "999", ["off by 699"]),
        (["300"], ["300"], None, ["no portfolio grand_total"]),
    ],
    ids=["offsetting-errors", "missing-value", "wrong-grand-total", "no-grand-total"],
)
def test_portfolio_is_not_ok(
    values: list[str | None],
    reported: list[str],
    grand_total: str | None,
    warnings: list[str],
) -> None:
    accounts = [
        DematAccount(
            depository="NSDL",
            dp_id="IN300000",
            client_id=str(number),
            holdings=[
                DematHolding(
                    name="A", quantity=Decimal(1), value=value and Decimal(value)
                )
                for value in values
            ],
            total_value=Decimal(total),
        )
        for number, total in enumerate(reported)
    ]
    summary = CasSummary(grand_total=grand_total and Decimal(grand_total))

    result = build_reconciliation(accounts, [], summary)

    assert result.portfolio_ok is False
    for warning in warnings:
        assert any(warning in text for text in result.warnings)
