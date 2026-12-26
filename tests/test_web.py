"""Web API path safety and secret masking."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pocket_libre.commands import Recording, save_recording
from pocket_libre.web import app as webapp


@pytest.fixture
def out_root(tmp_path, monkeypatch):
    """Point the app at a temp output directory with one recording in it."""
    root = tmp_path / "Pocket Libre"
    (root / "2026-03-28").mkdir(parents=True)
    (root / "2026-03-28" / "20260328001919_transcript.txt").write_text("[00:00] A: hi")
    (root / "2026-03-28" / "20260328001919_summary.md").write_text("# Summary")
    (root / "2026-03-28" / "20260328001919.mp3").write_bytes(b"\xff\xf3fake")

    # A file the traversal tests try to reach, one level above the root.
    (tmp_path / "secret_transcript.txt").write_text("SHOULD NOT BE SERVED")
    (tmp_path / "secret.mp3").write_bytes(b"SHOULD NOT BE SERVED")

    monkeypatch.setattr(webapp, "load_config", lambda: {})
    monkeypatch.setattr(webapp, "get_output_dir", lambda config, cli_value=None: str(root))
    return root


@pytest.fixture
def client(out_root):
    return TestClient(webapp.app)


# ── Happy path ──────────────────────────────────


def test_serves_a_real_transcript(client):
    r = client.get("/api/local/2026-03-28/20260328001919/transcript")
    assert r.status_code == 200
    assert "hi" in r.text


def test_serves_a_real_summary(client):
    assert client.get("/api/local/2026-03-28/20260328001919/summary").status_code == 200


def test_serves_real_audio(client):
    r = client.get("/api/local/2026-03-28/20260328001919/audio")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"


def test_missing_recording_is_404(client):
    assert client.get("/api/local/2026-03-28/99999999999999/transcript").status_code == 404


def test_lists_local_recordings(client):
    r = client.get("/api/local/recordings")
    assert r.status_code == 200
    assert [x["timestamp"] for x in r.json()] == ["20260328001919"]


def _static(name):
    return (Path(webapp.__file__).parent / "static" / name).read_text(encoding="utf-8")


def test_recording_detail_is_not_inside_a_clickable_card():
    """Regression for #53: a click in the chat box collapsed the recording,
    because the detail was nested in the card that toggled it."""
    html = _static("index.html")
    shelf, reader = html.index('id="localRecordings"'), html.index('id="reader"')
    assert html.index("</div>", shelf) < reader
    assert "onclick" not in html


def test_progress_done_state_clears_active_spinners():
    js = _static("app.js")
    assert "state === 'active' || state === 'done'" in js
    assert "l.querySelector('.spinner')?.remove()" in js


def test_page_assets_are_served_and_stay_on_this_host(client):
    """The page is private by construction: it names no other host to load
    from, and its policy tells the browser to refuse one."""
    html = client.get("/").text
    assert "default-src 'self'" in html
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assets += [f"/static/{name}" for name in re.findall(r"url\(([\w.-]+)\)", _static("app.css"))]
    assert len(assets) >= 6
    for asset in assets:
        r = client.get(asset)
        assert r.status_code == 200, asset
        assert r.headers["cache-control"] == "no-cache"
    assert not re.search(r'<(?:script|link|img)[^>]+(?:src|href)="(?:https?:)?//', html)


def test_static_files_do_not_escape_their_folder(client):
    assert client.get("/static/%2e%2e/app.py").status_code == 404


# ── Library listing ─────────────────────────────


def test_recordings_carry_a_title_preview_time_and_duration(client, out_root):
    folder, stem = out_root / "2026-03-28", "20260328001919"
    (folder / f"{stem}_summary.md").write_text(
        f"# {stem}\n\n## Summary\n**Maya** has the keys.\n\n---\n\n## Full Transcript\n\n[00:00] A: hi")
    (folder / f"{stem}_entities.json").write_text('{"topics": ["The second bakery", "Ovens"]}')
    rec = Recording("2026-03-28", stem, 95)
    save_recording(folder / f"{stem}.mp3", b"\xff\xf3fake", True, rec)

    [item] = client.get("/api/local/recordings").json()
    assert item["title"] == "The second bakery"
    assert item["preview"] == "Maya has the keys."
    assert item["recorded_at"] == "2026-03-28T00:19:19+00:00"
    assert (item["duration_s"], item["duration_estimated"]) == (95, False)

    (folder / f"{stem}_mind_map.json").write_text('{"topic": "Harbour Street"}')
    assert client.get("/api/local/recordings").json()[0]["title"] == "Harbour Street"


@pytest.mark.parametrize("analysis", ["not json", "[]", '{"topics": "x"}', '{"topics": [{"a": 1}]}',
                                      '{"topics": []}', '{"topic": 5}'])
def test_odd_analysis_files_do_not_break_the_library(client, out_root, analysis):
    folder = out_root / "2026-03-28"
    for kind in ("entities", "mind_map"):
        (folder / f"20260328001919_{kind}.json").write_text(analysis)
    r = client.get("/api/local/recordings")
    assert r.status_code == 200
    assert r.json()[0]["title"] is None


def test_duration_without_a_download_record_is_marked_as_an_estimate(client, out_root):
    (out_root / "2026-03-28" / "20260328001919.mp3").write_bytes(b"\0" * 40_000)
    [item] = client.get("/api/local/recordings").json()
    assert (item["duration_s"], item["duration_estimated"]) == (10, True)


def test_a_long_preview_ends_on_a_whole_word(client, out_root):
    (out_root / "2026-03-28" / "20260328001919_summary.md").write_text("word " * 100)
    preview = client.get("/api/local/recordings").json()[0]["preview"]
    assert preview.endswith("word…") and len(preview) <= 241


def test_analysis_choices_are_saved(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(webapp, "save_config", saved.update)
    r = client.put("/api/config", json={"analysis": {"enabled": "summary,mind_map"}})
    assert r.status_code == 200
    assert saved["analysis"] == {"enabled": "summary,mind_map"}


# ── Path traversal ──────────────────────────────

# Starlette percent-decodes path parameters *after* routing, so "%2e%2e"
# reaches the handler as ".." and previously escaped the output directory.
TRAVERSALS = [
    "%2e%2e/secret",
    "%2E%2E/secret",
    "..%2f..%2fsecret",
    "....//secret",
]


@pytest.mark.parametrize("date", ["%2e%2e", "%2E%2E", "..", "."])
@pytest.mark.parametrize("kind", ["transcript", "summary", "audio"])
def test_traversal_via_date_is_rejected(client, date, kind):
    r = client.get(f"/api/local/{date}/secret/{kind}")
    assert r.status_code in (400, 404), r.text
    assert "SHOULD NOT BE SERVED" not in r.text


@pytest.mark.parametrize("timestamp", ["%2e%2e", "..", "%2e%2e/secret"])
def test_traversal_via_timestamp_is_rejected(client, timestamp):
    r = client.get(f"/api/local/2026-03-28/{timestamp}/transcript")
    assert r.status_code in (400, 404), r.text
    assert "SHOULD NOT BE SERVED" not in r.text


@pytest.mark.parametrize("bad", ["a/b", "a\\b", "with space", "semi;colon", ""])
def test_invalid_components_are_rejected(client, bad):
    r = client.get(f"/api/local/{bad}/20260328001919/transcript")
    assert r.status_code in (400, 404)


def test_absolute_path_is_rejected(client):
    r = client.get("/api/local/%2Fetc/passwd/transcript")
    assert r.status_code in (400, 404)


def test_traversal_on_analyses_is_rejected(client):
    r = client.get("/api/local/%2e%2e/secret/analyses")
    assert r.status_code in (400, 404)


def test_path_helper_rejects_escape(tmp_path):
    """Unit-level check of the containment guard itself."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        webapp._recording_path(tmp_path, "..", "x", ".mp3")


