"""Exercise offline package checks without firmware, a recorder or Unicorn."""

import runpy
import sys
from hashlib import sha256
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "firmware" / "rehearse.py"


@pytest.mark.parametrize("component", ["main", "wifi"])
@pytest.mark.parametrize("bad_file", ["receiver", "update"])
def test_rejects_changed_package_before_emulation(
    tmp_path, monkeypatch, capsys, component, bad_file
):
    script = runpy.run_path(str(SCRIPT))
    releases = []
    paths = []
    for name in ("receiver", "update"):
        data = name.encode()
        releases.append((name, sha256(data).hexdigest()))
        path = tmp_path / name
        path.write_bytes(data + b"!" if name == bad_file else data)
        paths.append(str(path))
    monkeypatch.setitem(script["RELEASES"], component, releases)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), component, *paths])
    with pytest.raises(SystemExit) as exc:
        script["main"]()
    assert exc.value.code == 2
    assert f"Expected stock {bad_file} package" in capsys.readouterr().err
