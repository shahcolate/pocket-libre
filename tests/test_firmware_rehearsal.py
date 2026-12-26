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


def test_rejects_package_with_matching_prefix_and_trailing_bytes(tmp_path):
    script = runpy.run_path(str(SCRIPT))
    prefix = b"x" * 1_000_000
    path = tmp_path / "oversized"
    path.write_bytes(prefix + b"unexpected trailer")
    with pytest.raises(ValueError, match="exceeds"):
        script["checked"](path, "test", sha256(prefix).hexdigest())


def test_accepts_complete_package_at_size_limit(tmp_path):
    script = runpy.run_path(str(SCRIPT))
    data = b"x" * 1_000_000
    path = tmp_path / "complete"
    path.write_bytes(data)
    assert script["checked"](path, "test", sha256(data).hexdigest()) == data


@pytest.mark.parametrize("component", ["main", "wifi"])
def test_loads_sibling_runner_outside_script_directory(
    tmp_path, monkeypatch, capsys, component
):
    # A copied launcher and inert stub prove import resolution without
    # importing Unicorn or executing any receiver firmware.
    script_path = tmp_path / SCRIPT.name
    script_path.write_bytes(SCRIPT.read_bytes())
    (tmp_path / f"{component}_receiver.py").write_text(
        'def run(receiver, update):\n'
        '    assert receiver == b"receiver"\n'
        '    assert update == b"update"\n'
        '    print("stub runner called")\n'
    )
    script = runpy.run_path(str(script_path))
    releases = []
    paths = []
    for name in ("receiver", "update"):
        data = name.encode()
        releases.append((name, sha256(data).hexdigest()))
        path = tmp_path / name
        path.write_bytes(data)
        paths.append(str(path))
    monkeypatch.setitem(script["RELEASES"], component, releases)
    monkeypatch.setattr(sys, "argv", [str(script_path), component, *paths])
    assert str(tmp_path) not in sys.path
    script["main"]()
    assert "stub runner called" in capsys.readouterr().out