def test_path_helper_builds_expected_path(tmp_path):
    p = webapp._recording_path(tmp_path, "2026-03-28", "ts", ".mp3")
    assert p == (tmp_path / "2026-03-28" / "ts.mp3").resolve()


# ── Secret masking ──────────────────────────────


def _config_with(secret):
    return {"api": {"anthropic_key": secret}, "device": {"session_key": secret}}


@pytest.mark.parametrize(
    "secret", ["sk-ant-averylongkeyvalue", "shortkey", "zqx", "z"]
)
def test_secrets_are_never_returned_verbatim(client, monkeypatch, secret):
    """Regression: the old `len > 8` guard leaked short keys in cleartext."""
    monkeypatch.setattr(webapp, "load_config", lambda: _config_with(secret))
    body = client.get("/api/config").json()
    for masked in (body["api"]["anthropic_key"], body["device"]["session_key"]):
        assert masked != secret
        # Only a 4-character tail may survive, and only for longer secrets.
        assert secret not in masked
        assert masked.startswith("...")
        assert len(masked) <= 7


def test_masking_flags_that_a_secret_is_set(client, monkeypatch):
    monkeypatch.setattr(webapp, "load_config", lambda: _config_with("sk-ant-longvalue"))
    body = client.get("/api/config").json()
    assert body["api"]["_anthropic_key_set"] is True


