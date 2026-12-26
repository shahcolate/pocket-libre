"""Run the web interface with sample recordings and a pretend Pocket.

    python scripts/demo.py            # http://127.0.0.1:8266

For working on the interface without the hardware, and for the README
screenshots. Your config, recordings and API keys are never read or written:
everything lives in a temporary folder that is removed on exit. Needs ffmpeg.
"""

import argparse
import asyncio
import json
import math
import random
import subprocess
import sys
import tempfile
import types
import wave
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn

from pocket_libre import analyze, commands, diarize, summarize
from pocket_libre.commands import Recording, save_recording
from pocket_libre.web import app as webapp

# Each line: seconds from the start, speaker, text.
BAKERY = [
    (0, "Maya", "Okay, I have the keys to Harbour Street until Friday, so let's decide whether we're really doing this."),
    (9, "Jonas", "I walked through it twice. The oven alcove is smaller than the drawing says, by about twenty centimetres."),
    (19, "Maya", "Does the deck oven still fit?"),
    (22, "Jonas", "The three deck, no. The two deck, yes, with room for the proofer next to it."),
    (31, "Priya", "Two decks covers the morning if we keep baking the sourdough here and drive it over at six."),
    (41, "Maya", "So the second shop is pastry and coffee, and the bread stays where it is."),
    (48, "Priya", "That's what the numbers like. Rent there is 2,400 a month, and pastry alone gets us to break even in month seven."),
    (60, "Jonas", "Month seven with the summer trade, or without?"),
    (64, "Priya", "Without. If the ferry crowd turns up, it's closer to month five."),
    (72, "Maya", "I don't want to count on the ferry. Last year it was cancelled for most of June."),
    (80, "Priya", "Then we plan for seven and keep the deposit from the wedding orders as a cushion."),
    (89, "Jonas", "The other thing is the floor drain. The landlord says it's fine. It is not fine."),
    (98, "Maya", "Can you get a plumber in before Friday?"),
    (102, "Jonas", "I'll call Ines tomorrow morning. She did the drains here."),
    (109, "Maya", "Good. Priya, could you redo the forecast with the smaller oven and no ferry?"),
    (117, "Priya", "You'll have it Wednesday night."),
    (121, "Maya", "And I'll ask for a rent-free month while we fix the drain. If they say no to that, we walk."),
    (131, "Jonas", "Agreed. A drain that floods in the first week costs more than a month of rent."),
    (139, "Priya", "What are we calling it? The sign needs three weeks."),
    (144, "Maya", "Same name. People already know how to find us, they just need a second place to do it."),
    (153, "Jonas", "I like that. Keep it on the sign, small, under the window."),
    (160, "Maya", "Then we decide Thursday at four, here, with the plumber's quote on the table."),
]

