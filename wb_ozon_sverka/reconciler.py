"""Core Wildberries & Ozon weekly CSV reconciliation engine (stdlib only)."""

from __future__ import annotations

import csv
import io
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable

ZERO = Decimal("0.00")
KOP = Decimal("0.01")
DEFAULT_PENALTY_THRESHOLD = Decimal("1000.00")

_SUSPICIOUS_PENALTY_RE = re.compile(
    r"габарит|перемер|подмен|маркиров|киз|самовыкуп|утилизац|нарушен|штраф|удержан|брак|недопостав",
    re.IGNORECASE,
)

_WB_ALIASES: dict[str, tuple[str, ...]] = {
    "order_id": ("srid", "rid", "номер заказа", "id заказа", "штрихкод"),
    "sku": ("sa_name", "артикул поставщика", "артикул продавца", "nm_id", "код номенклатуры"),
    "doc_type": ("doc_type_name", "тип документа"),
    "operation": ("supplier_oper_name", "обоснование для оплаты"),
    "reason": (
        "bonus_type_name",
        "обоснование штрафов и доплат",
        "виды логистики, штрафов и доплат",
        "виды доставок, штрафов и корректировок вв",
    ),
    "date": ("rr_dt", "sale_dt", "дата операции", "дата продажи", "дата"),
    "for_pay": ("ppvz_for_pay", "к перечислению продавцу за реализованный товар", "к перечислению"),
    "delivery": ("delivery_rub", "услуги по доставке товара покупателю", "логистика"),
    "penalty": ("penalty", "общая сумма штрафов", "штрафы"),
    "deduction": ("deduction", "удержания"),
    "storage": ("storage_fee", "хранение"),
    "acceptance": ("acceptance", "платная приемка", "операции при приемке", "услуга по обработке товара"),
    "additional_payment": ("additional_payment", "доплаты", "корректировка вознаграждения вайлдберриз"),
}

_OZON_ALIASES: dict[str, tuple[str, ...]] = {
    "order_id": ("posting_number", "номер отправления", "отправление", "номер заказа"),
    "sku": ("sku", "артикул", "offer_id", "код товара"),
    "operation": ("operation_type", "тип операции", "тип начисления", "операция"),
    "reason": ("reason", "описание", "услуга", "комментарий", "вид удержания"),
    "date": ("operation_date", "дата операции", "дата начисления", "дата"),
    "sale_amount": ("sale_amount", "цена продажи", "за продажу", "выручка", "начисления за продажу"),
    "commission": ("commission", "комиссия за продажу", "комиссия", "вознаграждение ozon"),
    "delivery": ("logistics", "логистика", "доставка", "услуги доставки"),
    "penalty": ("penalty", "штрафы", "штрафы и компенсации"),
    "deduction": ("deduction", "удержания", "услуги продвижения", "прочие услуги"),
    "storage": ("storage", "хранение", "размещение на складах"),
    "additional_payment": ("compensation", "компенсации", "доплаты"),
    "payout": ("payout", "итого к начислению", "итого"),
}


def q2(value: Decimal) -> Decimal:
    return value.quantize(KOP, rounding=ROUND_HALF_UP)


def parse_rub(raw: str | int | float | Decimal) -> Decimal:
    """Parse RUB amount from Russian/English formatted numeric string into Decimal."""
    if isinstance(raw, Decimal):
        return q2(raw)
    if isinstance(raw, int):
        return q2(Decimal(raw))
    if isinstance(raw, float):
        return q2(Decimal(str(raw)))
    s = str(raw).strip()
    if not s or s in ("-", "—", "–"):
        return ZERO
    s = s.replace("\u00a0", " ").replace("\u202f", " ").replace("−", "-")
    s = re.sub(r"\s*(?:₽|руб\.?|р\.?)$", "", s, flags=re.IGNORECASE)
    s = s.replace(" ", "").replace(",", ".")
    try:
        return q2(Decimal(s))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid RUB amount: {raw!r}") from exc


def _norm_header(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower().replace("ё", "е"))


def _decode_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _detect_delimiter(first_line: str) -> str:
    counts = {sep: first_line.count(sep) for sep in (";", "\t", ",")}
    return max(counts, key=counts.__getitem__) if max(counts.values()) > 0 else ";"


