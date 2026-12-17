import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


SITE_FILES = (
    "index.html",
    "style.css",
    "site.js",
    "icon.svg",
    "offline.html",
    "presentation.html",
)


def build_site(project_dir: Path, output_dir: Path) -> list[Path]:
    sources = {
        "index.html": project_dir / "space" / "index.html",
        "style.css": project_dir / "space" / "style.css",
        "site.js": project_dir / "space" / "site.js",
        "icon.svg": project_dir / "app" / "static" / "icon.svg",
        "offline.html": project_dir / "docs" / "offline.html",
        "presentation.html": project_dir / "docs" / "presentation.html",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    built = []
    for name in SITE_FILES:
        source = sources[name]
        if not source.is_file():
            raise FileNotFoundError(f"Нет файла статической сборки: {source}")
        destination = output_dir / name
        destination.write_bytes(source.read_bytes())
        built.append(destination)
    return built


def write_zip(files: list[Path], output_dir: Path, archive: Path) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        for path in files:
            bundle.write(path, path.relative_to(output_dir).as_posix())
    with ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise RuntimeError("ZIP повреждён")
        if "index.html" not in bundle.namelist():
            raise RuntimeError("index.html должен быть в корне ZIP")


def main() -> None:
    parser = argparse.ArgumentParser(description="Собрать статический ZIP для Спейса")
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=Path("var/space-site"))
    parser.add_argument("--zip", type=Path, default=Path("ContainerSpace.zip"))
    args = parser.parse_args()
    project_dir = args.project.resolve()
    output_dir = args.output.resolve()
    files = build_site(project_dir, output_dir)
    write_zip(files, output_dir, args.zip.resolve())
    print(f"Готово: {args.zip.resolve()} ({len(files)} файлов, index.html в корне)")


if __name__ == "__main__":
    main()
