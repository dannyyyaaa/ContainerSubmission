"""Предпросмотр импорта XLSX: профиль «Реестр» (A1 «Номер», B1 «Тип»)."""

import hashlib
import io
import zipfile
from dataclasses import dataclass
from typing import Optional

from openpyxl import load_workbook

from . import auth, iso

PROFILE_REGISTRY = "registry"

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ROWS = 10000
MAX_COLS = 10
PAGE_SIZE = 50

REASONS = {
    "EMPTY": "Пустой номер",
    "FORMAT": "Неверный формат номера",
    "CATEGORY": "Категория не U",
    "CHECK_DIGIT": "Неверная контрольная цифра",
    "DUPLICATE": "Дубль, первое вхождение: {first}",
}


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
            bad = zf.testzip()
            if bad is not None:
                raise ImportError400("Повреждённый архив XLSX")
            total = sum(i.file_size for i in zf.infolist())
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ImportError400("Суммарный размер содержимого больше 50 МБ")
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
                ws.iter_rows(min_row=1, max_row=MAX_ROWS + 1, max_col=MAX_COLS),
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


def save_import(conn, data: bytes, rows: list[PreviewRow], actor_id: int) -> int:
    """Сохранить пакет и результат каждой строки одной транзакцией."""
    sha = hashlib.sha256(data).hexdigest()
    cur = conn.execute(
        "INSERT INTO imports (sha256, profile, actor_id, state, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (sha, PROFILE_REGISTRY, actor_id, "preview", auth.utcnow().strftime(auth.TIME_FMT)),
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
        "SELECT actor_id FROM imports WHERE id = ?", (import_id,)
    ).fetchone()
    if imp is None:
        raise ImportError400("Пакет не найден")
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
        if len(norm) >= 10 and norm[:10].isascii():
            try:
                expected = iso.expected_check_digit(norm)
            except (ValueError, IndexError):
                expected = None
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