def _map_columns(headers: list[str], aliases: dict[str, tuple[str, ...]]) -> dict[str, int]:
    norm = [_norm_header(h) for h in headers]
    mapped: dict[str, int] = {}
    for canonical, variants in aliases.items():
        for idx, h in enumerate(norm):
            if h in variants:
                mapped[canonical] = idx
                break
    return mapped


def detect_marketplace(headers: list[str]) -> str:
    """Detect 'wb' or 'ozon' from CSV header names."""
    wb_hits = len(_map_columns(headers, _WB_ALIASES))
    ozon_hits = len(_map_columns(headers, _OZON_ALIASES))
    norm_joined = " ".join(_norm_header(h) for h in headers)
    if "srid" in norm_joined or "ppvz_for_pay" in norm_joined or "вайлдберриз" in norm_joined:
        return "wb"
    if "posting_number" in norm_joined or "номер отправления" in norm_joined or "ozon" in norm_joined:
        return "ozon"
    return "wb" if wb_hits >= ozon_hits else "ozon"


@dataclass(slots=True)
class NormalizedRow:
    """Unified accounting row across Wildberries and Ozon CSV exports."""

    row_num: int
    marketplace: str
    order_id: str
    sku: str
    date: str
    doc_type: str
    operation: str
    reason: str
    sale_for_pay: Decimal = ZERO
    return_for_pay: Decimal = ZERO
    commission: Decimal = ZERO
    delivery: Decimal = ZERO
    storage: Decimal = ZERO
    acceptance: Decimal = ZERO
    penalty: Decimal = ZERO
    deduction: Decimal = ZERO
    additional_payment: Decimal = ZERO


@dataclass(slots=True)
class DeductionGroup:
    """Grouped withholdings / fees by category and reason."""

    category: str
    reason: str
    rows_count: int
    amount_rub: Decimal
    share_of_sales_pct: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category,
            "reason": self.reason,
            "rows_count": self.rows_count,
            "amount_rub": f"{self.amount_rub:.2f}",
            "share_of_sales_pct": f"{self.share_of_sales_pct:.2f}",
        }


@dataclass(slots=True)
class Anomaly:
    """Detected billing anomaly or payout discrepancy."""

    kind: str  # double_logistics | anomalous_penalty | orphan_logistics | bank_discrepancy
    severity: str  # high | medium
    order_id: str
    sku: str
    row_nums: list[int]
    amount_rub: Decimal
    details: str

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "order_id": self.order_id,
            "sku": self.sku,
            "row_nums": self.row_nums,
            "amount_rub": f"{self.amount_rub:.2f}",
            "details": self.details,
        }


@dataclass(slots=True)
class ReconciliationReport:
    """Complete reconciliation output for one WB or Ozon weekly CSV."""

    source: str
    marketplace: str
    rows_count: int
    sales_rub: Decimal
    returns_rub: Decimal
    commission_rub: Decimal
    delivery_rub: Decimal
    storage_rub: Decimal
    acceptance_rub: Decimal
    penalties_rub: Decimal
    deductions_rub: Decimal
    additional_payments_rub: Decimal
    expected_payout_rub: Decimal
    bank_payout_rub: Decimal | None
    bank_discrepancy_rub: Decimal | None
    suspected_overcharge_rub: Decimal
    deduction_groups: list[DeductionGroup]
    anomalies: list[Anomaly]

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "marketplace": self.marketplace,
            "rows_count": self.rows_count,
            "summary": {
                "sales_rub": f"{self.sales_rub:.2f}",
                "returns_rub": f"{self.returns_rub:.2f}",
                "commission_rub": f"{self.commission_rub:.2f}",
                "delivery_rub": f"{self.delivery_rub:.2f}",
                "storage_rub": f"{self.storage_rub:.2f}",
                "acceptance_rub": f"{self.acceptance_rub:.2f}",
                "penalties_rub": f"{self.penalties_rub:.2f}",
                "deductions_rub": f"{self.deductions_rub:.2f}",
                "additional_payments_rub": f"{self.additional_payments_rub:.2f}",
                "expected_payout_rub": f"{self.expected_payout_rub:.2f}",
                "bank_payout_rub": None if self.bank_payout_rub is None else f"{self.bank_payout_rub:.2f}",
                "bank_discrepancy_rub": (
                    None if self.bank_discrepancy_rub is None else f"{self.bank_discrepancy_rub:.2f}"
                ),
                "suspected_overcharge_rub": f"{self.suspected_overcharge_rub:.2f}",
            },
            "deduction_groups": [g.to_dict() for g in self.deduction_groups],
            "anomalies": [a.to_dict() for a in self.anomalies],
        }


