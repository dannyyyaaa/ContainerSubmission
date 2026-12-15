"""Предпросмотр импорта XLSX: профили «Реестр» (A1 «Номер», B1 «Тип»)
и «Книга клиента» (шесть листов CONTRACT, только кандидаты)."""

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Optional

from openpyxl import Workbook, load_workbook

from . import auth, iso

PROFILE_REGISTRY = "registry"
PROFILE_BOOK = "book"

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ROWS = 10000
MAX_COLS = 10
BOOK_MAX_COLS = 16
PAGE_SIZE = 50

REASONS = {
    "EMPTY": "Пустой номер",
    "FORMAT": "Неверный формат номера",
    "CATEGORY": "Категория не U",
    "CHECK_DIGIT": "Неверная контрольная цифра",
    "DUPLICATE": "Дубль, первое вхождение: {first}",
}

BOOK_REASONS = {
    "REVIEW_NONSTANDARD": "Нестандартная строка, требуется проверка",
    "REVIEW_TYPE": "Кириллица в типе, требуется проверка",
    "REVIEW_PRICE": "Неоднозначная цена, требуется проверка",
    "TYPE_CONFLICT": "Конфликт типов: {types}",
    "SKIP": "Лист вне профиля книги клиента, пропущен целиком",
    "TOO_MANY_COLS": "Слишком много колонок",
    "BPK_HEADER_ROW": "Первая шапка не на строке 16",
}

# Листы книги клиента → вид разбора (CONTRACT «Excel заказчика»).
BOOK_SHEETS = {
    "БПК Репозиция": "bpk",
    "БИТ": "terminal",
    "ЮКОНТ": "terminal",
    "РОКОНОРД": "terminal",
    "Сроки репозиции": "terms",
    "Ремонты": "repairs",
    "аренда из мск": "rent",
    "спб": "rent",
    "аренда из КЛД": "rent_kld",
}

_CYRILLIC = re.compile(r"[А-Яа-яЁё]")

# Обязательные заголовки колонок книги клиента (CONTRACT «Excel заказчика»),
# индексы колонок от нуля: A=0, B=1, …
BOOK_HEADERS = {
    "terminal": {
        1: "Номер", 2: "Сдача", 3: "Терминал", 4: "Забор", 5: "Дни",
        6: "Загрузка", 7: "ТН/ЦМР", 8: "Комментарий",
    },
    "terms": {1: "Сдача под реп", 2: "Номер", 3: "Сдача", 4: "Дни"},
    "repairs": {
        0: "Номер", 1: "Дата", 2: "Собственник", 3: "Место",
        4: "Стоимость", 5: "Повреждение", 6: "Расход",
    },
    "rent": {
        1: "Номер", 2: "Тип", 3: "Город", 4: "Место", 7: "Забор",
        12: "Дислокация", 13: "Место возврата", 14: "Возврат",
    },
    "rent_kld": {
        1: "Номер", 2: "Тип", 3: "Место", 5: "Забор", 9: "Ставка",
        10: "Рейс", 13: "Дислокация", 14: "Место возврата", 15: "Возврат",
    },
}


def sample_registry_bytes() -> bytes:
    """Пример реестра в памяти: 10 строк — 8 верных, 1 неверная цифра, 1 дубль.

    Файл на диске не создаётся.
    """
    numbers = ["CSQU3054383"]
    for i in range(1, 8):
        base = f"ABCU{i:06d}"
        numbers.append(base + str(iso.expected_check_digit(base)))
    wb = Workbook()
    ws = wb.active
    ws.title = "Реестр"
    ws.append(["Номер", "Тип"])
    for number in numbers:
        ws.append([number, "40HC"])
    ws.append(["CSQU3054384", "40HC"])    # неверная контрольная цифра
    ws.append(["csqu 305438-3", "40HC"])  # дубль первой строки
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class ImportError400(Exception):
    """Безопасный отказ с понятной причиной."""


@dataclass
class PreviewRow:
    sheet: str
    row_no: int
    raw: str
    normalized: str
    ctype: str
    result: str
    reason: Optional[str]
    expected_digit: Optional[int]


def check_archive(data: bytes) -> None:
    """Проверить ZIP до распаковки: подпись, лимиты, макросы."""
    if len(data) > MAX_FILE_BYTES:
        raise ImportError400("Файл больше 5 МБ")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ImportError400("Файл не является XLSX")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = sum(i.file_size for i in zf.infolist())
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ImportError400("Суммарный размер содержимого больше 50 МБ")
            bad = zf.testzip()
            if bad is not None:
                raise ImportError400("Повреждённый архив XLSX")
            for name in zf.namelist():
                low = name.lower()
                if "vbaproject" in low:
                    raise ImportError400("Файл с макросами не принимается")
    except zipfile.BadZipFile:
        raise ImportError400("Повреждённый архив XLSX")


