"""Speaker diarization, and surviving the pyannote/torch version matrix (#57)."""

import sys
import types

import pytest

from pocket_libre.diarize import (
    PYANNOTE_MODEL,
    SpeakerSegment,
    _auth_kwarg,
    diarize_auto,
    diarize_pyannote,
)

# ── Which keyword carries the HuggingFace token ─────


def test_pyannote_3x_signature_uses_use_auth_token():
    def from_pretrained(checkpoint_path, hparams_file=None, use_auth_token=None,
                        cache_dir=None):
        pass

    assert _auth_kwarg(from_pretrained) == "use_auth_token"


def test_pyannote_4x_signature_uses_token():
    def from_pretrained(checkpoint, token=None, cache_dir=None):
        pass

    assert _auth_kwarg(from_pretrained) == "token"


def test_use_auth_token_wins_when_a_build_accepts_both():
    def from_pretrained(checkpoint, token=None, use_auth_token=None):
        pass

    assert _auth_kwarg(from_pretrained) == "use_auth_token"


def test_an_unreadable_signature_falls_back_to_the_pinned_3x_name():
    # Some C-implemented or heavily decorated callables have no signature.
    assert _auth_kwarg(print) in ("use_auth_token", "token")

    class NoSignature:
        __signature__ = "not a signature"

    assert _auth_kwarg(NoSignature()) == "use_auth_token"


# ── Loading the pipeline ────────────────────────────


@pytest.fixture
def fake_pyannote(monkeypatch):
    """Install a stub pyannote.audio whose Pipeline has the given signature."""
    def install(from_pretrained):
        class Pipeline:
            pass

        Pipeline.from_pretrained = staticmethod(from_pretrained)
        module = types.ModuleType("pyannote.audio")
        module.Pipeline = Pipeline
        package = types.ModuleType("pyannote")
        package.audio = module
        monkeypatch.setitem(sys.modules, "pyannote", package)
        monkeypatch.setitem(sys.modules, "pyannote.audio", module)

    return install


def _turns(*spans):
    """Build something that quacks like pyannote's itertracks output."""
    class Turn:
        def __init__(self, start, end):
            self.start, self.end = start, end

    class Diarization:
        def itertracks(self, yield_label=False):
            for start, end, speaker in spans:
                yield Turn(start, end), None, speaker

    return Diarization()


def test_a_3x_pipeline_is_given_use_auth_token(fake_pyannote):
    seen = {}

    def from_pretrained(checkpoint_path, hparams_file=None, use_auth_token=None):
        seen["checkpoint"] = checkpoint_path
        seen["token"] = use_auth_token
        return lambda path: _turns((0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01"))

    fake_pyannote(from_pretrained)
    segments = diarize_pyannote("audio.mp3", "hf_abc")

    assert seen == {"checkpoint": PYANNOTE_MODEL, "token": "hf_abc"}
    assert [s.speaker for s in segments] == ["Speaker 1", "Speaker 2"]


def test_a_4x_pipeline_is_given_token_instead(fake_pyannote):
    seen = {}

    def from_pretrained(checkpoint, token=None, cache_dir=None):
        seen["token"] = token
        return lambda path: _turns((0.0, 1.0, "SPEAKER_00"))

    fake_pyannote(from_pretrained)
    segments = diarize_pyannote("audio.mp3", "hf_abc")

    # The 4.x name is what matters: passing use_auth_token= here would have
    # raised TypeError before reaching the assert.
    assert seen == {"token": "hf_abc"}
    assert [s.speaker for s in segments] == ["Speaker 1"]


def test_a_version_mismatch_is_reported_not_raised(fake_pyannote, capsys):
    def from_pretrained(checkpoint_path, use_auth_token=None):
        raise AttributeError("module 'torchaudio' has no attribute 'AudioMetaData'")

    fake_pyannote(from_pretrained)

    # The caller falls back rather than crashing the whole pipeline.
    assert diarize_pyannote("audio.mp3", "hf_abc") == []
    out = capsys.readouterr().out
    assert "AudioMetaData" in out
    assert "issues/57" in out


def test_a_mismatch_falls_through_to_the_simple_diarizer(fake_pyannote):
    def from_pretrained(checkpoint_path, use_auth_token=None):
        raise OSError("Could not load libtorchcodec")

    fake_pyannote(from_pretrained)
    whisper_segments = [
        {"start": 0.0, "end": 1.0, "text": "hello"},
        {"start": 1.0, "end": 2.0, "text": "hi there"},
    ]

    segments = diarize_auto(whisper_segments, audio_path="a.mp3", hf_token="hf_abc")

    assert segments, "a failed pyannote load should not swallow the transcript"
    assert all(isinstance(s, SpeakerSegment) for s in segments)


def test_pyannote_missing_entirely_is_still_handled(monkeypatch, capsys):
    # A None entry in sys.modules makes `import` raise ImportError, which is
    # what an uninstalled pyannote looks like from inside diarize_pyannote.
    monkeypatch.setitem(sys.modules, "pyannote.audio", None)

    assert diarize_pyannote("audio.mp3", "hf_abc") == []
    assert "not installed" in capsys.readouterr().out
