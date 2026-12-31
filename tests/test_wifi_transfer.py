"""WiFi transfer: the firmware 1.8 socket protocol, against a fake device.

FakeDevice models what was observed on a real recorder (firmware 1.8, WiFi
firmware V9; see PROTOCOL.md):

  * APP&WIFIO raises the AP; WIFIS goes 3 -> 2, and 1 once a client joins.
  * The transfer socket listens while the AP is up, for a limited number of
    connections per AP session. On 1.8 that is two, after which it refuses
    until APP&WIFIC + APP&WIFIO restart the AP. On 1.7 (from a field report)
    it is one: the second connection is accepted and then reset before any
    data.
  * APP&U&<date>&<ts> answers MCU&U&<size>; APP&U&WIFI then answers
    MCU&U&WIFI and MCU&U&<size>, sends the file and the 10-byte end marker on
    the open connection, and reports MCU&OFF.

What these tests cannot show is that a real device still behaves this way;
they pin the client to the behaviour that was measured.
"""

import asyncio
import socket
import struct
import time
from types import SimpleNamespace

import pytest
from bleak.exc import BleakError

from pocket_libre.commands import PocketCommander, Recording, split_messages
from pocket_libre.hostwifi import parse_netsh_interfaces, split_terse, windows_profile
from pocket_libre.protocol import (
    END_MARKER,
    TRANSFER_PORT,
    WIFI_STATUS_CLIENT_JOINED,
    WIFI_STATUS_STARTING,
    WIFI_STATUS_WAITING_FOR_CLIENT,
)
from pocket_libre.wifi import (
    AccessPointError,
    ConnectionDroppedError,
    TransferResult,
    WifiSession,
    WifiTransferError,
    files_per_ap_session,
    receive_file,
)


