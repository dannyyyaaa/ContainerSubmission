import csv
import io

from openpyxl import Workbook


XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def csv_bytes(headers: list[str], rows: list[list]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([_safe_cell(value) for value in headers])
    writer.writerows([_safe_cell(value) for value in row] for row in rows)
    return buffer.getvalue().encode("utf-8-sig")


def xlsx_bytes(sheets: list[tuple[str, list[str], list[list]]]) -> bytes:
    workbook = Workbook()
    first = True
    for title, headers, rows in sheets:
        sheet = workbook.active if first else workbook.create_sheet()
        first = False
        sheet.title = title
        sheet.append([_safe_cell(value) for value in headers])
        for row in rows:
            sheet.append([_safe_cell(value) for value in row])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for column in sheet.columns:
            letter = column[0].column_letter
            sheet.column_dimensions[letter].width = min(
                max(len(str(cell.value or "")) for cell in column) + 2, 60
            )
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def registry_export(items: list[dict], fmt: str) -> tuple[bytes, str]:
    headers = ["Номер", "Тип", "Статус", "Терминал", "Загрузка", "Рейс"]
    rows = [
        [
            item["number"], item["type"] or "", item["status_ru"],
            item["state"].location or "", item["load_ru"], item["state"].trip or "",
        ]
        for item in items
    ]
    if fmt == "csv":
        return csv_bytes(headers, rows), "text/csv; charset=utf-8"
    if fmt == "xlsx":
        return xlsx_bytes([("Контейнеры", headers, rows)]), XLSX_MEDIA
    raise ValueError("неизвестный формат экспорта")


def statement_export(
    tenant: str, rows: list[dict], total_rub: str, fmt: str
) -> tuple[bytes, str]:
    headers = [
        "Контейнер", "Выдан", "Возвращён", "Дней всего",
        "Льготных дней", "Платных дней", "Ставка, руб.", "Сумма, руб.",
    ]
    body = [
        [
            row["container"], row["issued_msk"], row["returned_msk"],
            row["total_days"], row["free_used"], row["paid_days"],
            row["rate_rub"], row["amount_rub"],
        ]
        for row in rows
    ]
    body.append(["Итого", "", "", "", "", "", "", total_rub])
    title = f"Акт сверки — {tenant}"
    if fmt == "csv":
        return csv_bytes(headers, body), "text/csv; charset=utf-8"
    if fmt == "xlsx":
        return xlsx_bytes([(title[:31], headers, body)]), XLSX_MEDIA
    raise ValueError("неизвестный формат экспорта")


def summary_export(
    groups: dict[str, list[str]],
    group_names: dict[str, str],
    costs: list[dict],
    show_finance: bool,
    fmt: str,
) -> tuple[bytes, str]:
    group_headers = ["Группа", "Номер контейнера"]
    group_rows = [
        [group_names[key], number]
        for key, numbers in groups.items()
        for number in numbers
    ]
    if fmt == "csv":
        headers = ["Раздел", "Группа", "Контейнер", "Событие", "Дата", "Сумма, руб."]
        rows = [
            ["Состояние парка", group_names[key], number, "", "", ""]
            for key, numbers in groups.items()
            for number in numbers
        ]
        if show_finance:
            rows.extend(
                ["Затраты на ремонт", "", row["number"], row["event_id"],
                 row["at_msk"], row["cost_rub"]]
                for row in costs
            )
        return csv_bytes(headers, rows), "text/csv; charset=utf-8"
    if fmt != "xlsx":
        raise ValueError("неизвестный формат экспорта")
    sheets = [("Состояние парка", group_headers, group_rows)]
    if show_finance:
        sheets.append((
            "Затраты на ремонт",
            ["Контейнер", "Событие", "Завершён (Москва)", "Сумма, руб."],
            [
                [row["number"], row["event_id"], row["at_msk"], row["cost_rub"]]
                for row in costs
            ],
        ))
    return xlsx_bytes(sheets), XLSX_MEDIA