def test_non_secret_values_are_returned_plainly(client, monkeypatch):
    monkeypatch.setattr(
        webapp, "load_config", lambda: {"defaults": {"whisper_model": "base.en"}}
    )
    assert client.get("/api/config").json()["defaults"]["whisper_model"] == "base.en"


# ── Device endpoints guard on configuration ─────


@pytest.mark.parametrize("path", ["/api/device/status", "/api/device/recordings"])
def test_device_endpoints_require_configuration(client, path):
    assert client.get(path).status_code == 400


@pytest.mark.parametrize(
    ("disconnected", "expected", "received"),
    [
        (True, 12, 12),
        (False, 0, 12),
        (False, 12, 11),
    ],
)
def test_web_download_marks_failed_transfer_unverified(
    tmp_path, disconnected, expected, received
):
    from pocket_libre.commands import Recording, needs_download

    rec = Recording("2026-03-29", "20260329001919", 4)
    path = tmp_path / rec.filename
    data = b"\xff\xfb" + b"\x00" * 10

    class FakeCommander:
        _disconnected = disconnected
        last_expected_size = expected
        last_received_size = received

    from pocket_libre.web.app import _save_web_download

    _save_web_download(FakeCommander(), rec, path, data)

    assert needs_download(path)
    assert not path.with_name(path.name + ".part").exists()


def test_web_download_records_exact_raw_transfer(tmp_path):
    from pocket_libre.commands import Recording, has_complete_copy
    from pocket_libre.protocol import MP3_SYNC_WORD
    from pocket_libre.web.app import _save_web_download

    rec = Recording("2026-03-29", "20260329001919", 4)
    path = tmp_path / rec.filename
    data = MP3_SYNC_WORD + b"\x00" * 10

    class FakeCommander:
        _disconnected = False
        last_expected_size = len(data) + 3
        last_received_size = len(data) + 3

    saved = _save_web_download(FakeCommander(), rec, path, data)

    assert saved == data
    assert has_complete_copy(path, rec)


@pytest.mark.asyncio
async def test_find_recording_lists_only_requested_date():
    from pocket_libre.commands import Recording
    from pocket_libre.web.app import _find_recording

    rec = Recording("2026-03-29", "20260329001919", 4)

    class FakeCommander:
        async def list_files(self, date):
            assert date == rec.date
            return [rec]

        async def list_all_recordings(self):
            raise AssertionError("full listing should not be used")

    assert await _find_recording(FakeCommander(), rec.date, rec.timestamp) == rec