def mp3(n: int) -> bytes:
    frame = b"\xff\xf3\x48\xc4" + bytes(range(140))
    return (frame * (n // len(frame) + 1))[:n]


FILES = {
    "20261003142550": mp3(885_788),
    "20261003141332": mp3(722_348)[::-1],
    "20261003160116": mp3(92_062),
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeDevice:
    def __init__(self, port: int, files: dict[str, bytes] = FILES, send_marker: bool = True,
                 firmware: str = "1.8"):
        self.port = port
        self.files = files
        self.send_marker = send_marker
        self.firmware = firmware
        self.per_session = files_per_ap_session(firmware)
        self.resets = 0
        self.status = 0
        self.server: asyncio.AbstractServer | None = None
        self.accepted = 0
        self.ap_starts = 0
        self.writer: asyncio.StreamWriter | None = None
        self.staged: bytes | None = None
        self.violations: list[str] = []
        self.sent: list[str] = []
        self.reply = None  # set by FakeCommander

    async def _serve(self, reader, writer):
        self.accepted += 1
        if self.firmware == "1.7" and self.accepted > self.per_session:
            self.resets += 1
            # Reset before any data: SO_LINGER 0 makes close() send an RST.
            sock = writer.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            writer.transport.abort()
            return
        self.writer = writer
        if self.firmware == "1.8" and self.accepted >= self.per_session:
            self.server.close()  # stops listening: further connects are refused
        try:
            await reader.read()  # until the client closes
        finally:
            if self.writer is writer:
                self.writer = None
            writer.close()

    async def handle(self, command: str) -> None:
        self.sent.append(command)
        if command == "WIFIO":
            self.status = WIFI_STATUS_STARTING
            self.accepted = 0
            self.ap_starts += 1
            self.server = await asyncio.start_server(self._serve, "127.0.0.1", self.port,
                                                     reuse_address=True)
            self.reply("MCU&WIFIO")
            self.status = WIFI_STATUS_WAITING_FOR_CLIENT
        elif command == "WIFI":
            self.reply("MCU&WIFI&PKT01_GREY_TEST&abcd1234")
        elif command == "WIFIS":
            self.reply(f"MCU&WIFIS&{self.status}")
        elif command == "WIFIC":
            if self.server:
                self.server.close()
            self.status = 0
            self.reply("MCU&WIFIC")
        elif command == "WPING":
            self.reply("MCU&WPING")
        elif command == "U&WIFI":
            if self.writer is None:
                if not self.resets:
                    self.violations.append("U&WIFI without an open connection")
                return
            self.reply("MCU&U&WIFIMCU&U&" + str(len(self.staged)))  # two in one notification
            self.writer.write(self.staged + (END_MARKER if self.send_marker else b""))
            # The client starts reading only after this simulated BLE write returns.
            # Leave the data queued so a small TCP send buffer cannot deadlock it.
            self.reply("MCU&OFF")
        elif command.startswith("U&"):
            _, _, ts = command.split("&")
            self.staged = self.files[ts]
            self.reply(f"MCU&U&{len(self.staged)}")


class SluggishDevice(FakeDevice):
    """Ignores the first `ignored` APP&WIFIO after an APP&WIFIC, as a 1.8
    recorder did right after a transfer was reset."""

    def __init__(self, port: int, ignored: int = 1, from_start: bool = False, **kw):
        super().__init__(port, **kw)
        self.ignored = ignored
        self.cycled = from_start

    async def handle(self, command: str) -> None:
        if command == "WIFIC":
            self.cycled = True
        elif command == "WIFIO" and self.cycled and self.ignored:
            self.ignored -= 1
            self.sent.append(command)
            return
        await super().handle(command)


class ResettingDevice(FakeDevice):
    """Resets the first `times` transfers after sending `sent_before_reset`
    bytes of each."""

    def __init__(self, port: int, sent_before_reset: int, times: int = 1,
                 rst: bool = True, **kw):
        super().__init__(port, **kw)
        self.sent_before_reset = sent_before_reset
        self.times = times
        self.rst = rst  # False: a clean close, as a reset reads on some platforms

    async def handle(self, command: str) -> None:
        if command == "U&WIFI" and self.resets < self.times and self.writer is not None:
            self.resets += 1
            self.sent.append(command)
            self.writer.write(self.staged[: self.sent_before_reset])
            await self.writer.drain()
            if self.rst:
                sock = self.writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                self.writer.transport.abort()
            else:
                self.writer.close()
            return
        await super().handle(command)


class FakeCommander(PocketCommander):
    """The real commander's message handling, with the device faked behind _write."""

    def __init__(self, device: FakeDevice):
        super().__init__("AA:BB:CC:DD:EE:FF")
        self.client = SimpleNamespace(is_connected=True)
        self.device = device
        device.reply = lambda text: self._on_response(0, bytearray(text.encode()))

    async def _write(self, command: str) -> None:
        await self.device.handle(command)

    async def start_audio_sink(self) -> None:
        pass

    async def stop_audio_sink(self) -> None:
        pass


class FakeHostWifi:
    def __init__(self, device: FakeDevice):
        self.device = device
        self.calls: list[str] = []

    async def setup(self):
        self.calls.append("setup")

    async def prepare(self, ssid, password):
        self.calls.append(f"prepare {ssid} {password}")

    async def join(self, ssid, deadline):
        self.calls.append("join")
        await asyncio.sleep(0.05)
        self.device.status = WIFI_STATUS_CLIENT_JOINED
        return True

    async def leave(self):
        self.calls.append("leave")

    async def restore(self):
        self.calls.append("restore")


def session_for(device, host_wifi, **kw):
    kw.setdefault("files_per_session", device.per_session)
    return WifiSession(FakeCommander(device), host_wifi, host="127.0.0.1", port=device.port,
                       heartbeat=0.05, status_interval=0.02, switch_delay=0.01,
                       first_byte_timeout=2, idle_timeout=2, ack_timeout=0.2, **kw)


@pytest.fixture(autouse=True)
def fast_cycle(monkeypatch):
    """WifiSession.cycle waits 2 s for the AP to go down; not needed here."""
    real_sleep = asyncio.sleep

    async def sleep(seconds, *args, **kwargs):
        return await real_sleep(min(seconds, 0.05), *args, **kwargs)

    monkeypatch.setattr("pocket_libre.wifi.asyncio.sleep", sleep)


# ── The session ─────────────────────────────────


@pytest.mark.asyncio
async def test_three_files_restart_the_ap_after_two(tmp_path):
    device = FakeDevice(free_port())
    host_wifi = FakeHostWifi(device)
    names = list(FILES)
    async with session_for(device, host_wifi) as session:
        results = [await session.download(Recording("2026-10-03", ts, 0), tmp_path / f"{ts}.mp3")
                   for ts in names]

    for ts, result in zip(names, results, strict=True):
        assert (tmp_path / f"{ts}.mp3").read_bytes() == FILES[ts]  # marker stripped
        assert result.marker_ok and result.size == len(FILES[ts])
    assert device.ap_starts == 2
    assert device.violations == []
    assert host_wifi.calls == ["setup", "prepare PKT01_GREY_TEST abcd1234", "join",
                               "leave", "join", "restore"]
    assert device.sent[-1] == "WIFIC"  # the AP is lowered on the way out
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.asyncio
async def test_switch_follows_the_file_request(tmp_path):
    """The app's order: U&<file> first, then U&WIFI — never the other way."""
    device = FakeDevice(free_port())
    async with session_for(device, FakeHostWifi(device)) as session:
        await session.download(Recording("2026-10-03", "20261003160116", 0), tmp_path / "a.mp3")
    commands = [c for c in device.sent if c not in ("WIFIS", "WPING")]
    assert commands == ["WIFIO", "WIFI", "U&2026-10-03&20261003160116", "U&WIFI", "WIFIC"]


@pytest.mark.asyncio
async def test_failure_still_lowers_the_ap_and_restores_wifi(tmp_path):
    device = FakeDevice(free_port())
    handle = device.handle

    async def silent_switch(command):  # the device never sends the file
        if command == "U&WIFI":
            device.sent.append(command)
            return
        await handle(command)

    device.handle = silent_switch
    host_wifi = FakeHostWifi(device)
    with pytest.raises(WifiTransferError):
        async with session_for(device, host_wifi) as session:
            session.first_byte_timeout = 0.2
            await session.download(Recording("2026-10-03", "20261003160116", 0), tmp_path / "a.mp3")
    assert "WIFIC" in device.sent
    assert host_wifi.calls[-1] == "restore"
    assert not (tmp_path / "a.mp3").exists() and not list(tmp_path.glob("*.part"))


@pytest.mark.asyncio
async def test_missing_marker_is_reported_but_keeps_the_file(tmp_path):
    device = FakeDevice(free_port(), send_marker=False)
    async with session_for(device, FakeHostWifi(device)) as session:
        result = await session.download(Recording("2026-10-03", "20261003160116", 0),
                                        tmp_path / "a.mp3")
    assert not result.marker_ok
    assert (tmp_path / "a.mp3").read_bytes() == FILES["20261003160116"]


@pytest.mark.asyncio
async def test_refused_connection_restarts_the_ap_for_the_next_file(tmp_path):
    """If the device stops listening early, the next file gets a fresh AP
    instead of waiting on the same dead port. The file itself is not retried."""
    device = FakeDevice(free_port())
    first, second = list(FILES)[:2]
    async with session_for(device, FakeHostWifi(device), connect_wait=0.2) as session:
        await session.download(Recording("2026-10-03", first, 0), tmp_path / "a.mp3")
        device.server.close()  # stops listening after one connection, not two
        with pytest.raises(WifiTransferError, match="did not accept"):
            await session.download(Recording("2026-10-03", second, 0), tmp_path / "b.mp3")
        await session.download(Recording("2026-10-03", second, 0), tmp_path / "b.mp3")
    assert device.ap_starts == 2
    assert (tmp_path / "b.mp3").read_bytes() == FILES[second]


@pytest.mark.asyncio
async def test_firmware_1_7_restarts_the_ap_for_every_file(tmp_path):
    device = FakeDevice(free_port(), firmware="1.7")
    names = list(FILES)
    async with session_for(device, FakeHostWifi(device)) as session:
        for ts in names:
            await session.download(Recording("2026-10-03", ts, 0), tmp_path / f"{ts}.mp3")
    for ts in names:
        assert (tmp_path / f"{ts}.mp3").read_bytes() == FILES[ts]
    assert device.ap_starts == 3 and device.resets == 0
    assert device.violations == []


@pytest.mark.asyncio
async def test_reset_before_any_data_retries_the_file_on_a_fresh_ap(tmp_path):
    """The 1.7 field report, and seen on 1.8 too: the device drops a transfer
    before sending any of it. The file is fetched again on a fresh AP.

    Checks what happened rather than the error text: depending on the
    platform, the reset reads as "connection lost" or as a close (#24)."""
    device = FakeDevice(free_port(), firmware="1.7")
    logs = []
    first, second = list(FILES)[:2]
    async with session_for(device, FakeHostWifi(device), files_per_session=2,
                           log=logs.append) as session:
        await session.download(Recording("2026-10-03", first, 0), tmp_path / "a.mp3")
        result = await session.download(Recording("2026-10-03", second, 0), tmp_path / "b.mp3")
    assert device.resets == 1 and device.ap_starts == 2
    assert result.size == len(FILES[second])
    assert (tmp_path / "b.mp3").read_bytes() == FILES[second]
    assert any("trying the file again" in line for line in logs)


@pytest.mark.asyncio
@pytest.mark.parametrize("rst", [True, False])
async def test_dropped_before_any_data_retries_the_file(tmp_path, rst):
    device = ResettingDevice(free_port(), sent_before_reset=0, rst=rst)
    ts = "20261003160116"
    async with session_for(device, FakeHostWifi(device)) as session:
        await session.download(Recording("2026-10-03", ts, 0), tmp_path / "a.mp3")
    assert device.resets == 1 and device.ap_starts == 2
    assert (tmp_path / "a.mp3").read_bytes() == FILES[ts]


@pytest.mark.asyncio
async def test_reset_mid_file_fails_the_file_without_a_retry(tmp_path):
    device = ResettingDevice(free_port(), sent_before_reset=1000)
    ts = "20261003160116"
    async with session_for(device, FakeHostWifi(device)) as session:
        with pytest.raises(WifiTransferError, match="at 1,000 of"):
            await session.download(Recording("2026-10-03", ts, 0), tmp_path / "a.mp3")
        assert not (tmp_path / "a.mp3").exists() and not list(tmp_path.glob("*.part"))
        await session.download(Recording("2026-10-03", ts, 0), tmp_path / "a.mp3")
    assert device.ap_starts == 2  # the next file still gets a fresh AP
    assert (tmp_path / "a.mp3").read_bytes() == FILES[ts]


@pytest.mark.asyncio
async def test_a_retry_that_is_also_dropped_raises(tmp_path):
    device = ResettingDevice(free_port(), sent_before_reset=0, times=2)
    async with session_for(device, FakeHostWifi(device)) as session:
        with pytest.raises(WifiTransferError, match="at 0 of"):
            await session.download(Recording("2026-10-03", "20261003160116", 0),
                                   tmp_path / "a.mp3")
    assert device.resets == 2
    assert device.sent.count("U&WIFI") == 2


@pytest.mark.asyncio
async def test_no_data_is_not_retried(tmp_path):
    device = FakeDevice(free_port())
    handle = device.handle

    async def silent_switch(command):  # the device never sends the file
        if command == "U&WIFI":
            device.sent.append(command)
            return
        await handle(command)

    device.handle = silent_switch
    async with session_for(device, FakeHostWifi(device)) as session:
        session.first_byte_timeout = 0.2
        with pytest.raises(WifiTransferError, match="no data"):
            await session.download(Recording("2026-10-03", "20261003160116", 0),
                                   tmp_path / "a.mp3")
    assert device.sent.count("U&WIFI") == 1
    assert device.ap_starts == 1


@pytest.mark.asyncio
async def test_a_local_write_failure_is_not_retried(tmp_path):
    """A full disk or a bad path fails the same way on a fresh AP."""
    device = FakeDevice(free_port())
    (tmp_path / "taken").write_text("a file, not a directory")
    async with session_for(device, FakeHostWifi(device)) as session:
        with pytest.raises(WifiTransferError, match="could not write"):
            await session.download(Recording("2026-10-03", "20261003160116", 0),
                                   tmp_path / "taken" / "a.mp3")
    assert device.sent.count("U&WIFI") == 1
    assert device.ap_starts == 1


@pytest.mark.asyncio
async def test_restart_tries_again_when_the_device_ignores_wifio(tmp_path):
    """Seen on 1.8 after a reset transfer: the WIFIO of the restart went
    unanswered, and the next restart worked."""
    device = SluggishDevice(free_port())
    host_wifi = FakeHostWifi(device)
    names = list(FILES)
    async with session_for(device, host_wifi) as session:
        for ts in names:
            await session.download(Recording("2026-10-03", ts, 0), tmp_path / f"{ts}.mp3")
    for ts in names:
        assert (tmp_path / f"{ts}.mp3").read_bytes() == FILES[ts]
    assert device.sent.count("WIFIO") == 3  # start, ignored, answered
    assert device.ap_starts == 2
    assert host_wifi.calls.count("leave") == 1  # one prompt to rejoin, not one per try


@pytest.mark.asyncio
async def test_first_raise_tries_again_when_the_device_ignores_wifio(tmp_path):
    device = SluggishDevice(free_port(), from_start=True)
    host_wifi = FakeHostWifi(device)
    ts = "20261003160116"
    async with session_for(device, host_wifi) as session:
        await session.download(Recording("2026-10-03", ts, 0), tmp_path / "a.mp3")
    assert (tmp_path / "a.mp3").read_bytes() == FILES[ts]
    assert [c for c in device.sent if c in ("WIFIO", "WIFIC")][:3] == ["WIFIO", "WIFIC", "WIFIO"]
    assert "leave" not in host_wifi.calls  # never on the AP, so nothing to leave


@pytest.mark.asyncio
async def test_restart_gives_up_after_its_tries(tmp_path):
    device = SluggishDevice(free_port(), ignored=99)
    names = list(FILES)
    async with session_for(device, FakeHostWifi(device)) as session:
        for ts in names[:2]:
            await session.download(Recording("2026-10-03", ts, 0), tmp_path / f"{ts}.mp3")
        with pytest.raises(AccessPointError, match="WIFIO"):
            await session.download(Recording("2026-10-03", names[2], 0), tmp_path / "c.mp3")
    assert device.sent.count("WIFIO") == 1 + 3  # start, then three tries
    assert device.sent.count("U&WIFI") == 2  # the third file was not tried twice


def test_files_per_ap_session_by_firmware():
    assert files_per_ap_session("1.8") == files_per_ap_session("1.8.0") == 2
    assert files_per_ap_session("1.7") == files_per_ap_session("1.7.2") == 1
    assert files_per_ap_session("1.3.3") == 1  # untested: the safe choice
    assert files_per_ap_session("1.80") == 1


# ── The command ─────────────────────────────────


class StubCommander:
    connected = True
    firmware = "1.8.0"

    def __init__(self, address):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def authenticate(self, key):
        return True

    async def get_firmware(self):
        return self.firmware

    async def get_battery(self):
        return 80

    async def list_all_recordings(self):
        return [Recording("2026-10-03", ts, 0) for ts in FILES]


def _flat(result) -> str:
    """The command's output with whitespace collapsed: the console wraps lines
    at 80 columns, and a long temp path moves where the breaks fall."""
    return " ".join(result.output.split())


def run_wifi_transfer(monkeypatch, tmp_path, second_download_fails=None,
                      firmware="1.8.0", args=(), sessions=None, fetched=None,
                      size=3):
    """Run the command over three recordings; the second download fails."""
    from click.testing import CliRunner

    from pocket_libre import cli as cli_module

    class StubSession:
        def __init__(self, cmd, host_wifi, log, files_per_session):
            self.cmd = cmd
            self.calls = 0
            if sessions is not None:
                sessions.append(files_per_session)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def download(self, rec, path, progress_callback=None):
            self.calls += 1
            if fetched is not None:
                fetched.append(rec.timestamp)
            if self.calls == 2 and second_download_fails:
                second_download_fails(self.cmd)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"mp3")
            return TransferResult(path, size, 1.0, True)

    monkeypatch.setattr(cli_module, "load_config", lambda: {})
    monkeypatch.setattr(StubCommander, "firmware", firmware)
    monkeypatch.setattr(cli_module, "PocketCommander", StubCommander)
    monkeypatch.setattr("pocket_libre.hostwifi.backend", lambda *a: object())
    monkeypatch.setattr("pocket_libre.wifi.WifiSession", StubSession)
    return CliRunner().invoke(cli_module.cli, [
        "wifi-transfer", "--address", "AA:BB:CC:DD:EE:FF", "--key", "k",
        "--output-dir", str(tmp_path), *args,
    ])


def _bleak_error(cmd):
    raise BleakError("Not connected")


def _silent_disconnect(cmd):
    cmd.connected = False  # replies stop: surfaces as a missing answer
    raise WifiTransferError("The device did not answer the file request (MCU&U).")


@pytest.mark.parametrize("fail", [_bleak_error, _silent_disconnect])
def test_lost_ble_link_stops_the_batch_and_still_summarises(monkeypatch, tmp_path, fail):
    result = run_wifi_transfer(monkeypatch, tmp_path, fail)
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Lost the BLE link" in result.output
    assert "1 recording(s) not attempted" in result.output
    assert "1 downloaded, 1 failed" in result.output
    assert len(list(tmp_path.rglob("*.mp3"))) == 1


def test_an_access_point_that_never_comes_back_stops_the_batch(monkeypatch, tmp_path):
    """cycle() already tried three times; the other files would only repeat it."""
    def fail(cmd):
        raise AccessPointError("The device did not acknowledge APP&WIFIO.")

    result = run_wifi_transfer(monkeypatch, tmp_path, fail)
    assert result.exit_code == 1
    assert "did not come back" in result.output
    assert "1 recording(s) not attempted" in result.output
    assert "1 downloaded, 1 failed" in result.output


@pytest.mark.parametrize("fail", [_bleak_error, _silent_disconnect])
def test_delete_after_is_skipped_once_the_ble_link_is_lost(monkeypatch, tmp_path, fail):
    from pocket_libre import cli as cli_module

    calls = []
    monkeypatch.setattr(cli_module, "_delete_downloaded", lambda *a, **kw: calls.append(a))
    result = run_wifi_transfer(monkeypatch, tmp_path, fail, args=("--delete-after",))
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert calls == []
    assert "Not deleting" in result.output


def test_delete_after_does_not_wait_when_nothing_was_downloaded(monkeypatch, tmp_path):
    from pocket_libre import cli as cli_module

    calls, sleeps = [], []
    monkeypatch.setattr(cli_module, "_delete_downloaded", lambda *a, **kw: calls.append(a))
    monkeypatch.setattr(cli_module.time, "sleep", sleeps.append)
    (tmp_path / "2026-10-03").mkdir()
    for ts in FILES:  # everything is downloaded already: the AP is never raised
        (tmp_path / "2026-10-03" / f"{ts}.mp3").write_bytes(b"mp3")
    result = run_wifi_transfer(monkeypatch, tmp_path, args=("--delete-after",))
    assert result.exit_code == 0, result.output
    assert len(calls) == 1 and sleeps == []


def test_delete_after_runs_after_a_clean_transfer(monkeypatch, tmp_path):
    from pocket_libre import cli as cli_module

    calls = []
    monkeypatch.setattr(cli_module, "_delete_downloaded", lambda *a, **kw: calls.append(a))
    monkeypatch.setattr(cli_module.time, "sleep", lambda s: None)
    result = run_wifi_transfer(monkeypatch, tmp_path, args=("--delete-after",))
    assert result.exit_code == 0, result.output
    assert len(calls) == 1


def test_transfer_error_with_the_link_up_moves_on(monkeypatch, tmp_path):
    def fail(cmd):
        raise WifiTransferError("no data")

    result = run_wifi_transfer(monkeypatch, tmp_path, fail)
    assert result.exit_code == 1
    assert "Lost the BLE link" not in result.output
    assert "2 downloaded, 1 failed" in result.output


@pytest.mark.parametrize("firmware, per_session", [("1.8.0", 2), ("1.7", 1)])
def test_files_per_session_follows_the_firmware(monkeypatch, tmp_path, firmware, per_session):
    sessions = []
    result = run_wifi_transfer(monkeypatch, tmp_path, firmware=firmware, sessions=sessions)
    assert result.exit_code == 0, result.output
    assert sessions == [per_session]


def test_already_downloaded_recordings_are_counted_in_one_line(monkeypatch, tmp_path):
    first = sorted(FILES)[0]
    (tmp_path / "2026-10-03").mkdir()
    (tmp_path / "2026-10-03" / f"{first}.mp3").write_bytes(b"mp3")
    result = run_wifi_transfer(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    assert "2 recording(s) to download (1 already downloaded)" in _flat(result)
    assert "skipping" not in _flat(result)


def test_everything_downloaded_says_so_once(monkeypatch, tmp_path):
    (tmp_path / "2026-10-03").mkdir()
    for ts in FILES:
        (tmp_path / "2026-10-03" / f"{ts}.mp3").write_bytes(b"mp3")
    result = run_wifi_transfer(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    assert ("3 recording(s) to consider, all already downloaded "
            "(use --overwrite to download again).") in _flat(result)


def test_since_that_matches_nothing_says_so(monkeypatch, tmp_path):
    result = run_wifi_transfer(monkeypatch, tmp_path, args=("--since", "2099-01-01"))
    assert result.exit_code == 0, result.output
    assert "No recordings from 2099-01-01 on (3 on the device)." in _flat(result)


def test_an_empty_device_says_so(monkeypatch, tmp_path):
    async def nothing(self):
        return []

    monkeypatch.setattr(StubCommander, "list_all_recordings", nothing)
    result = run_wifi_transfer(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    assert "No recordings on the device." in _flat(result)


def test_existing_single_recording_claims_nothing_about_the_device(monkeypatch, tmp_path):
    target = tmp_path / "one.mp3"
    target.write_bytes(b"mp3")
    result = run_wifi_transfer(monkeypatch, tmp_path, args=(
        "--date", "2026-10-03", "--timestamp", "20261003142550", "--output", str(target)))
    assert result.exit_code == 0, result.output
    assert "already exists (use --overwrite" in _flat(result)
    assert "device" not in _flat(result).split("already exists")[1]


def test_untested_firmware_needs_force_and_gets_one_file_per_session(monkeypatch, tmp_path):
    result = run_wifi_transfer(monkeypatch, tmp_path, firmware="1.3.3")
    assert result.exit_code != 0 and "--force" in _flat(result)

    sessions = []
    result = run_wifi_transfer(monkeypatch, tmp_path, firmware="1.3.3", args=["--force"],
                               sessions=sessions)
    assert result.exit_code == 0, result.output
    assert sessions == [1]


# ── receive_file ────────────────────────────────


def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    if eof:
        reader.feed_eof()
    return reader


@pytest.mark.asyncio
async def test_receive_file_splits_the_marker_off(tmp_path):
    body = mp3(5000)
    ok = await receive_file(_reader(body + END_MARKER), len(body), tmp_path / "f.mp3")
    assert ok and (tmp_path / "f.mp3").read_bytes() == body


@pytest.mark.asyncio
async def test_receive_file_rejects_a_short_transfer(tmp_path):
    with pytest.raises(WifiTransferError, match="closed the connection"):
        await receive_file(_reader(mp3(100)), 5000, tmp_path / "f.mp3")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_receive_file_times_out_without_data(tmp_path):
    with pytest.raises(WifiTransferError, match="no data"):
        await receive_file(_reader(b"", eof=False), 10, tmp_path / "f.mp3", first_byte_timeout=0.1)
    assert list(tmp_path.iterdir()) == []


class ScriptedReader:
    """read() returns these chunks in turn, raising any that are exceptions."""

    def __init__(self, *steps):
        self.steps = list(steps)

    async def read(self, n=-1):
        step = self.steps.pop(0) if self.steps else b""
        if isinstance(step, BaseException):
            raise step
        return step


@pytest.mark.asyncio
async def test_receive_file_turns_a_reset_into_a_transfer_error(tmp_path):
    reader = ScriptedReader(mp3(100), ConnectionResetError(104, "Connection reset by peer"))
    with pytest.raises(WifiTransferError, match="connection lost at 100 of 5,000"):
        await receive_file(reader, 5000, tmp_path / "f.mp3")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_receive_file_keeps_a_complete_file_reset_before_the_marker(tmp_path):
    body = mp3(5000)
    reader = ScriptedReader(body, ConnectionResetError(104, "Connection reset by peer"))
    assert await receive_file(reader, len(body), tmp_path / "f.mp3") is False
    assert (tmp_path / "f.mp3").read_bytes() == body


def _reset_behind(data: bytes) -> asyncio.StreamReader:
    """A real StreamReader holding `data` with a reset stored behind it.

    This is the ordering CPython produces when the device sends the last of
    the file and then resets the connection: feed_data() fills the buffer,
    the reset records an exception, and read() raises it before handing back
    the bytes that arrived first (issue #16).
    """
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.set_exception(ConnectionResetError(104, "Connection reset by peer"))
    return reader


@pytest.mark.asyncio
async def test_receive_file_keeps_a_file_buffered_behind_a_reset(tmp_path):
    body = mp3(5000)
    # No marker: the reset landed right after the last data byte.
    assert await receive_file(_reset_behind(body), len(body), tmp_path / "f.mp3") is False
    assert (tmp_path / "f.mp3").read_bytes() == body


@pytest.mark.asyncio
async def test_receive_file_recovers_the_marker_from_behind_a_reset(tmp_path):
    body = mp3(5000)
    reader = _reset_behind(body + END_MARKER)
    assert await receive_file(reader, len(body), tmp_path / "f.mp3") is True
    assert (tmp_path / "f.mp3").read_bytes() == body


@pytest.mark.asyncio
async def test_receive_file_still_fails_when_the_buffer_is_short(tmp_path):
    # Draining the buffer must not turn an incomplete transfer into a success.
    # 100 bytes did arrive, so this is "part way through" and not retryable —
    # before the buffer was drained it looked like "no data at all".
    with pytest.raises(WifiTransferError, match="connection lost at 100 of 5,000"):
        await receive_file(_reset_behind(mp3(100)), 5000, tmp_path / "f.mp3")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_receive_file_still_reports_a_reset_before_any_data_as_retryable(tmp_path):
    # The firmware 1.7 case: accepted, then reset with nothing sent. Draining
    # an empty buffer must leave this classified as retryable.
    with pytest.raises(ConnectionDroppedError, match="connection lost at 0 of 5,000"):
        await receive_file(_reset_behind(b""), 5000, tmp_path / "f.mp3")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_receive_file_turns_a_local_write_error_into_a_transfer_error(tmp_path):
    (tmp_path / "taken").write_text("a file, not a directory")
    with pytest.raises(WifiTransferError, match="could not write"):
        await receive_file(_reader(mp3(100)), 100, tmp_path / "taken" / "f.mp3")


# ── Protocol details ────────────────────────────


def test_split_messages_handles_concatenated_replies():
    assert split_messages("MCU&WIFIOMCU&OFF") == ["MCU&WIFIO", "MCU&OFF"]
    assert split_messages("MCU&U&123\0\0") == ["MCU&U&123"]


@pytest.mark.asyncio
async def test_wait_for_message_sees_replies_after_the_mark():
    device = FakeDevice(free_port())
    cmd = FakeCommander(device)
    device.reply("MCU&OFF")  # before the mark: ignored
    since = cmd.mark()
    asyncio.get_running_loop().call_later(0.05, device.reply, "MCU&U&WIFIMCU&OFF")
    assert await cmd.wait_for_message("OFF", since, timeout=1) == ""
    assert await cmd.wait_for_message("U", since, timeout=0.1, accept=str.isdigit) is None


def test_status_codes_match_observed_order():
    """3 right after WIFIO, 2 waiting for a client, 1 once a client joined."""
    assert (WIFI_STATUS_STARTING, WIFI_STATUS_WAITING_FOR_CLIENT, WIFI_STATUS_CLIENT_JOINED) == (3, 2, 1)
    assert TRANSFER_PORT == 8475
    assert END_MARKER == bytes.fromhex("ba5a028f04ba5a028f04")


# ── Host WiFi helpers ───────────────────────────


def test_split_terse_unescapes_colons():
    assert split_terse(r"Home\:Net:1234:802-11-wireless:wlan0") == \
        ["Home:Net", "1234", "802-11-wireless", "wlan0"]


def test_netsh_parsing_english_and_german():
    en = "    Name                   : Wi-Fi\n    State                  : connected\n" \
         "    SSID                   : Home\n    Profile                : Home\n"
    de = "    Name                   : WLAN\n    Status                 : Verbunden\n" \
         "    SSID                   : Zuhause\n    Profil                 : Zuhause\n"
    assert parse_netsh_interfaces(en) == [{"name": "Wi-Fi", "state": "connected",
                                           "ssid": "Home", "profile": "Home"}]
    assert parse_netsh_interfaces(de)[0]["profile"] == "Zuhause"


def test_windows_profile_is_hidden_and_escaped():
    xml = windows_profile("A&B", "p<w>")
    assert "<name>A&amp;B</name>" in xml and "p&lt;w&gt;" in xml
    assert "<nonBroadcast>true</nonBroadcast>" in xml


def test_wifi_transfer_records_the_size_of_each_download(monkeypatch, tmp_path):
    """delete --downloaded only trusts a copy whose size its download recorded."""
    import json

    from pocket_libre.commands import DOWNLOADS_FILE

    result = run_wifi_transfer(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    copies = list(tmp_path.glob("*/*.mp3"))
    assert copies
    book = json.loads((copies[0].parent / DOWNLOADS_FILE).read_text())
    # The stub device lists every recording with duration 0 and sends 3 bytes.
    assert book == {p.name: {"size": 3, "duration_s": 0} for p in copies}


def audio_frames(audio):
    frames = bytearray()
    for seq, start in enumerate(range(0, len(audio), 503), 1):
        block = audio[start:start + 503]
        frames.extend(struct.pack(">HH", len(block) + 2, seq))
        frames.extend(block)
        frames.extend(sum(block).to_bytes(3, "big"))
    return bytes(frames)


@pytest.mark.parametrize("version", ["V3", "V11", "V12", "V9"])
async def test_prefixed_status_session(tmp_path, version):
    class PrefixedDevice(FakeDevice):
        async def handle(self, command):
            if command == "WIFIS":
                self.reply(f"MCU&WIFIS&0&{self.status}")
            elif command == "WF":
                self.reply(f"MCU&WF&{version}")
            elif command == "U&WIFI" and version in ("V3", "V11", "V12"):
                self.staged = audio_frames(self.staged)
                await super().handle(command)
            else:
                await super().handle(command)

    ts = "20261003142550"
    device = PrefixedDevice(free_port(), files={ts: mp3(22070)}, send_marker=version == "V9")
    target = tmp_path / "test.mp3"
    messages = []
    async with session_for(device, FakeHostWifi(device), ready_timeout=2, log=messages.append) as session:
        result = await session.download(Recording("2026-10-03", ts, 0), target)
    assert result.marker_ok is (None if version in ("V3", "V11", "V12") else True)
    assert target.read_bytes() == device.files[ts]
    assert any("Unverified WiFi firmware" in msg and version in msg for msg in messages) == (version == "V9")


@pytest.mark.parametrize("fault", ["checksum", "order", "length", "short", "overrun"])
async def test_invalid_frame_preserves_previous_download(tmp_path, fault):
    audio = mp3(600)
    data = bytearray(audio_frames(audio))
    if fault == "short":
        data.pop()
    elif fault == "overrun":
        audio = audio[:-1]
    else:
        data[{"checksum": -1, "order": 513, "length": 0}[fault]] ^= 1
    target = tmp_path / "test.mp3"
    target.write_bytes(b"existing")
    with pytest.raises(WifiTransferError):
        await receive_file(_reader(bytes(data)), len(audio), target, framed_audio=True)
    assert target.read_bytes() == b"existing"
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("truncate", [False, True])
async def test_framed_reset_cannot_save_unverified_buffer(tmp_path, truncate):
    # Unlike raw audio, any pending framed bytes include metadata and must
    # not replace a verified copy, even if their count reaches the audio size.
    audio = mp3(600)
    framed = audio_frames(audio)
    if truncate:
        framed = framed[:-1]
    target = tmp_path / "f.mp3"
    target.write_bytes(b"existing")
    with pytest.raises(ConnectionDroppedError, match="connection lost at 0 of 600"):
        await receive_file(_reset_behind(framed), len(audio), target, framed_audio=True)
    assert target.read_bytes() == b"existing"
    assert not list(tmp_path.glob("*.part"))


async def test_framed_reset_after_verified_frame_keeps_existing_file(tmp_path):
    audio = mp3(600)
    data = audio_frames(audio)

    class ResetAfterFirstFrame(asyncio.StreamReader):
        async def readexactly(self, n):
            result = await super().readexactly(n)
            # A full first frame has passed the reader; the reset arrives
            # before the next frame is read, leaving raw bytes buffered.
            if n == 503 + 3:
                self.set_exception(ConnectionResetError(104, "Connection reset by peer"))
            return result

    reader = ResetAfterFirstFrame()
    reader.feed_data(data)
    target = tmp_path / "f.mp3"
    target.write_bytes(b"existing")
    with pytest.raises(WifiTransferError, match="connection lost at 503 of 600") as caught:
        await receive_file(reader, len(audio), target, framed_audio=True)
    assert not isinstance(caught.value, ConnectionDroppedError)
    assert target.read_bytes() == b"existing"
    assert not list(tmp_path.glob("*.part"))


def test_wifi_transfer_keeps_a_zero_byte_transfer_unverified(monkeypatch, tmp_path):
    """A transfer the device announced as 0 bytes was checked against nothing,
    so recording it would let `delete` treat the empty file as a copy (#32)."""
    import json

    from pocket_libre.commands import DOWNLOADS_FILE, needs_download

    result = run_wifi_transfer(monkeypatch, tmp_path, size=0)
    assert result.exit_code == 0, result.output
    copies = list(tmp_path.glob("*/*.mp3"))
    assert copies
    book = json.loads((copies[0].parent / DOWNLOADS_FILE).read_text())
    assert book == {p.name: {"verified": False} for p in copies}
    assert all(needs_download(p) for p in copies)  # fetched again next run


def test_wifi_transfer_of_one_recording_writes_no_manifest(monkeypatch, tmp_path):
    """A single --output goes wherever the user asked, and `delete` only reads
    records under <output dir>/<date>/, so recording there is misleading (#32)."""
    from pocket_libre.commands import DOWNLOADS_FILE

    out = tmp_path / "elsewhere" / "one.mp3"
    result = run_wifi_transfer(monkeypatch, tmp_path, args=(
        "--date", "2026-10-03", "--timestamp", "20261003142550",
        "--output", str(out),
    ))
    assert result.exit_code == 0, result.output
    assert out.exists()
    assert not (out.parent / DOWNLOADS_FILE).exists()
    assert list(tmp_path.rglob(DOWNLOADS_FILE)) == []


# ── macOS: networksetup (issue #17) ─────────────


HARDWARE_PORTS = """Hardware Port: Ethernet
Device: en3
Ethernet Address: 00:11:22:33:44:55

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 66:77:88:99:aa:bb

Hardware Port: Wi-Fi
Device: en1
Ethernet Address: cc:dd:ee:ff:00:11

VLAN Configurations
"""


def test_the_wifi_device_is_found_and_is_not_assumed_to_be_en0():
    from pocket_libre.hostwifi import parse_hardware_ports, wifi_device

    assert wifi_device(HARDWARE_PORTS) == "en1"
    assert {p["port"] for p in parse_hardware_ports(HARDWARE_PORTS)} == {
        "Ethernet", "Thunderbolt Bridge", "Wi-Fi"}


def test_an_older_mac_calls_the_port_airport():
    from pocket_libre.hostwifi import wifi_device

    assert wifi_device("Hardware Port: AirPort\nDevice: en0\n") == "en0"
    assert wifi_device("Hardware Port: Ethernet\nDevice: en0\n") is None


def test_the_current_network_is_read_or_absent():
    from pocket_libre.hostwifi import parse_current_network

    assert parse_current_network("Current Wi-Fi Network: Home Net\n") == "Home Net"
    assert parse_current_network("You are not associated with an AirPort network.\n") is None


def _mac_backend(monkeypatch, calls, results, on_ap=None):
    """A macOS backend whose `networksetup` calls are recorded and answered
    from `results` (keyed by the subcommand), and whose view of the subnet is
    `on_ap` (a list consumed per check, or None for never joined)."""
    from pocket_libre import hostwifi

    async def fake_run(*args, timeout=30.0):
        calls.append(args)
        return results.get(args[1], hostwifi.Result(0, "", ""))

    monkeypatch.setattr(hostwifi, "run", fake_run)
    monkeypatch.setattr(hostwifi.asyncio, "sleep", _no_sleep)
    host = hostwifi.Networksetup("192.168.4.1", None, lambda kind, text: None)
    states = list(on_ap or [])
    monkeypatch.setattr(host, "on_ap", lambda: states.pop(0) if states else None)
    return host


async def _no_sleep(seconds):
    return None


@pytest.mark.asyncio
async def test_setup_finds_the_interface_and_remembers_the_network(monkeypatch):
    from pocket_libre.hostwifi import Result

    calls = []
    host = _mac_backend(monkeypatch, calls, {
        "-listallhardwareports": Result(0, HARDWARE_PORTS, ""),
        "-getairportnetwork": Result(0, "Current Wi-Fi Network: Home Net\n", ""),
    })
    await host.setup()

    assert host.iface == "en1"
    assert host.original == "Home Net"
    assert ("networksetup", "-getairportnetwork", "en1") in calls


@pytest.mark.asyncio
async def test_setup_explains_itself_when_there_is_no_wifi_port(monkeypatch):
    from pocket_libre.hostwifi import HostWifiError, Result

    host = _mac_backend(monkeypatch, [], {
        "-listallhardwareports": Result(0, "Hardware Port: Ethernet\nDevice: en3\n", ""),
    })
    with pytest.raises(HostWifiError, match="No Wi-Fi interface"):
        await host.setup()


@pytest.mark.asyncio
async def test_joining_issues_setairportnetwork_once(monkeypatch):
    """Re-issuing the join while the AP was starting broke transfers in the
    field, so one success must not be followed by another attempt."""
    calls = []
    host = _mac_backend(monkeypatch, calls, {}, on_ap=[None, "192.168.4.2"])
    host.iface, host.password = "en1", "secret12"

    assert await host.join("PKT01_AP", time.monotonic() + 30) is True
    joins = [c for c in calls if c[1] == "-setairportnetwork"]
    assert joins == [("networksetup", "-setairportnetwork", "en1", "PKT01_AP", "secret12")]


@pytest.mark.asyncio
async def test_joining_does_not_run_the_command_when_already_on_the_subnet(monkeypatch):
    calls = []
    host = _mac_backend(monkeypatch, calls, {}, on_ap=["192.168.4.2"])
    host.iface, host.password = "en1", "secret12"

    assert await host.join("PKT01_AP", time.monotonic() + 30) is True
    assert calls == []


@pytest.mark.asyncio
async def test_a_failed_join_waits_before_trying_again(monkeypatch):
    """A retry is allowed, but not every few seconds: that is what made the
    1.7 transfers fail."""
    from pocket_libre import hostwifi
    from pocket_libre.hostwifi import Result

    calls, slept = [], []
    host = _mac_backend(monkeypatch, calls, {
        "-setairportnetwork": Result(1, "", "Could not find network PKT01_AP."),
    })
    host.iface, host.password = "en1", "secret12"
    # Shortened so the test doesn't wait out a real pause; that the pause is
    # long in production is asserted separately below.
    host.REJOIN_PAUSE = 0.01

    async def record_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(hostwifi.asyncio, "sleep", record_sleep)

    assert await host.join("PKT01_AP", time.monotonic() + 0.08) is False
    assert len([c for c in calls if c[1] == "-setairportnetwork"]) >= 2
    assert slept == [host.REJOIN_PAUSE] * len(slept), slept
    # The field report's rule: not "every few seconds".
    assert hostwifi.Networksetup.REJOIN_PAUSE >= 5.0


@pytest.mark.asyncio
async def test_leaving_runs_nothing(monkeypatch):
    """The AP going down drops this machine; recent macOS has no unprivileged
    disconnect."""
    calls = []
    host = _mac_backend(monkeypatch, calls, {})
    host.iface = "en1"
    await host.leave()
    assert calls == []


@pytest.mark.asyncio
async def test_restore_rejoins_by_name_and_tolerates_error_3900(monkeypatch):
    """The 1.7 run saw -3900 here and macOS rejoined by itself anyway."""
    from pocket_libre.hostwifi import Result

    calls = []
    host = _mac_backend(monkeypatch, calls, {
        "-setairportnetwork": Result(1, "", "Error: -3900"),
    })
    host.iface, host.original = "en1", "Home Net"

    await host.restore()  # must not raise
    assert ("networksetup", "-setairportnetwork", "en1", "Home Net") in calls


@pytest.mark.asyncio
async def test_restore_does_nothing_when_nothing_was_joined(monkeypatch):
    calls = []
    host = _mac_backend(monkeypatch, calls, {})
    host.iface, host.original = "en1", None
    await host.restore()
    assert calls == []


def test_macos_picks_the_networksetup_backend(monkeypatch):
    from pocket_libre import hostwifi

    monkeypatch.setattr(hostwifi, "IS_WINDOWS", False)
    monkeypatch.setattr(hostwifi, "IS_MACOS", True)
    monkeypatch.setattr(hostwifi.sys, "platform", "darwin")
    chosen = hostwifi.backend("auto", "192.168.4.1", None, lambda *a: None)
    assert isinstance(chosen, hostwifi.Networksetup)
    # manual stays available everywhere
    assert isinstance(hostwifi.backend("manual", "192.168.4.1", None, lambda *a: None),
                      hostwifi.Manual)
