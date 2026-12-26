<p align="center">
  <img src="docs/banner.webp" alt="pocket-libre: your Pocket recordings on your own computer" width="100%">
</p>

<p align="center">
  <a href="https://github.com/shahcolate/pocket-libre/actions/workflows/ci.yml"><img src="https://github.com/shahcolate/pocket-libre/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10%2B-3D5A8C" alt="Python 3.10+"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-3D5A8C" alt="macOS, Linux and Windows">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3D5A8C" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-you-get">What you get</a> ·
  <a href="#where-your-data-goes">Privacy</a> ·
  <a href="#firmware-compatibility">Firmware</a> ·
  <a href="#all-commands">Commands</a> ·
  <a href="PROTOCOL.md">Protocol</a>
</p>

---

pocket-libre replaces the vendor app for the [Pocket](https://heypocket.com) AI voice recorder. It copies recordings off the device over Bluetooth or WiFi, transcribes them on your computer with Whisper, works out who was speaking, and writes summaries with your own API key or a model running on your own machine. There is no account and no subscription.

<p align="center">
  <img src="docs/app.webp" alt="The library: a recording's waveform colored by speaker, above its transcript" width="100%">
</p>

<p align="center"><sub>Sample recordings, from <code>python scripts/demo.py</code>. You can run that without a Pocket.</sub></p>

## Why this exists

The vendor app uploads your audio, transcribes it on their servers and charges $79 to $179 a year. The device itself does none of that. It stores ordinary MP3 files and hands them over when asked, so pocket-libre asks it directly.

| | Pocket Pro | pocket-libre |
| --- | --- | --- |
| Transcription | Their servers | Whisper, on your computer |
| Summaries | Their cloud | Your Anthropic key, or a local model |
| Where recordings live | Their infrastructure | A folder on your disk |
| Cost | $79 to $179 a year | Free. About $0.02 a recording with Claude Haiku, nothing with a local model |
| Works offline | No | Yes, with a local model or without summaries |

## What you get

| | |
| --- | --- |
| **One-click sync** | Finds what's new on the device, downloads it, transcribes it and summarizes it. `watch` does it by itself whenever the Pocket is in range. |
| **Transcripts you can play** | The waveform is colored by speaker. Click any line to hear it. |
| **Search across everything** | Find what was said in any recording and jump to that second. |
| **Summaries and tasks** | Action items, decisions, people, dates and key quotes. |
| **Mind maps** | The shape of a conversation on one screen. |
| **Ask a recording** | Questions answered from the transcript, with timestamps you can click. |
| **Local models** | Ollama, LM Studio, llama.cpp, vLLM, or anything with an OpenAI-compatible API. |
| **Fast WiFi transfer** | About 1 MB/s on firmware 1.7 and 1.8. An hour of audio takes 15 to 20 seconds. |
| **Pairing without the vendor app** | Reset the Pocket and give it a key only you hold. |
| **Plain files** | MP3, text, Markdown and JSON in dated folders. Stop using pocket-libre and you keep all of it. |

<table>
  <tr>
    <td width="50%"><img src="docs/home.webp" alt="Home: device status, the latest recording and follow-ups"></td>
    <td width="50%"><img src="docs/mind-map.webp" alt="A mind map of a conversation"></td>
  </tr>
  <tr>
    <td align="center"><sub>Device status, the latest recording and what to follow up</sub></td>
    <td align="center"><sub>Mind map</sub></td>
  </tr>
</table>

## Quick start

You need Python 3.10 or newer, Bluetooth, ffmpeg and a Pocket (`PKT01`).

**1. Install.** Whisper brings PyTorch with it, so the download is about 2 GB.

```bash
git clone https://github.com/shahcolate/pocket-libre.git
cd pocket-libre
pip install -e .
```

**2. Connect your Pocket.** The wizard finds the device, asks for your [session key](#getting-your-session-key) and API keys, and saves them to `~/.pocket-libre/config.toml`, readable only by you.

```bash
pocket-libre setup
```

No key yet? [Pair a reset Pocket](#pairing-without-the-vendor-app) and skip the vendor app altogether.

**3. Open it.**

```bash
pocket-libre web
```

That opens `http://127.0.0.1:8265`. Press **Sync new recordings**.

> [!WARNING]
> The web interface has no login. It listens only on your own computer by default, and it should stay that way. `--host 0.0.0.0` gives everyone on the network your transcripts and your device.

### Prefer the terminal?

```bash
pocket-libre status                 # battery, firmware, storage
pocket-libre sync                   # download, transcribe and summarize what's new
pocket-libre watch                  # the same, whenever the device appears
pocket-libre search budget review   # find what was said
pocket-libre process --input x.mp3  # use an audio file you already have
pocket-libre doctor                 # check the setup and say what to fix
```

## Where your data goes

```mermaid
flowchart LR
    pocket(("Pocket")) -- "Bluetooth or WiFi" --> mp3
    subgraph yours["Your computer"]
        mp3["MP3 files"] --> whisper["Whisper"] --> text["Transcript"]
        text --> local["Local model"]
        text --> library["Library<br>and search"]
        local --> library
    end
    text -. "only if you add a key" .-> claude["Anthropic API"]
    claude -.-> library
```

- **Audio stays on your computer.** So do transcription and pyannote speaker identification.
- **Transcripts leave only if you choose Claude** for summaries, analyses, chat or speaker labels. With a [local model](#local-models), or with no model, they don't.
- **No telemetry.** The web page loads nothing from other hosts, and its content security policy tells the browser to refuse if it ever tried.
- **First use needs the internet once** to download the Whisper model and, if you turn it on, the pyannote one.

[SECURITY.md](SECURITY.md) covers the threat model, including what pocket-libre does not protect against.

## Connecting your Pocket

### Pairing without the vendor app

<details>
<summary><b>Give a reset Pocket its own key</b></summary>
<br>

A device takes the first session key it is sent after a hardware reset and
refuses every other one from then on. `pocket-libre pair` uses that to pair a
device with a new random key of its own, so you need neither the vendor app
nor a packet capture:

1. Hardware-reset the Pocket: triple-click the side button (the LED blinks
   red), then press and hold it until the red blinking stops. The LED then
   pulses blue.
2. Make sure no phone is connected to it, then run:

```bash
pocket-libre pair
```

It finds the Pocket, pairs it, and saves its address and the new key to the
config. A config it replaces is kept next to it as
`config.toml.<date-time>.bak`. The vendor app can't connect to a device paired this way until it is
reset and paired in the app again (which in turn locks out this key).

</details>

### Getting your session key

<details>
<summary><b>Keep using the vendor app too, with the key it already has</b></summary>
<br>

To keep using the vendor app alongside pocket-libre, use the key the app
pairs with instead. The 16-character session key authenticates the BLE
connection. The vendor app sends it as the first key after pairing, so you
need to capture it once from an HCI trace.

**Any computer with a browser (easiest).** Sign in to the vendor's web app,
open the browser's developer tools, select the **Network** tab and reload the
page. Open the request named `profile` and look at its JSON response: the
top-level `id` is the 28-character account ID, and its **first 16 characters
are the session key**. This needs no phone tools, Mac or packet capture
([#62](https://github.com/shahcolate/pocket-libre/issues/62)). Don't share that
response or a screenshot of it: it also holds your email address and a push
notification token, and the ID itself starts with your device's WiFi password.

**macOS/iOS.** Use [PacketLogger](https://developer.apple.com/bluetooth/), which
ships with Additional Tools for Xcode. Start a capture, open the vendor app, let
it connect, then search the trace for `APP&SK&`.

**Android (logcat).** The vendor app writes an analytics event containing
`distinct_id`, a 28-character account ID whose **first 16 characters are the
session key**. No packet capture needed:

```bash
adb logcat | grep -i distinct_id
```

Version 1.0.2 of the Android app may not log `distinct_id`; the same ID then
appears in a OneSignal line containing `login(externalId: ...)`:

```bash
adb logcat | grep -iE 'distinct_id|externalId'
```

**Android (packet capture).** Enable *Bluetooth HCI snoop log* in Developer
Options, connect with the vendor app, then pull `btsnoop_hci.log` and open it
in Wireshark. Note that the snoop log inside an ordinary bug report is **not**
sufficient, it truncates every ACL packet to 15 bytes, leaving 3 bytes of ATT
payload, so `APP&`/`MCU&` frames are unreadable. Set *Bluetooth HCI snoop log*
to **Full**, restart the Bluetooth stack, and take the capture from there.

`pocket-libre sniff` won't find it for you. It only sees notifications on its own
connection, and the key is something the app *writes*.

> **The session key is per-account, not per-device**, and its first 8 characters
> are your device's WiFi AP password. See [SECURITY.md](SECURITY.md) for what
> that means for you. Both findings come from
> [#4](https://github.com/shahcolate/pocket-libre/issues/4).

Full protocol details are in [PROTOCOL.md](PROTOCOL.md).

</details>

### Firmware compatibility

Everything works on firmware 1.7 and 1.8. On 1.3.3 everything works over Bluetooth, and WiFi transfer is untested. Check yours with `pocket-libre status`.

<details>
<summary><b>Feature by feature</b></summary>
<br>

Firmware matters more than you would expect, the device's WiFi behaviour
differs enough between versions that a sequence confirmed on one can strand
another. Check yours with `pocket-libre status`.

| | 1.3.3 | 1.7 | 1.8 |
|---|---|---|---|
| Scan, connect, authenticate | Works | Works | Works |
| Status, storage, file listing | Works | Works | Works |
| BLE download (`download`, `sync`, `watch`) | Works | Works | Works |
| Transcribe, diarize, summarize, web UI | Works | Works | Works |
| WiFi AP handshake | Works | Works | Works |
| WiFi file transfer (`wifi-transfer`) | Untested | **Works** (WiFi firmware V9) | **Works** (WiFi firmware V9) |

The 1.7 results come from a field report
([#9](https://github.com/shahcolate/pocket-libre/pull/9)) on WiFi firmware V9.

**Everything works on firmware 1.7 and 1.8.** The BLE path is slower (tens of KB/s on
1.8, as little as 3 to 4 KB/s on 1.3.3) but it is what `download`, `sync` and
`watch` use. `wifi-transfer` pulls recordings over the device's WiFi access
point at about 1 MB/s; see [WiFi transfer](#wifi-transfer).

WiFi transfer works on firmware 1.7 and 1.8, and `wifi-transfer` refuses
other firmware unless you pass `--force`; it then restarts the access point
for every file, which works on both known versions. On 1.3.3 the BLE side
looks the same, but nobody has tried it.

Other firmware versions are untested. If you have one, `pocket-libre status`
and `pocket-libre explore` output would be genuinely useful in an issue.

</details>

### WiFi transfer

`pocket-libre wifi-transfer` downloads over the device's own access point at about 1 MB/s, against tens of KB/s for Bluetooth. Your computer is off its usual WiFi while it runs. [How it works and what it needs](docs/wifi-transfer.md).

## Models

### Local models

Summaries, entities, mind maps, chat and speaker labels can run on a model on
your own machine (or your LAN), so nothing leaves it at all. Any server with an
OpenAI-compatible API works: [Ollama](https://ollama.com), LM Studio,
llama.cpp, vLLM, or LiteLLM. With Ollama:

```bash
ollama pull qwen3:14b
pocket-libre config --set llm.provider=openai
pocket-libre config --set llm.model=qwen3:14b
pocket-libre doctor          # checks the server is up and has the model
```

`llm.base_url` defaults to Ollama's `http://localhost:11434/v1`; set it for
any other server, and `llm.api_key` if it needs one. The same settings are in
the web interface under Settings. With a local provider, an Anthropic key is
never used, even if one is set.

Smaller models follow the JSON formats for entities, mind maps and speaker
labels less reliably. Pocket Libre looks for the JSON inside a chatty answer
and falls back when there isn't any, but a 7B model will miss more often than
a 14B one. Very long recordings can also exceed a small model's context window.

For Anthropic, `llm.model` replaces Haiku and `llm.base_url` points the
Messages API at a proxy. The environment variables `POCKET_LIBRE_LLM_PROVIDER`,
`POCKET_LIBRE_LLM_MODEL`, `POCKET_LIBRE_LLM_BASE_URL` and `OPENAI_API_KEY`
override the file.

### Speaker identification

Labeling speakers with pyannote is optional and pulls in more of PyTorch. Without it, the language model labels them, and without that you get one unnamed speaker.

```bash
pip install -e ".[diarize]"
```

<details>
<summary><b>Why the versions are pinned</b></summary>
<br>

The extra pins a tested combination: pyannote.audio 3.x, torch and torchaudio
below 2.6, `huggingface_hub` below 1.0. Newer versions install fine and then
fail at runtime (pyannote 4.x renamed the token argument, torch 2.6 refuses the
3.1 checkpoints, torchaudio 2.9 dropped `AudioMetaData`), so don't lift the
bounds without testing diarization end to end. On Windows, pyannote 4.x also
needs FFmpeg's full-shared DLLs on `PATH` for torchcodec; the pinned 3.x stack
does not. Diarization falls back to the language model and then to a heuristic
if pyannote won't load, so a mismatch costs you speaker labels, not the
transcript. See [#57](https://github.com/shahcolate/pocket-libre/issues/57).

</details>

### API keys

| Key | What it does | Cost | Where |
|-----|--------------|------|-------|
| **Anthropic** | Summaries, entity extraction, mind maps, chat | ~$0.02/recording | [console.anthropic.com](https://console.anthropic.com/settings/keys) |
| **HuggingFace** | Speaker identification via pyannote | Free | [huggingface.co](https://huggingface.co/settings/tokens) |

Both are optional. Without an Anthropic key you still get local transcription,
and a [local model](#local-models) can do everything the key does. Without a
HuggingFace token, speaker labeling falls back to the language model, and then
to a single unnamed speaker.

That cost estimate assumes Claude Haiku 4.5 at $1 and $5 per million input and
output tokens, on a half-hour recording with summary, entities, and mind map all
enabled. Every command prints what it actually spent.

## Reference

### All commands

<details>
<summary><b>Every command</b></summary>
<br>

| Command | Description |
|---------|-------------|
| `setup` | Interactive setup wizard |
| `pair` | Pair a reset Pocket with a key of its own, without the vendor app |
| `web` | Launch the web interface |
| `watch` | Auto-sync whenever the device is in range |
| `config` | View or edit configuration |
| `scan` | Find nearby BLE devices |
| `status` | Device battery, firmware, storage |
| `list` | List recordings on device |
| `usb` | Show or set USB mass storage mode (`on`, `off`, `status`) |
| `download` | Download one recording |
| `download-all` | Download every recording |
| `delete` | Delete recordings from the device: one, or every one already downloaded (`--downloaded`) |
| `sync` | Download, transcribe, and summarize what's new |
| `process` | Process an existing audio file |
| `search` | Search every saved transcript |
| `doctor` | Check Bluetooth, config, Whisper, ffmpeg and the language model, and say what to fix |
| `repair` | Remove the duplicated fragments from BLE downloads made on firmware 1.8.9 before the fix ([#42](https://github.com/shahcolate/pocket-libre/issues/42)) |
| `transcribe` | Transcribe locally with Whisper |
| `convert` | Convert raw audio to WAV |
| `wifi-transfer` | Download over WiFi instead of BLE, about 1 MB/s ([details](docs/wifi-transfer.md)) |
| `wifi-discover` | Sweep the device's WiFi AP for listening sockets (diagnostic) |
| `explore` | Dump GATT services and characteristics |
| `sniff` | Subscribe to all BLE notifications |
| `probe` | Probe write characteristics |

Every command takes `--help`.

</details>

### Configuration

<details>
<summary><b>The config file</b></summary>
<br>

`~/.pocket-libre/config.toml`:

```toml
[device]
address = "YOUR-DEVICE-ADDRESS"
session_key = "YOUR-SESSION-KEY"

[api]
anthropic_key = "sk-ant-..."
hf_token = "hf_..."

[output]
directory = "~/Pocket Libre"

[llm]                      # optional; Anthropic's Claude Haiku by default
provider = "anthropic"     # or "openai" for Ollama and other local servers
model = ""
base_url = ""
api_key = ""

[defaults]
whisper_model = "base.en"
summary_style = "meeting"

[analysis]
enabled = "summary,entities"
```

Set values directly with `pocket-libre config --set device.address=...`.
Resolution order is CLI flag → environment variable → config file → default,
so `ANTHROPIC_API_KEY` in your shell overrides the file.

`analysis.enabled` also takes `mind_map` and `key_quotes`. The web interface has
switches for them under Settings.

</details>

### Searching transcripts

<details>
<summary><b>Filters, context, regular expressions and JSON</b></summary>
<br>

`pocket-libre search` finds the transcript lines that contain every word of
the query, newest recording first, with the time into the recording and the
speaker:

```bash
pocket-libre search next quarter budget
pocket-libre search --speaker Host -C 2 deadline     # two lines of context
pocket-libre search --since 2026-10-01 --regex "due (by|on)"
pocket-libre search --json invoice | jq .            # for scripts
```

In the web interface, the Library search box does the same. Click a match to
play the recording from that moment.

</details>

### Freeing up space on the device

<details>
<summary><b>Delete only what is safely on your disk</b></summary>
<br>

`pocket-libre delete --downloaded` removes from the device every recording that
has a complete copy on your disk, and keeps everything else. Deleting can't be
undone, so "complete" is strict: the copy must be exactly the size the device
announced when it was downloaded, and the device must still list the recording
with the same length. Copies from older versions of pocket-libre, including
web UI downloads from before the fix for #46, don't count and are kept. It
lists what it will delete and asks first (`--yes` skips the question).

`sync`, `download-all` and `wifi-transfer` take `--delete-after` to do the same
once they finish. To delete one recording, use
`pocket-libre delete --date 2026-10-03 --timestamp 20261003143216`.

</details>

### Troubleshooting

Run `pocket-libre doctor --connect` first. The [troubleshooting guide](docs/troubleshooting.md) covers devices that aren't found, failed logins, slow or short downloads, and Windows Bluetooth adapters.

## Protocol

The Pocket speaks a plain ASCII command protocol over BLE GATT, and the audio is ordinary MP3 at 16 kHz mono, around 32 kbps. No encryption, no DRM, no proprietary codec. [PROTOCOL.md](PROTOCOL.md) has the full command reference, if you want to build something of your own.

## Roadmap

- [x] Bluetooth sync, local transcription, speaker labels
- [x] Summaries, entities, mind maps and chat
- [x] WiFi transfer on firmware 1.7 and 1.8
- [x] Local language models
- [x] Search across every transcript
- [x] Pairing without the vendor app
- [ ] Copying recordings over USB in mass storage mode
- [ ] Several files over one WiFi connection
- [ ] WiFi transfer on other firmware

## Contributing

Pull requests are welcome, and you don't need a Pocket to help. If you have one, these help most:

1. **Try `wifi-transfer --force`** on firmware other than 1.7 and 1.8, and report whether the access point came up and the files arrived.
2. **Run `pocket-libre explore`** on other firmware and share the output.
3. **Report protocol differences** with a PacketLogger or HCI capture.

[CONTRIBUTING.md](CONTRIBUTING.md) covers development setup, the tests, and working on the interface with sample data. If pocket-libre is useful to you, a star helps other Pocket owners find it.

## Legal

pocket-libre reverse-engineers a Bluetooth protocol for personal interoperability, protected under DMCA Section 1201 exemptions. Nothing here circumvents DRM, because there is none; the audio is unencrypted MP3. You own your device. You own your recordings.

This is an independent project. It isn't affiliated with or endorsed by the maker of Pocket, and the device pictured is an illustration. Check the consent rules where you live before you record other people.

## License

MIT. See [LICENSE](LICENSE). The web interface includes the [Inter](https://github.com/rsms/inter) typeface under the SIL Open Font License.
