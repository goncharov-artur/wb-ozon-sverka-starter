"""Command-line interface for wb-ozon-sverka-starter."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .reconciler import (
    DEFAULT_PENALTY_THRESHOLD,
    export_report_csv,
    export_report_markdown,
    reconcile_file,
    render_markdown,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wb-ozon-sverka",
        description="Reconcile Wildberries / Ozon weekly CSV reports and detect hidden penalties & double logistics.",
    )
    parser.add_argument("input_csv", help="Path to weekly Wildberries or Ozon CSV report.")
    parser.add_argument(
        "--marketplace",
        default="auto",
        choices=["auto", "wb", "ozon"],
        help="Marketplace CSV format (default: auto).",
    )
    parser.add_argument(
        "--bank-payout",
        metavar="RUB",
        help="Actual payout received in bank account (RUB) to compute exact discrepancy.",
    )
    parser.add_argument(
        "--penalty-threshold",
        default=str(DEFAULT_PENALTY_THRESHOLD),
        metavar="RUB",
        help=f"Minimum penalty/deduction RUB amount flagged as anomalous (default: {DEFAULT_PENALTY_THRESHOLD}).",
    )
    parser.add_argument("--md-out", metavar="PATH", help="Save Markdown summary report to file.")
    parser.add_argument("--csv-out", metavar="PATH", help="Save UTF-8-SIG anomalies & deductions CSV.")
    parser.add_argument("--delimiter", default=";", help="CSV delimiter for --csv-out (default ';').")
    parser.add_argument("--json", action="store_true", help="Print full JSON report to stdout.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 2 if any anomalies or bank discrepancies are detected.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    input_path = Path(args.input_csv)
    if not input_path.is_file():
        print(f"Error: file not found: {input_path}", file=sys.stderr)
        return 1

    try:
        report = reconcile_file(
            input_path,
            marketplace=args.marketplace,
            bank_payout=args.bank_payout,
            penalty_threshold=args.penalty_threshold,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.md_out:
        export_report_markdown(report, args.md_out)
    if args.csv_out:
        export_report_csv(report, args.csv_out, delimiter=args.delimiter)

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(render_markdown(report))
        if args.md_out:
            print(f"Markdown report written to: {args.md_out}")
        if args.csv_out:
            print(f"CSV report written to: {args.csv_out}")

    if args.strict and report.anomalies:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