def _cell_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _has_cells_beyond(values: list, limit: int) -> bool:
    """За пределом лимита колонок есть непустые ячейки."""
    return any(_cell_text(v) for v in values[limit:])


def parse_registry(data: bytes) -> list[PreviewRow]:
    """Потоковый разбор профиля «Реестр» из всех листов с верной шапкой."""
    check_archive(data)
    try:
        wb = load_workbook(
            io.BytesIO(data), read_only=True, data_only=False, keep_links=False
        )
    except Exception as exc:
        raise ImportError400(f"Не удалось прочитать XLSX: {type(exc).__name__}")
    rows: list[PreviewRow] = []
    seen: dict[str, str] = {}
    sheets_found = 0
    try:
        for ws in wb.worksheets:
            header = None
            sheet_rows = 0
            for r_idx, row in enumerate(
                ws.iter_rows(min_row=1, max_row=MAX_ROWS + 1),
                start=1,
            ):
                if r_idx > MAX_ROWS:
                    raise ImportError400(
                        f"Лист «{ws.title}»: больше {MAX_ROWS} строк"
                    )
                values = [c.value for c in row]
                if r_idx == 1:
                    header = (
                        _cell_text(values[0] if values else None),
                        _cell_text(values[1] if len(values) > 1 else None),
                    )
                    if header != ("Номер", "Тип"):
                        header = None
                        break  # лист другого профиля — пропускаем
                    sheets_found += 1
                if _has_cells_beyond(values, MAX_COLS):
                    raise ImportError400(
                        f"Лист «{ws.title}»: слишком много колонок"
                    )
                values = values[:MAX_COLS]
                if r_idx == 1:
                    continue
                raw = _cell_text(values[0] if values else None)
                ctype = _cell_text(values[1] if len(values) > 1 else None)
                if not raw and not ctype:
                    continue  # пустая строка
                sheet_rows += 1
                coord = f"{ws.title}!A{r_idx}"
                v = iso.validate(raw, registry=True)
                result = "OK"
                reason = None
                if not v.ok:
                    result = v.code
                    reason = REASONS.get(v.code, v.code)
                elif v.normalized in seen:
                    result = "DUPLICATE"
                    reason = REASONS["DUPLICATE"].format(first=seen[v.normalized])
                else:
                    seen[v.normalized] = coord
                rows.append(
                    PreviewRow(
                        sheet=ws.title,
                        row_no=r_idx,
                        raw=raw,
                        normalized=v.normalized,
                        ctype=ctype,
                        result=result,
                        reason=reason,
                        expected_digit=v.expected_digit,
                    )
                )
    finally:
        wb.close()
    if sheets_found == 0:
        raise ImportError400("Неверная шапка: ожидаются A1 «Номер», B1 «Тип»")
    return rows


