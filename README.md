# wb-ozon-sverka-starter

Легкий консольный инструмент и Python-библиотека без внешних зависимостей для сверки еженедельных CSV-отчетов Wildberries и Ozon. Помогает быстро свести формулу к перечислению, сгруппировать удержания и найти переплаты в рублях до закрытия месяца в 1С.

Парсер сам определяет формат площадки по шапке CSV (русские выгрузки из личного кабинета и англоязычные выгрузки API), считает итог к перечислению через Decimal, раскладывает все удержания по статьям и доле от продаж. Находит двойную логистику по одному Srid или номеру отправления, логистику без продажи и возврата, аномальные штрафы за габариты или маркировку и расхождение с фактической суммой на расчетном счете, выгружая сводку в Markdown, CSV или JSON.

## Установка и запуск

```bash
pip install -e .
wb-ozon-sverka examples/wb_weekly_sample.csv --bank-payout 5100 --md-out sverka.md --csv-out anomalies.csv
```

### Запуск по отчету Ozon без установки

```bash
python -m wb_ozon_sverka examples/ozon_weekly_sample.csv --json --strict
```

## Пример в коде

```python
from wb_ozon_sverka import reconcile_file, render_markdown

report = reconcile_file("examples/wb_weekly_sample.csv", bank_payout="5100.00")
print("Ожидаемо к перечислению:", report.expected_payout_rub)
print("Расхождение с банком:", report.bank_discrepancy_rub)
print(render_markdown(report))
```

## Что проверяет стартер

| Проверка | Код аномалии | Что ловит в отчете |
|---|---|---|
| Двойная логистика | `double_logistics` | Два и больше списаний доставки по одному `Srid` / отправлению без возврата |
| Логистика без исхода | `orphan_logistics` | Начислена логистика, но по заказу нет ни продажи, ни возврата |
| Аномальные штрафы | `anomalous_penalty` | Штрафы от порога, выбросы >= 3x медианы, штрафы за габариты, подмены, КИЗ |
| Сверка с р/с | `bank_discrepancy` | Разница в рублях между формулой отчета и суммой, пришедшей в банк |
| Группировка удержаний | `deduction_groups` | Сводная таблица всех штрафов, хранения, логистики и удержаний в % от продаж |

## Онлайн-сверка и полная программа для претензий

Проверить акт сверки и детализацию WB прямо в браузере можно здесь: https://gad-production.ru/instrumenty/akt-sverki-wb/

Для глубокого аудита Wildberries по двум юрлицам (ВБ и РВБ), остаткам FBW, сбору первички с SHA-256 и черновику досудебной претензии есть Windows-программа "WB Судебный Аудит Pro" за 14 900 р: https://gad-production.ru/wb-audit-pro/

Интерактивное демо продуктов: https://gad-production.ru/demo/

По автоматизации сверки маркетплейсов и загрузки финотчетов в 1С пишите в Telegram @goncharovarturr (https://t.me/goncharovarturr)

---

## English Overview

Zero-dependency Python CLI and library for reconciling weekly Wildberries and Ozon CSV settlement reports. Calculates exact `Decimal` expected payout, groups penalties and deductions by reason, detects double logistics charges per order ID, orphan logistics, anomalous penalties, and bank payout discrepancies, and exports Markdown, CSV, or JSON reports.

- Free online WB reconciliation tool: https://gad-production.ru/instrumenty/akt-sverki-wb/
- Desktop Windows app (WB Judicial Audit Pro): https://gad-production.ru/wb-audit-pro/
- Interactive demo: https://gad-production.ru/demo/
- Author: Artur Goncharov (`g.a.d.`), Telegram `@goncharovarturr`
- License: MIT