SAMPLES = [
    {
        "ago": timedelta(hours=3), "length": 168, "lines": BAKERY,
        "summary": """## Summary
The team is close to taking the Harbour Street lease as a pastry and coffee shop, with bread still baked at the first bakery. The smaller two-deck oven fits, and the forecast breaks even in month seven without the ferry trade. The floor drain is the open risk.

## Action Items
- Jonas: Call Ines about the floor drain tomorrow morning
- Priya: Redo the forecast with the smaller oven and no ferry by Wednesday night
- Maya: Ask the landlord for a rent-free month while the drain is fixed

## Key Decisions
- The second shop sells pastry and coffee. Sourdough is baked at the first shop and driven over at six.
- It keeps the same name.
- If the landlord refuses the rent-free month, they walk away.

## Open Questions
- What the drain repair will cost""",
        "entities": {
            "people": ["Maya", "Jonas", "Priya", "Ines (plumber)"],
            "organizations": ["Harbour Street landlord"],
            "topics": ["Opening the second bakery", "Oven size", "Break-even forecast", "Floor drain"],
            "action_items": [
                {"owner": "Jonas", "task": "Call Ines about the floor drain", "deadline": "Tomorrow"},
                {"owner": "Priya", "task": "Redo the forecast without the ferry", "deadline": "Wednesday"},
                {"owner": "Maya", "task": "Ask for a rent-free month", "deadline": None},
            ],
            "decisions": ["Second shop is pastry and coffee", "Same name for both shops"],
            "dates": ["Wednesday night: new forecast", "Thursday at four: final decision", "Friday: keys go back"],
        },
        "mind_map": {
            "topic": "Opening the second bakery",
            "branches": [
                {"label": "The space", "children": ["Oven alcove is 20 cm short", "Two-deck oven fits with the proofer", "Floor drain needs work"]},
                {"label": "The numbers", "children": ["Rent is 2,400 a month", "Break even in month seven", "Month five if the ferry runs"]},
                {"label": "What it sells", "children": ["Pastry and coffee", "Bread still baked at the first shop", "Delivery at six every morning"]},
                {"label": "Before Thursday", "children": ["Plumber's quote", "New forecast", "Ask for a rent-free month"]},
            ],
        },
        "key_quotes": {"quotes": [
            {"speaker": "Jonas", "quote": "A drain that floods in the first week costs more than a month of rent.", "timestamp": "02:11", "context": "Why they will walk away without a rent-free month."},
            {"speaker": "Maya", "quote": "I don't want to count on the ferry.", "timestamp": "01:12", "context": "The forecast is planned without summer visitors."},
        ]},
    },
    {
        "ago": timedelta(days=1, hours=5), "length": 94, "title": "Grandpa on the winter of 1963",
        "summary": "## Summary\nGrandpa describes the winter the lake froze to the bottom, and how the family moved the cows across the ice to reach hay on the far shore.\n\n## Action Items\n- Me: Scan the photo of the red sledge",
        "lines": [
            (0, "Me", "Tell me about the winter the lake froze."),
            (5, "Grandpa", "Sixty-three. You could hear it at night, the ice. It sang, almost, and then it cracked like a rifle."),
            (18, "Me", "And you really walked the cows over it?"),
            (22, "Grandpa", "Eleven of them, in a line, with sand on the ice so they wouldn't slip. The hay was on the other side, and so we went."),
            (40, "Grandpa", "My father went first with a pole. If he went in, the rest of us were to turn around and not be brave about it."),
            (58, "Me", "Were you scared?"),
            (61, "Grandpa", "I was nine. I was mostly cold. There's a photo with the red sledge, ask your aunt for it."),
            (78, "Me", "I will. I'd like to scan it."),
        ],
        "people": ["Grandpa", "Great-grandfather"],
    },
    {
        "ago": timedelta(days=2, hours=2), "length": 71, "title": "Call with the landlord about the boiler",
        "summary": "## Summary\nThe landlord agreed to replace the boiler rather than repair it again. An engineer comes on the 9th between eight and noon.\n\n## Action Items\n- Landlord: Send written confirmation by Friday",
        "lines": [
            (0, "Me", "It's the third time since October, so I'd rather not have it patched again."),
            (9, "Landlord", "I understand. I've spoken to the engineer and we'll replace it."),
            (18, "Me", "When would that be?"),
            (21, "Landlord", "The ninth, between eight and noon. You'll have heating by the evening."),
            (33, "Me", "Could you put that in an email by Friday?"),
            (38, "Landlord", "Of course. And I'll take the electric heaters off your bill."),
        ],
        "people": ["Landlord"],
    },
    {
        "ago": timedelta(days=4, hours=7), "length": 118, "title": "Why the tide comes in twice a day",
        "summary": "## Key Ideas\n- The moon pulls the near ocean more than the Earth, and the Earth more than the far ocean, so there are two bulges.\n- Coastlines, not the moon alone, decide how high the water gets.",
        "lines": [
            (0, "Lecturer", "People expect one high tide a day. One moon, one pull, one bulge. But most coasts get two."),
            (14, "Lecturer", "The near side of the ocean is pulled hardest. The far side is pulled least, so it gets left behind."),
            (31, "Student", "So the second bulge is water the Earth moved away from?"),
            (37, "Lecturer", "That's a good way to hold it in your head, yes."),
            (52, "Lecturer", "Then the shape of the coast takes over. In a funnel-shaped bay the same tide can rise more than ten metres."),
        ],
        "people": ["Lecturer"],
    },
    {
        "ago": timedelta(days=6, hours=1), "length": 47, "title": "Garden plan for the north wall",
        "summary": "## Key Ideas\n- Ferns and hostas along the north wall, nothing that needs afternoon sun.\n- Move the rain barrel before planting.",
        "lines": [
            (0, "Speaker", "Note to self about the north wall. Ferns, hostas, maybe the climbing hydrangea if the trellis holds."),
            (15, "Speaker", "Move the rain barrel first. Last time I planted around it and regretted it by May."),
        ],
        "people": [],
    },
    {"ago": timedelta(days=8, hours=4), "length": 63, "lines": None},
]


def _stamp(at: datetime) -> tuple[str, str]:
    return at.strftime("%Y-%m-%d"), at.strftime("%Y%m%d%H%M%S")


def _speechlike(path: Path, length: int, starts: list[int], seed: int) -> None:
    """A quiet hum with the rhythm of talking: words, breaths, and a pause
    before each new line. Enough for the waveform to look like speech."""
    rate, rng = 4000, random.Random(seed)
    level = array("d", [0.0]) * (length * rate)
    t = 0.0
    while t < length - 0.6:
        nxt = min([s for s in starts if s > t] + [length])
        if nxt - t < 0.7:
            t = nxt + 0.05
            continue
        word, loud = rng.uniform(0.12, 0.45), rng.uniform(0.25, 1.0) ** 1.4
        a, n = int(t * rate), int(word * rate)
        for i in range(min(n, len(level) - a)):
            level[a + i] = loud * math.sin(math.pi * i / n)
        t += word + (rng.uniform(0.35, 0.9) if rng.random() < 0.14 else rng.uniform(0.02, 0.09))
    pcm = array("h", (int(6500 * v * (math.sin(i * 0.23) + 0.5 * math.sin(i * 0.47) + rng.uniform(-0.3, 0.3)))
                      for i, v in enumerate(level)))
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm.tobytes())
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "16000",
                    "-b:a", "32k", str(path)], check=True)
    wav.unlink()