def _text(value) -> str:
    """Текст ячейки; формулы (значение начинается с '=') не читаются."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.startswith("="):
        return ""
    return text


def _ambiguous_price(text: str) -> bool:
    """Цена неоднозначна, если это не одно десятичное число."""
    if not text:
        return False
    try:
        Decimal(text.replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return True
    return False


def _book_candidate(sheet, row_no, raw, ctype, price, seen) -> PreviewRow:
    """Кандидат в реестр из книги клиента. Заметки и комментарии не читаются
    и не сохраняются: в результат попадают только номер, тип и коды причин."""
    col = "A" if sheet == "Ремонты" else ("C" if sheet in ("БПК Репозиция", "Сроки репозиции") else "B")
    coord = f"{sheet}!{col}{row_no}"
    v = iso.validate(raw, registry=True)
    if not v.ok:
        return PreviewRow(
            sheet, row_no, raw, v.normalized, ctype, "REVIEW",
            BOOK_REASONS["REVIEW_NONSTANDARD"], v.expected_digit,
        )
    result = "OK"
    reason = None
    if ctype and _CYRILLIC.search(ctype):
        result, reason = "REVIEW", BOOK_REASONS["REVIEW_TYPE"]
    elif _ambiguous_price(price):
        result, reason = "REVIEW", BOOK_REASONS["REVIEW_PRICE"]
    if v.normalized in seen:
        result = "DUPLICATE"
        reason = REASONS["DUPLICATE"].format(first=seen[v.normalized])
    else:
        seen[v.normalized] = coord
    return PreviewRow(sheet, row_no, raw, v.normalized, ctype, result, reason,
                      v.expected_digit)


def _mark_type_conflicts(rows: list[PreviewRow]) -> None:
    """Один номер с разными типами на листах — конфликт, показать оба."""
    types: dict[str, set] = {}
    for r in rows:
        if r.result in ("OK", "DUPLICATE") and r.ctype:
            types.setdefault(r.normalized, set()).add(r.ctype)
    conflicts = {n: t for n, t in types.items() if len(t) > 1}
    for r in rows:
        if r.normalized in conflicts and r.result in ("OK", "DUPLICATE"):
            r.result = "TYPE_CONFLICT"
            r.reason = BOOK_REASONS["TYPE_CONFLICT"].format(
                types=", ".join(sorted(conflicts[r.normalized]))
            )


def _book_simple_sheet(ws, kind, rows, seen) -> None:
    """Листы с шапкой в строке 1 и фиксированной колонкой номера."""
    if kind == "terms":
        num_col, type_col, price_col = 2, None, None  # C
    elif kind == "repairs":
        num_col, type_col, price_col = 0, None, 4  # A, E
    else:  # terminal, rent, rent_kld
        num_col, type_col, price_col = 1, None, None  # B
    if kind in ("rent", "rent_kld"):
        type_col = 2  # C
    for r_idx, row in enumerate(
        ws.iter_rows(min_row=1, max_row=MAX_ROWS + 1),
        start=1,
    ):
        if r_idx > MAX_ROWS:
            raise ImportError400(f"Лист «{ws.title}»: больше {MAX_ROWS} строк")
        values = [c.value for c in row]
        if _has_cells_beyond(values, BOOK_MAX_COLS):
            rows.append(PreviewRow(
                ws.title, 1, "", "", "", "SKIP",
                BOOK_REASONS["TOO_MANY_COLS"], None,
            ))
            return
        values = values[:BOOK_MAX_COLS]

        def cell(i):
            return _text(values[i]) if len(values) > i else ""

        if r_idx == 1:
            ok = all(
                cell(col) == title
                for col, title in BOOK_HEADERS[kind].items()
            )
            if not ok:
                rows.append(PreviewRow(
                    ws.title, 1, "", "", "", "SKIP",
                    "Неверная шапка листа книги клиента", None,
                ))
                return
            continue
        raw = cell(num_col)
        if not raw:
            continue
        rows.append(_book_candidate(
            ws.title, r_idx, raw,
            cell(type_col) if type_col is not None else "",
            cell(price_col) if price_col is not None else "",
            seen,
        ))


def _book_bpk_sheet(ws, rows, seen) -> None:
    """«БПК Репозиция»: блоки с шапкой B=Тип размер, C=КТК, D=вес тары.

    Повторная шапка возобновляет блок, одна пустая строка его не обрывает,
    две подряд — завершают. Служебные подписи (номер пуст) пропускаются.
    """
    in_block = False
    found_header = False
    empties = 0
    for r_idx, row in enumerate(
        ws.iter_rows(min_row=1, max_row=MAX_ROWS + 1),
        start=1,
    ):
        if r_idx > MAX_ROWS:
            raise ImportError400(f"Лист «{ws.title}»: больше {MAX_ROWS} строк")
        values = [c.value for c in row]
        if _has_cells_beyond(values, BOOK_MAX_COLS):
            rows.append(PreviewRow(
                ws.title, 1, "", "", "", "SKIP",
                BOOK_REASONS["TOO_MANY_COLS"], None,
            ))
            return
        values = values[:BOOK_MAX_COLS]

        def cell(i):
            return _text(values[i]) if len(values) > i else ""

        b, c, d = cell(1), cell(2), cell(3)
        if b == "Тип размер" and c == "КТК" and d == "вес тары":
            if not found_header and r_idx != 16:
                rows.append(PreviewRow(
                    ws.title, r_idx, "", "", "", "SKIP",
                    BOOK_REASONS["BPK_HEADER_ROW"], None,
                ))
                return
            in_block = True
            found_header = True
            empties = 0
            continue
        if not in_block:
            continue
        if not c:
            if not b:
                empties += 1
                if empties >= 2:
                    in_block = False
            # служебная подпись (тип есть, номер пуст) — пропуск без строки
            continue
        empties = 0
        rows.append(_book_candidate(ws.title, r_idx, c, b, "", seen))
    if not found_header:
        rows.append(PreviewRow(
            ws.title, 1, "", "", "", "SKIP",
            "Неверная шапка листа книги клиента", None,
        ))


def parse_book(data: bytes) -> list[PreviewRow]:
    """Потоковый разбор профиля «Книга клиента»: только кандидаты в реестр.

    События, назначения и начисления не создаются. Тексты заметок,
    комментариев и служебных подписей не попадают в результат.
    """
    check_archive(data)
    try:
        wb = load_workbook(
            io.BytesIO(data), read_only=True, data_only=False, keep_links=False
        )
    except Exception as exc:
        raise ImportError400(f"Не удалось прочитать XLSX: {type(exc).__name__}")
    rows: list[PreviewRow] = []
    seen: dict[str, str] = {}
    sheets_found = 0
    try:
        for ws in wb.worksheets:
            kind = BOOK_SHEETS.get(ws.title)
            if kind is None:
                rows.append(PreviewRow(
                    ws.title, 1, "", "", "", "SKIP", BOOK_REASONS["SKIP"], None
                ))
                continue
            sheets_found += 1
            if kind == "bpk":
                _book_bpk_sheet(ws, rows, seen)
            else:
                _book_simple_sheet(ws, kind, rows, seen)
    finally:
        wb.close()
    if sheets_found == 0:
        raise ImportError400("Нет листов профиля книги клиента")
    _mark_type_conflicts(rows)
    return rows


def save_import(conn, data: bytes, rows: list[PreviewRow], actor_id: int,
                profile: str = PROFILE_REGISTRY) -> int:
    """Сохранить пакет и результат каждой строки одной транзакцией."""
    sha = hashlib.sha256(data).hexdigest()
    cur = conn.execute(
        "INSERT INTO imports (sha256, profile, actor_id, state, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (sha, profile, actor_id, "preview", auth.utcnow().strftime(auth.TIME_FMT)),
    )
    import_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO import_rows"
        " (import_id, sheet, row_no, raw_number, normalized, type, result, reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (import_id, r.sheet, r.row_no, r.raw, r.normalized, r.ctype, r.result, r.reason)
            for r in rows
        ],
    )
    return import_id


def confirm_import(conn, import_id: int, actor_id: int) -> int:
    """Подтвердить пакет: карточки создают только первые корректные строки.

    Повторно сверяет БД в общей транзакции вызывающего кода: номера, уже
    существующие в парке, пропускаются, поэтому повтор пакета безопасен.
    Возвращает число новых карточек.
    """
    imp = conn.execute(
        "SELECT actor_id, profile FROM imports WHERE id = ?", (import_id,)
    ).fetchone()
    if imp is None:
        raise ImportError400("Пакет не найден")
    if imp["profile"] != PROFILE_REGISTRY:
        raise ImportError400(
            "Книга клиента не подтверждается: только кандидаты в реестр"
        )
    if imp["actor_id"] != actor_id:
        raise PermissionError("Пакет принадлежит другому пользователю")
    now = auth.utcnow().strftime(auth.TIME_FMT)
    created = 0
    rows = conn.execute(
        "SELECT id, normalized, type FROM import_rows"
        " WHERE import_id = ? AND result = 'OK' ORDER BY sheet, row_no",
        (import_id,),
    ).fetchall()
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO containers (number, type, created_at)"
            " VALUES (?, ?, ?)",
            (r["normalized"], r["type"] or None, now),
        )
        cid = conn.execute(
            "SELECT id FROM containers WHERE number = ?", (r["normalized"],)
        ).fetchone()["id"]
        conn.execute(
            "UPDATE import_rows SET container_id = ? WHERE id = ?", (cid, r["id"])
        )
        created += cur.rowcount
    conn.execute(
        "UPDATE imports SET state = 'confirmed' WHERE id = ?", (import_id,)
    )
    return created


def read_rows(conn, import_id: int) -> list[dict]:
    """Строки пакета с пересчитанной ожидаемой цифрой."""
    out = []
    for r in conn.execute(
        "SELECT sheet, row_no, raw_number, normalized, type, result, reason"
        " FROM import_rows WHERE import_id = ? ORDER BY sheet, row_no",
        (import_id,),
    ):
        expected = None
        norm = r["normalized"] or ""
        if len(norm) >= 10 and re.fullmatch(r"[A-Z]{3}[UJZ][0-9]{6}", norm[:10]):
            expected = iso.expected_check_digit(norm)
        out.append(
            {
                "sheet": r["sheet"],
                "row_no": r["row_no"],
                "raw": r["raw_number"],
                "normalized": r["normalized"],
                "type": r["type"],
                "result": r["result"],
                "reason": r["reason"],
                "expected_digit": expected,
            }
        )
    return out
