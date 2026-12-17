import argparse
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]


def check_digit(prefix10: str) -> int:
    values = []
    for char in prefix10:
        if char.isdigit():
            values.append(int(char))
        else:
            value = ord(char) - ord("A") + 10
            for skip in (11, 22, 33):
                if value >= skip:
                    value += 1
            values.append(value)
    return sum(value * 2**index for index, value in enumerate(values)) % 11 % 10


def jury_rows() -> list[tuple[str, str]]:
    rows = [("CSQU3054383", "40HC")]
    for index in range(29):
        prefix = f"DEMU{index:06d}"
        rows.append((prefix + str(check_digit(prefix)), "22G1" if index % 2 else "40HC"))
    bad_prefix = "DEMU000029"
    bad_digit = (check_digit(bad_prefix) + 1) % 10
    rows.append((bad_prefix + str(bad_digit), "40HC"))
    rows.append(("csqu 305438-3", "40HC"))
    return rows


def write_jury(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.properties.creator = "Synthetic demo"
    workbook.properties.created = datetime(2026, 12, 1)
    workbook.properties.modified = datetime(2026, 12, 1)
    sheet = workbook.active
    sheet.title = "Реестр"
    sheet.append(["Номер", "Тип"])
    for number, container_type in jury_rows():
        sheet.append([number, container_type])
    sheet.column_dimensions["A"].width = 23
    sheet.freeze_panes = "A2"
    workbook.save(path)
    return path


def main():
    parser = argparse.ArgumentParser(description="Синтетический реестр для проверки жюри")
    parser.add_argument("--out", type=Path, default=ROOT / "fixtures" / "jury.xlsx")
    args = parser.parse_args()
    write_jury(args.out)


if __name__ == "__main__":
    main()