def build_library(root: Path, now: datetime) -> list[Recording]:
    """Write the sample recordings under `root`, as sync would have."""
    recordings = []
    for n, s in enumerate(SAMPLES):
        date, ts = _stamp(now - s["ago"])
        folder = root / date
        folder.mkdir(parents=True, exist_ok=True)
        lines = s["lines"]
        mp3 = folder / f"{ts}.mp3"
        _speechlike(mp3, s["length"], [at for at, _, _ in lines or []], n)
        rec = Recording(date, ts, s["length"])
        save_recording(mp3, mp3.read_bytes(), True, rec)
        recordings.append(rec)
        if not lines:
            continue
        text = summarize.format_transcript_for_summary(
            [{"start": at, "speaker": who, "text": said} for at, who, said in lines])
        (folder / f"{ts}_transcript.txt").write_text(text, encoding="utf-8")
        (folder / f"{ts}_summary.md").write_text(
            f"# {ts}\n\n{s['summary']}\n\n---\n\n## Full Transcript\n\n{text}", encoding="utf-8")
        analyses = {k: s[k] for k in ("entities", "mind_map", "key_quotes") if k in s}
        analyses.setdefault("entities", {"topics": [s.get("title")], "people": s.get("people", [])})
        for name, data in analyses.items():
            (folder / f"{ts}_{name}.json").write_text(json.dumps(data), encoding="utf-8")
    return recordings


def pretend_pocket(recordings: list[Recording], delay: float):
    """A PocketCommander that talks to nobody."""

    class DemoPocket:
        def __init__(self, address):
            self._disconnected = False
            self.last_expected_size = self.last_received_size = 0

        async def __aenter__(self):
            await asyncio.sleep(delay)
            return self

        async def __aexit__(self, *exc):
            return False

        async def authenticate(self, key):
            return True

        async def get_battery(self):
            return 84

        async def get_firmware(self):
            return "1.8.9"

        async def get_storage(self):
            return 11_840, 61_035

        async def get_state(self):
            return 0

        async def set_time(self):
            return None

        async def list_all_recordings(self):
            return recordings

        async def list_files(self, date):
            return [r for r in recordings if r.date == date]

        async def download_ble(self, recording, progress_callback=None):
            size = recording.estimated_bytes
            for i in range(1, 11):
                await asyncio.sleep(delay / 3)
                if progress_callback:
                    progress_callback(size * i // 10, size)
            self.last_expected_size = self.last_received_size = size
            return b"\xff\xf3" + b"\x00" * (size - 2)

    return DemoPocket


def install(root: Path, delay: float = 1.0) -> None:
    """Point the web app at the samples instead of the real config and device."""
    now = datetime.now(timezone.utc)
    on_device = build_library(root, now)
    for ago, length in ((timedelta(minutes=40), 1312), (timedelta(hours=1, minutes=50), 247)):
        on_device.insert(0, Recording(*_stamp(now - ago), length))
    on_device.sort(key=lambda r: r.timestamp, reverse=True)

    config = {
        "device": {"address": "DE:M0:DE:M0:DE:M0", "session_key": "demo-session-key"},
        "output": {"directory": str(root)},
        "llm": {"provider": "openai", "model": "demo"},
        "analysis": {"enabled": "summary,entities,mind_map,key_quotes"},
    }
    webapp.load_config = lambda: config
    webapp.save_config = lambda new: None
    webapp.resolve_address = lambda cfg: config["device"]["address"]
    webapp.resolve_session_key = lambda cfg: config["device"]["session_key"]
    webapp.PocketCommander = commands.PocketCommander = pretend_pocket(on_device, delay)

    def transcribe(path, verbose=False):
        return {"segments": [{"start": 0.0, "end": 4.0, "text": "This is where the transcript goes."}]}

    sys.modules["whisper"] = types.SimpleNamespace(
        load_model=lambda name: types.SimpleNamespace(transcribe=transcribe))
    diarize.diarize_auto = lambda *a, **k: []
    summarize.summarize_transcript = lambda **k: "## Summary\nA sample summary of a sample recording."
    analyze.run_analyses = lambda *a, **k: {"entities": {"topics": ["Sample recording"], "people": []}}
    analyze.chat_with_recording = lambda transcript, question, llm: (
        "Three things have to happen before Thursday at four:\n\n"
        "- **Jonas** calls Ines about the floor drain [01:42]\n"
        "- **Priya** redoes the forecast with the smaller oven and no ferry [01:49]\n"
        "- **Maya** asks for a rent-free month, and walks away if it's refused [02:01]")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8266)
    parser.add_argument("--delay", type=float, default=1.0, help="how slow the pretend Pocket is, in seconds")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pocket-libre-demo-") as tmp:
        install(Path(tmp), args.delay)
        print(f"Demo running at http://127.0.0.1:{args.port} (Ctrl+C to stop)")
        uvicorn.run(webapp.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