def test_sync_records_verified_download_and_retries_unverified_copy(
    client, out_root, monkeypatch
):
    import json
    import sys
    import types

    from pocket_libre.commands import (
        DOWNLOADS_FILE,
        Recording,
        has_complete_copy,
        save_recording,
    )
    from pocket_libre.protocol import MP3_SYNC_WORD

    rec = Recording("2026-03-29", "20260329001919", 4)
    path = out_root / rec.date / rec.filename
    path.parent.mkdir(parents=True)
    save_recording(path, b"partial", False, rec)

    payload = MP3_SYNC_WORD + b"\x00" * 10

    class FakeCommander:
        def __init__(self, address):
            self._disconnected = False
            self.last_expected_size = 0
            self.last_received_size = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def authenticate(self, key):
            return True

        async def list_files(self, date):
            return [rec]

        async def list_all_recordings(self):
            return [rec]

        async def download_ble(self, recording, progress_callback=None):
            self.last_expected_size = len(payload)
            self.last_received_size = len(payload)
            return payload

    monkeypatch.setattr(webapp, "PocketCommander", FakeCommander)
    monkeypatch.setattr(webapp, "_require_device", lambda config: ("address", "key"))
    monkeypatch.setattr(webapp, "resolve_llm", lambda config: None)
    monkeypatch.setattr(webapp, "resolve_hf_token", lambda config: None)

    def fail_load_model(model):
        raise RuntimeError("skip transcription in this test")

    monkeypatch.setitem(
        sys.modules,
        "whisper",
        types.SimpleNamespace(load_model=fail_load_model),
    )

    response = client.get("/api/sync-all")

    assert response.status_code == 200
    assert "Synced 1 recording(s)" in response.text
    assert has_complete_copy(path, rec)
    assert json.loads((path.parent / DOWNLOADS_FILE).read_text()) == {
        path.name: {"size": path.stat().st_size, "duration_s": rec.duration_s}
    }


# ── Language model settings (#39) ───────────────


def test_local_model_key_is_masked(client, monkeypatch):
    monkeypatch.setattr(webapp, "load_config", lambda: {
        "llm": {"provider": "openai", "model": "qwen3:14b", "api_key": "sk-local-secret"}})
    body = client.get("/api/config").json()
    assert body["llm"]["model"] == "qwen3:14b"
    assert "secret" not in body["llm"]["api_key"]
    assert body["llm"]["_api_key_set"] is True


def test_llm_settings_are_saved(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(webapp, "save_config", saved.update)
    r = client.put("/api/config", json={"llm": {
        "provider": "openai", "base_url": "http://localhost:11434/v1", "model": "llama3.2",
        "api_key": "...cret"}})
    assert r.status_code == 200
    # A masked value sent back is never saved over the real key.
    assert saved["llm"] == {"provider": "openai", "base_url": "http://localhost:11434/v1",
                            "model": "llama3.2"}


def test_chat_without_a_model_says_how_to_add_one(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("POCKET_LIBRE_LLM_PROVIDER", raising=False)
    r = client.post("/api/chat/2026-03-28/20260328001919", json={"message": "hi"})
    assert r.status_code == 400
    assert "local model" in r.json()["detail"]


class CutShortPocket:
    """A device whose transfer of a 4-second recording stops at 60 of the
    100 bytes it announces."""

    recording = Recording("2026-11-20", "20261120202540", 4)

    def __init__(self, address):
        self._disconnected = False
        self.last_expected_size = 0
        self.last_received_size = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def authenticate(self, key):
        return True

    async def list_files(self, date):
        return [self.recording]

    async def list_all_recordings(self):
        return [self.recording]

    async def download_ble(self, recording, progress_callback=None):
        self.last_expected_size, self.last_received_size = 100, 60
        return b"\xff\xf3" + b"\x00" * 58


@pytest.mark.parametrize("path", ["/api/download/2026-11-20/20261120202540",
                                  "/api/sync-all"])
def test_a_transfer_cut_short_is_reported_and_not_saved(client, out_root, monkeypatch, path):
    monkeypatch.setattr(webapp, "PocketCommander", CutShortPocket)
    monkeypatch.setattr(webapp, "_require_device", lambda config: ("address", "key"))
    body = client.get(path).text
    assert "Incomplete transfer: 60 of 100 bytes" in body
    assert not (out_root / "2026-11-20" / "20261120202540.mp3").exists()