def load_report_csv(path: str | Path, marketplace: str = "auto") -> tuple[str, list[NormalizedRow]]:
    """Parse a Wildberries or Ozon weekly CSV into unified NormalizedRow records."""
    file_path = Path(path)
    text = _decode_bytes(file_path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n")
    first_line = next((ln for ln in text.split("\n") if ln.strip()), "")
    if not first_line:
        raise ValueError(f"CSV file is empty: {file_path}")

    delimiter = _detect_delimiter(first_line)
    raw_rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    if len(raw_rows) < 2:
        raise ValueError(f"CSV file contains no data rows: {file_path}")

    headers = raw_rows[0]
    mp = detect_marketplace(headers) if marketplace == "auto" else marketplace.lower()
    if mp not in ("wb", "ozon"):
        raise ValueError(f"Unsupported marketplace: {marketplace!r}. Use 'auto', 'wb', or 'ozon'.")

    aliases = _WB_ALIASES if mp == "wb" else _OZON_ALIASES
    col_map = _map_columns(headers, aliases)
    if not col_map:
        raise ValueError(f"Could not match any known {mp.upper()} columns in headers: {headers}")

    def cell(row: list[str], key: str) -> str:
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    normalized: list[NormalizedRow] = []
    for row_num, row in enumerate(raw_rows[1:], start=2):
        order_id = cell(row, "order_id")
        sku = cell(row, "sku")
        date = cell(row, "date")
        operation = cell(row, "operation")
        reason = cell(row, "reason")

        if mp == "wb":
            doc_type = cell(row, "doc_type")
            doc_low = doc_type.lower()
            op_low = operation.lower()
            for_pay = parse_rub(cell(row, "for_pay"))
            sale_fp = ZERO
            ret_fp = ZERO
            if "возврат" in doc_low or "return" in doc_low or "возврат" in op_low:
                ret_fp = abs(for_pay)
            elif "продаж" in doc_low or "sale" in doc_low or "продаж" in op_low:
                sale_fp = for_pay
            elif for_pay > 0:
                sale_fp = for_pay
            elif for_pay < 0:
                ret_fp = abs(for_pay)

            normalized.append(
                NormalizedRow(
                    row_num=row_num,
                    marketplace="wb",
                    order_id=order_id,
                    sku=sku,
                    date=date,
                    doc_type=doc_type,
                    operation=operation,
                    reason=reason,
                    sale_for_pay=sale_fp,
                    return_for_pay=ret_fp,
                    delivery=abs(parse_rub(cell(row, "delivery"))),
                    storage=abs(parse_rub(cell(row, "storage"))),
                    acceptance=abs(parse_rub(cell(row, "acceptance"))),
                    penalty=abs(parse_rub(cell(row, "penalty"))),
                    deduction=abs(parse_rub(cell(row, "deduction"))),
                    additional_payment=parse_rub(cell(row, "additional_payment")),
                )
            )
        else:
            op_low = operation.lower()
            sale_raw = parse_rub(cell(row, "sale_amount"))
            sale_amt = ZERO
            ret_amt = ZERO
            if "возврат" in op_low or "return" in op_low:
                ret_amt = abs(sale_raw)
            elif sale_raw >= 0:
                sale_amt = sale_raw
            else:
                ret_amt = abs(sale_raw)

            pen_raw = parse_rub(cell(row, "penalty"))
            add_pay = parse_rub(cell(row, "additional_payment"))
            if pen_raw < 0:
                penalty_amt = abs(pen_raw)
            elif "штраф" in op_low or "штраф" in reason.lower():
                penalty_amt = pen_raw
            else:
                penalty_amt = pen_raw if pen_raw > 0 else ZERO

            normalized.append(
                NormalizedRow(
                    row_num=row_num,
                    marketplace="ozon",
                    order_id=order_id,
                    sku=sku,
                    date=date,
                    doc_type=operation,
                    operation=operation,
                    reason=reason,
                    sale_for_pay=sale_amt,
                    return_for_pay=ret_amt,
                    commission=abs(parse_rub(cell(row, "commission"))),
                    delivery=abs(parse_rub(cell(row, "delivery"))),
                    storage=abs(parse_rub(cell(row, "storage"))),
                    penalty=penalty_amt,
                    deduction=abs(parse_rub(cell(row, "deduction"))),
                    additional_payment=add_pay,
                )
            )

    return mp, normalized


def analyze_rows(
    rows: Iterable[NormalizedRow],
    marketplace: str,
    source: str = "<memory>",
    bank_payout: Decimal | str | None = None,
    penalty_threshold: Decimal | str = DEFAULT_PENALTY_THRESHOLD,
) -> ReconciliationReport:
    """Aggregate payout formula, group withholdings by type, and detect billing anomalies."""
    row_list = list(rows)
    threshold = parse_rub(penalty_threshold)
    bank_dec = None if bank_payout is None else parse_rub(bank_payout)

    sales = q2(sum((r.sale_for_pay for r in row_list), ZERO))
    returns = q2(sum((r.return_for_pay for r in row_list), ZERO))
    commission = q2(sum((r.commission for r in row_list), ZERO))
    delivery = q2(sum((r.delivery for r in row_list), ZERO))
    storage = q2(sum((r.storage for r in row_list), ZERO))
    acceptance = q2(sum((r.acceptance for r in row_list), ZERO))
    penalties = q2(sum((r.penalty for r in row_list), ZERO))
    deductions = q2(sum((r.deduction for r in row_list), ZERO))
    additional_payments = q2(sum((r.additional_payment for r in row_list), ZERO))

    expected_payout = q2(
        (sales - returns)
        - commission
        - delivery
        - storage
        - acceptance
        - penalties
        - deductions
        + additional_payments
    )

    bank_discrepancy = None if bank_dec is None else q2(expected_payout - bank_dec)

    # 1. Group withholdings by category & reason
    grouped: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    for r in row_list:
        label = r.reason or r.operation or r.doc_type or "Без расшифровки"
        if r.penalty > ZERO:
            grouped[("Штраф", label)].append(r.penalty)
        if r.deduction > ZERO:
            grouped[("Удержание", label)].append(r.deduction)
        if r.delivery > ZERO:
            grouped[("Логистика", label)].append(r.delivery)
        if r.storage > ZERO:
            grouped[("Хранение", label)].append(r.storage)
        if r.acceptance > ZERO:
            grouped[("Приемка", label)].append(r.acceptance)
        if r.commission > ZERO:
            grouped[("Комиссия", label)].append(r.commission)

    deduction_groups: list[DeductionGroup] = []
    for (category, reason), amounts in grouped.items():
        total_amt = q2(sum(amounts, ZERO))
        share = q2(total_amt * Decimal("100") / sales) if sales > ZERO else ZERO
        deduction_groups.append(
            DeductionGroup(
                category=category,
                reason=reason,
                rows_count=len(amounts),
                amount_rub=total_amt,
                share_of_sales_pct=share,
            )
        )
    deduction_groups.sort(key=lambda g: g.amount_rub, reverse=True)

    # 2. Detect anomalies
    anomalies: list[Anomaly] = []

    # 2a. Double logistics & orphan logistics per order_id
    by_order: dict[str, list[NormalizedRow]] = defaultdict(list)
    for r in row_list:
        if r.order_id:
            by_order[r.order_id].append(r)

    for order_id, order_rows in by_order.items():
        delivery_rows = [r for r in order_rows if r.delivery > ZERO]
        has_sale = any(r.sale_for_pay > ZERO for r in order_rows)
        has_return = any(r.return_for_pay > ZERO or "возврат" in r.operation.lower() for r in order_rows)
        sku = next((r.sku for r in order_rows if r.sku), "")

        expected_legs = 2 if (has_sale and has_return) else 1
        if len(delivery_rows) > expected_legs:
            sorted_legs = sorted(delivery_rows, key=lambda r: r.delivery)
            extra = q2(sum((r.delivery for r in sorted_legs[expected_legs:]), ZERO))
            anomalies.append(
                Anomaly(
                    kind="double_logistics",
                    severity="high",
                    order_id=order_id,
                    sku=sku,
                    row_nums=[r.row_num for r in delivery_rows],
                    amount_rub=extra,
                    details=(
                        f"Списано {len(delivery_rows)} логистических плеч при норме {expected_legs} "
                        f"(сумма лишних списаний {extra:.2f} р)"
                    ),
                )
            )
        elif delivery_rows and not has_sale and not has_return:
            total_del = q2(sum((r.delivery for r in delivery_rows), ZERO))
            anomalies.append(
                Anomaly(
                    kind="orphan_logistics",
                    severity="medium",
                    order_id=order_id,
                    sku=sku,
                    row_nums=[r.row_num for r in delivery_rows],
                    amount_rub=total_del,
                    details=(
                        f"Начислена логистика {total_del:.2f} р по заказу без строки продажи или возврата в отчете"
                    ),
                )
            )

    # 2b. Anomalous penalties & hidden deductions
    all_penalty_vals = [float(r.penalty + r.deduction) for r in row_list if (r.penalty + r.deduction) > ZERO]
    median_penalty = Decimal(str(statistics.median(all_penalty_vals))) if len(all_penalty_vals) >= 3 else None

    for r in row_list:
        charge = q2(r.penalty + r.deduction)
        if charge <= ZERO:
            continue
        label = r.reason or r.operation or "без расшифровки"
        is_large = charge >= threshold
        is_outlier = median_penalty is not None and median_penalty > ZERO and charge >= q2(median_penalty * Decimal("3"))
        is_risky_reason = bool(_SUSPICIOUS_PENALTY_RE.search(label))
        if is_large or is_outlier or is_risky_reason:
            reasons_txt: list[str] = []
            if is_large:
                reasons_txt.append(f">= порога {threshold:.2f} р")
            if is_outlier and median_penalty is not None:
                reasons_txt.append(f">= 3x медианы ({median_penalty:.2f} р)")
            if is_risky_reason:
                reasons_txt.append("рисковая статья удержания")
            anomalies.append(
                Anomaly(
                    kind="anomalous_penalty",
                    severity="high" if (is_large or is_outlier) else "medium",
                    order_id=r.order_id,
                    sku=r.sku,
                    row_nums=[r.row_num],
                    amount_rub=charge,
                    details=f"{label} ({', '.join(reasons_txt)})",
                )
            )

    # 2c. Bank transfer discrepancy
    if bank_discrepancy is not None and abs(bank_discrepancy) >= Decimal("1.00"):
        direction = "недоплата площадки" if bank_discrepancy > ZERO else "переплата / перенос сальдо"
        anomalies.append(
            Anomaly(
                kind="bank_discrepancy",
                severity="high",
                order_id="",
                sku="",
                row_nums=[],
                amount_rub=abs(bank_discrepancy),
                details=(
                    f"Расхождение с поступлением на р/с: расчет {expected_payout:.2f} р, "
                    f"банк {bank_dec:.2f} р ({direction} {bank_discrepancy:+.2f} р)"
                ),
            )
        )

    anomalies.sort(key=lambda a: (0 if a.severity == "high" else 1, -a.amount_rub))
    suspected_overcharge = q2(
        sum((a.amount_rub for a in anomalies if a.kind != "bank_discrepancy"), ZERO)
    )

    return ReconciliationReport(
        source=source,
        marketplace=marketplace,
        rows_count=len(row_list),
        sales_rub=sales,
        returns_rub=returns,
        commission_rub=commission,
        delivery_rub=delivery,
        storage_rub=storage,
        acceptance_rub=acceptance,
        penalties_rub=penalties,
        deductions_rub=deductions,
        additional_payments_rub=additional_payments,
        expected_payout_rub=expected_payout,
        bank_payout_rub=bank_dec,
        bank_discrepancy_rub=bank_discrepancy,
        suspected_overcharge_rub=suspected_overcharge,
        deduction_groups=deduction_groups,
        anomalies=anomalies,
    )


def reconcile_file(
    path: str | Path,
    marketplace: str = "auto",
    bank_payout: Decimal | str | None = None,
    penalty_threshold: Decimal | str = DEFAULT_PENALTY_THRESHOLD,
) -> ReconciliationReport:
    """Load CSV and run full reconciliation in one call."""
    mp, rows = load_report_csv(path, marketplace=marketplace)
    return analyze_rows(
        rows,
        marketplace=mp,
        source=str(path),
        bank_payout=bank_payout,
        penalty_threshold=penalty_threshold,
    )


def render_markdown(report: ReconciliationReport) -> str:
    """Render a clean Russian Markdown reconciliation summary."""
    mp_label = "Wildberries" if report.marketplace == "wb" else "Ozon"
    lines = [
        f"# Сверка отчета {mp_label}",
        "",
        f"Файл: `{report.source}` (строк: {report.rows_count})",
        "",
        "## Финансовый итог",
        "",
        "| Показатель | Сумма, р |",
        "|---|---:|",
        f"| Продажи к перечислению | {report.sales_rub:.2f} |",
        f"| Возвраты | -{report.returns_rub:.2f} |",
    ]
    if report.commission_rub > ZERO:
        lines.append(f"| Комиссия площадки | -{report.commission_rub:.2f} |")
    lines.extend(
        [
            f"| Логистика и доставка | -{report.delivery_rub:.2f} |",
            f"| Хранение | -{report.storage_rub:.2f} |",
            f"| Платная приемка | -{report.acceptance_rub:.2f} |",
            f"| Штрафы | -{report.penalties_rub:.2f} |",
            f"| Прочие удержания | -{report.deductions_rub:.2f} |",
            f"| Доплаты и компенсации | +{report.additional_payments_rub:.2f} |",
            f"| Итого к перечислению по формуле | {report.expected_payout_rub:.2f} |",
        ]
    )
    if report.bank_payout_rub is not None and report.bank_discrepancy_rub is not None:
        lines.append(f"| Поступило на р/с (факт) | {report.bank_payout_rub:.2f} |")
        lines.append(f"| Расхождение с банком | {report.bank_discrepancy_rub:+.2f} |")

    lines.extend(["", "## Группировка удержаний по видам", ""])
    if report.deduction_groups:
        lines.extend(["| Категория | Статья | Строк | Сумма, р | % от продаж |", "|---|---|---:|---:|---:|"])
        for g in report.deduction_groups:
            lines.append(
                f"| {g.category} | {g.reason} | {g.rows_count} | {g.amount_rub:.2f} | {g.share_of_sales_pct:.2f}% |"
            )
    else:
        lines.append("Удержания не обнаружены.")

    lines.extend(
        [
            "",
            f"## Найденные аномалии (спорная сумма: {report.suspected_overcharge_rub:.2f} р)",
            "",
        ]
    )
    if report.anomalies:
        lines.extend(["| Тип | Приоритет | Заказ / SKU | Строки | Сумма, р | Описание |", "|---|---|---|---|---:|---|"])
        for a in report.anomalies:
            ref = " / ".join(x for x in (a.order_id, a.sku) if x) or "-"
            row_str = ",".join(str(n) for n in a.row_nums) or "-"
            lines.append(f"| `{a.kind}` | {a.severity} | {ref} | {row_str} | {a.amount_rub:.2f} | {a.details} |")
    else:
        lines.append("Аномалии не найдены.")

    return "\n".join(lines) + "\n"


def export_report_markdown(report: ReconciliationReport, out_path: str | Path) -> Path:
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding="utf-8")
    return target


def export_report_csv(report: ReconciliationReport, out_path: str | Path, delimiter: str = ";") -> Path:
    """Export anomalies and grouped withholdings into Excel-ready UTF-8-SIG CSV."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        writer.writerow(["section", "type_or_category", "severity", "order_id", "sku", "rows", "amount_rub", "details"])
        for a in report.anomalies:
            writer.writerow(
                [
                    "anomaly",
                    a.kind,
                    a.severity,
                    a.order_id,
                    a.sku,
                    ",".join(str(n) for n in a.row_nums),
                    f"{a.amount_rub:.2f}",
                    a.details,
                ]
            )
        for g in report.deduction_groups:
            writer.writerow(
                [
                    "deduction_group",
                    g.category,
                    "",
                    "",
                    "",
                    str(g.rows_count),
                    f"{g.amount_rub:.2f}",
                    f"{g.reason} ({g.share_of_sales_pct:.2f}% от продаж)",
                ]
            )
    return target
