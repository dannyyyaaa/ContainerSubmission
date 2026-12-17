from pathlib import Path
from zipfile import ZipFile

from tools.build_space import SITE_FILES, build_site, write_zip


ROOT = Path(__file__).resolve().parents[1]


def test_build_site_has_flat_complete_static_bundle(tmp_path):
    output = tmp_path / "site"
    files = build_site(ROOT, output)
    assert {path.name for path in files} == set(SITE_FILES)
    assert (output / "index.html").is_file()
    index = (output / "index.html").read_text(encoding="utf-8")
    assert 'src="site.js"' in index
    assert 'src="offline.html"' in index
    assert 'href="/__space/backend/login"' in index
    assert "http://" not in index
    assert "var/accounts" not in index


def test_write_zip_places_index_at_root_and_checks_archive(tmp_path):
    output = tmp_path / "site"
    files = build_site(ROOT, output)
    archive = tmp_path / "ContainerSpace.zip"
    write_zip(files, output, archive)
    with ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert set(bundle.namelist()) == set(SITE_FILES)
        assert "index.html" in bundle.namelist()
        assert all("/" not in name for name in bundle.namelist())
