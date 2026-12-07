"""CLI behaviour for the usb command, with the BLE commander faked out."""

import pytest
from click.testing import CliRunner

from pocket_libre import cli as cli_module


class FakeCommander:
    """Stands in for PocketCommander; records which USB calls were made."""

    def __init__(self, auth_ok=True, set_state=None, get_state=None):
        self.auth_ok = auth_ok
        self.set_state = set_state
        self.get_state = get_state
        self.calls = []

    def __call__(self, address):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def authenticate(self, session_key):
        return self.auth_ok

    async def set_usb(self, enabled):
        self.calls.append(("set", enabled))
        return self.set_state

    async def get_usb(self):
        self.calls.append(("get",))
        return self.get_state


@pytest.fixture
def run_usb(monkeypatch):
    monkeypatch.setattr(cli_module, "load_config", lambda: {})

    def _run(fake, *args):
        monkeypatch.setattr(cli_module, "PocketCommander", fake)
        return CliRunner().invoke(
            cli_module.cli,
            ["usb", *args, "--address", "AA:BB:CC:DD:EE:FF", "--key", "00" * 16],
        )

    return _run


def test_usb_auth_failure_exits_nonzero(run_usb):
    fake = FakeCommander(auth_ok=False)
    result = run_usb(fake, "on")
    assert result.exit_code == 1
    assert "Authentication failed" in result.output
    assert fake.calls == []


def test_usb_on_uses_state_from_set_reply(run_usb):
    fake = FakeCommander(set_state=True)
    result = run_usb(fake, "on")
    assert result.exit_code == 0
    assert fake.calls == [("set", True)]
    assert "USB mass storage: on" in result.output


def test_usb_set_falls_back_to_get_when_reply_has_no_state(run_usb):
    fake = FakeCommander(set_state=None, get_state=False)
    result = run_usb(fake, "off")
    assert result.exit_code == 0
    assert fake.calls == [("set", False), ("get",)]
    assert "USB mass storage: off" in result.output


def test_usb_set_reports_mismatch(run_usb):
    fake = FakeCommander(set_state=False)
    result = run_usb(fake, "on")
    assert result.exit_code == 1
    assert "did not switch USB on" in result.output


def test_usb_status_only_queries(run_usb):
    fake = FakeCommander(get_state=True)
    result = run_usb(fake)
    assert result.exit_code == 0
    assert fake.calls == [("get",)]


def test_usb_status_unknown_exits_nonzero(run_usb):
    fake = FakeCommander(get_state=None)
    result = run_usb(fake, "status")
    assert result.exit_code == 1
    assert "did not report a USB state" in result.output


class FakeRecordCommander:
    """Stands in for PocketCommander for record and status CLI tests."""

    def __init__(
        self,
        auth_ok=True,
        state=0,
        mode="CALL",
        active=None,
        start_name="PH261207223352",
        pause_ok=True,
        resume_ok=True,
        stop_ok=True,
    ):
        self.auth_ok = auth_ok
        self._state = state
        self._mode = mode
        self.active_recording = active
        self.start_name = start_name
        self.pause_ok = pause_ok
        self.resume_ok = resume_ok
        self.stop_ok = stop_ok
        self.calls = []

    def __call__(self, address):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def authenticate(self, session_key):
        return self.auth_ok

    async def get_battery(self):
        return 92

    async def get_firmware(self):
        return "1.8"

    async def get_storage(self):
        return 2, 59636

    async def get_state(self):
        self.calls.append("get_state")
        return self._state

    async def get_recording_mode(self):
        self.calls.append("get_recording_mode")
        return self._mode

    async def set_time(self):
        return True

    async def start_recording(self):
        self.calls.append("start")
        return self.start_name

    async def pause_recording(self):
        self.calls.append("pause")
        return self.pause_ok

    async def resume_recording(self):
        self.calls.append("resume")
        return self.resume_ok

    async def stop_recording(self):
        self.calls.append("stop")
        return self.stop_ok


@pytest.fixture
def run_record(monkeypatch):
    monkeypatch.setattr(cli_module, "load_config", lambda: {})

    def _run(fake, *args):
        monkeypatch.setattr(cli_module, "PocketCommander", fake)
        return CliRunner().invoke(
            cli_module.cli,
            ["record", *args, "--address", "AA:BB:CC:DD:EE:FF", "--key", "00" * 16],
        )

    return _run


def test_record_start_prints_name(run_record):
    fake = FakeRecordCommander(start_name="PH261207223352")
    result = run_record(fake, "start")
    assert result.exit_code == 0
    assert fake.calls == ["start"]
    assert "PH261207223352" in result.output


def test_record_pause_resume_stop(run_record):
    for action, expected in [
        ("pause", "Recording paused"),
        ("resume", "Recording resumed"),
        ("stop", "Recording stopped"),
    ]:
        fake = FakeRecordCommander()
        result = run_record(fake, action)
        assert result.exit_code == 0
        assert fake.calls == [action]
        assert expected in result.output


def test_record_stop_failure_exits_nonzero(run_record):
    fake = FakeRecordCommander(stop_ok=False)
    result = run_record(fake, "stop")
    assert result.exit_code == 1


def test_record_status_shows_paused_mode_and_active(run_record):
    from pocket_libre.commands import ActiveRecording

    fake = FakeRecordCommander(
        state=2,
        mode="CALL",
        active=ActiveRecording(name="PH261207223429", elapsed_s=28),
    )
    result = run_record(fake)
    assert result.exit_code == 0
    assert "Paused" in result.output
    assert "Call" in result.output
    assert "PH261207223429 (28s)" in result.output


def test_status_shows_paused_mode_and_active(monkeypatch):
    from pocket_libre.commands import ActiveRecording

    monkeypatch.setattr(cli_module, "load_config", lambda: {})
    fake = FakeRecordCommander(
        state=2,
        mode="CON",
        active=ActiveRecording(name="20261207222713", elapsed_s=15),
    )
    monkeypatch.setattr(cli_module, "PocketCommander", fake)
    result = CliRunner().invoke(
        cli_module.cli,
        ["status", "--address", "AA:BB:CC:DD:EE:FF", "--key", "00" * 16],
    )
    assert result.exit_code == 0
    assert "Paused" in result.output
    assert "Conversation" in result.output
    assert "20261207222713 (15s)" in result.output
