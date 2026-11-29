"""scripts/build_extension.py - the store package is the approved one (B1.0, 2026-11-29)."""
import importlib.util
import json
import os
import shutil
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(tmp_path):
    src = tmp_path / "ext"
    shutil.copytree(os.path.join(ROOT, "tools", "b0-extension"), src)
    spec = importlib.util.spec_from_file_location("build_extension", os.path.join(ROOT, "scripts", "build_extension.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.SRC, m.DIST = str(src), str(tmp_path / "dist")
    return m, src


def test_the_real_extension_packs_with_only_its_own_files(tmp_path):
    m, _src = _load(tmp_path)
    names = zipfile.ZipFile(m.build()).namelist()
    assert "manifest.json" in names and "fill.js" in names and "icons/icon-128.png" in names
    assert not [n for n in names if n.endswith((".md", ".DS_Store"))]


@pytest.mark.parametrize("change, why", [
    (lambda m: m["host_permissions"].append("http://127.0.0.1/*"), "host_permissions"),
    (lambda m: m["permissions"].append("tabs"), "permissions"),
])
def test_a_wider_manifest_is_refused(tmp_path, change, why):
    m, src = _load(tmp_path)
    man = json.load(open(src / "manifest.json"))
    change(man)
    json.dump(man, open(src / "manifest.json", "w"))
    with pytest.raises(SystemExit) as e:
        m.build()
    assert why in str(e.value)


def test_remote_code_or_a_test_host_is_refused(tmp_path):
    m, src = _load(tmp_path)
    with open(src / "popup.js", "a") as f:
        f.write("\nconst api = 'https://web-production-1.up.railway.app'; eval('1');\n")
    with pytest.raises(SystemExit) as e:
        m.build()
    assert "test or local host" in str(e.value) and "remote or generated code" in str(e.value)
