"""Tests for wb-ozon-sverka-starter."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest

from wb_ozon_sverka import (
    detect_marketplace,
    export_report_csv,
    export_report_markdown,
    reconcile_file,
    render_markdown,
)
from wb_ozon_sverka.cli import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_marketplace_auto_detection() -> None:
    assert detect_marketplace(["Srid", "К перечислению Продавцу за реализованный Товар", "Штрафы"]) == "wb"
    assert detect_marketplace(["posting_number", "operation_type", "sale_amount", "logistics"]) == "ozon"


def test_wb_weekly_reconciliation_and_anomalies(tmp_path: Path) -> None:
    sample = REPO_ROOT / "examples" / "wb_weekly_sample.csv"
    report = reconcile_file(sample, bank_payout="5100.00")

    assert report.marketplace == "wb"
    assert report.rows_count == 11
    assert report.sales_rub == Decimal("12600.00")
    assert report.returns_rub == Decimal("2100.00")
    assert report.delivery_rub == Decimal("680.00")
    assert report.storage_rub == Decimal("420.50")
    assert report.acceptance_rub == Decimal("190.00")
    assert report.penalties_rub == Decimal("2500.00")
    assert report.deductions_rub == Decimal("1200.00")
    assert report.additional_payments_rub == Decimal("300.00")
    assert report.expected_payout_rub == Decimal("5809.50")
    assert report.bank_payout_rub == Decimal("5100.00")
    assert report.bank_discrepancy_rub == Decimal("709.50")

    kinds = {a.kind for a in report.anomalies}
    assert "double_logistics" in kinds
    assert "orphan_logistics" in kinds
    assert "anomalous_penalty" in kinds
    assert "bank_discrepancy" in kinds

    double_log = next(a for a in report.anomalies if a.kind == "double_logistics")
    assert double_log.order_id == "SRID-1001"
    assert double_log.amount_rub == Decimal("145.00")

    orphan = next(a for a in report.anomalies if a.kind == "orphan_logistics")
    assert orphan.order_id == "SRID-1004"
    assert orphan.amount_rub == Decimal("180.00")

    # Deduction groups sorted descending: 2500 (penalty) first
    assert report.deduction_groups[0].category == "Штраф"
    assert report.deduction_groups[0].amount_rub == Decimal("2500.00")

    md = render_markdown(report)
    assert "Wildberries" in md
    assert "5809.50" in md
    assert "+709.50" in md

    md_path = export_report_markdown(report, tmp_path / "wb.md")
    csv_path = export_report_csv(report, tmp_path / "wb.csv")
    assert md_path.is_file()
    with csv_path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    assert any(r["section"] == "anomaly" and r["type_or_category"] == "double_logistics" for r in rows)
    assert any(r["section"] == "deduction_group" for r in rows)


def test_ozon_weekly_reconciliation_and_anomalies() -> None:
    sample = REPO_ROOT / "examples" / "ozon_weekly_sample.csv"
    report = reconcile_file(sample)

    assert report.marketplace == "ozon"
    assert report.rows_count == 6
    assert report.sales_rub == Decimal("8900.00")
    assert report.returns_rub == Decimal("1500.00")
    assert report.commission_rub == Decimal("1335.00")
    assert report.delivery_rub == Decimal("575.00")
    assert report.storage_rub == Decimal("310.00")
    assert report.penalties_rub == Decimal("1800.00")
    assert report.deductions_rub == Decimal("650.00")
    assert report.expected_payout_rub == Decimal("2730.00")

    kinds = {a.kind for a in report.anomalies}
    assert "double_logistics" in kinds
    assert "anomalous_penalty" in kinds

    double_log = next(a for a in report.anomalies if a.kind == "double_logistics")
    assert double_log.order_id == "01458291-0001-1"
    assert double_log.amount_rub == Decimal("240.00")


def test_wb_english_api_headers_and_clean_report(tmp_path: Path) -> None:
    csv_file = tmp_path / "clean_wb.csv"
    csv_file.write_text(
        "srid,sa_name,doc_type_name,supplier_oper_name,ppvz_for_pay,delivery_rub,penalty,deduction,storage_fee\n"
        "ORD-1,SKU-1,Продажа,Продажа,3000.00,120.00,0,0,0\n"
        "ORD-2,SKU-2,Продажа,Продажа,4500.00,130.00,0,0,0\n",
        encoding="utf-8",
    )
    report = reconcile_file(csv_file, bank_payout="7250.00")
    assert report.expected_payout_rub == Decimal("7250.00")
    assert report.bank_discrepancy_rub == Decimal("0.00")
    assert report.anomalies == []


def test_cli_strict_json_and_outputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sample = REPO_ROOT / "examples" / "wb_weekly_sample.csv"
    md_out = tmp_path / "summary.md"
    csv_out = tmp_path / "anomalies.csv"

    rc = cli_main(
        [
            str(sample),
            "--bank-payout",
            "5100",
            "--md-out",
            str(md_out),
            "--csv-out",
            str(csv_out),
            "--json",
            "--strict",
        ]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["marketplace"] == "wb"
    assert payload["summary"]["expected_payout_rub"] == "5809.50"
    assert payload["summary"]["bank_discrepancy_rub"] == "709.50"
    assert md_out.is_file()
    assert csv_out.is_file()
