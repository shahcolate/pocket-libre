# PKT01 firmware transfer rehearsals

These are unsupported research utilities, pinned to four specific vendor
firmware builds (main 0.7 and 1.8.5, Wi-Fi V3 and V11). They require complete
firmware packages supplied by the researcher; the project does not distribute
vendor firmware.

These tools run two stock receiver routines in memory. They never open a
Bluetooth connection, join a network or write to the recorder. **A successful
rehearsal cannot tell you that an update is safe to install.** No recovery
procedure or rollback has been verified.

## Run from a source checkout

Use Python 3.11 or later and [uv](https://docs.astral.sh/uv/). Supply local
copies of the complete, unmodified vendor packages for the path you want to
test. The first package contains the receiving code. The second is the
payload. Keep both outside the repository. These are the vendor metadata
endpoints used for the original comparison. Availability may change.

| Component | Receiver | Payload |
| --- | --- | --- |
| Main | [0.7](https://production.heypocketai.com/api/v1/firmware/download/0.7) | [1.8.5](https://production.heypocketai.com/api/v1/firmware/download/1.8.5) |
| Wi-Fi | [V3](https://production.heypocketai.com/api/v1/wifi-firmware/download/v3) | [V11](https://production.heypocketai.com/api/v1/wifi-firmware/download/v11) |

From the repository root, replace the example file paths with your own.

```sh
uv run tools/firmware/rehearse.py main /path/to/Pocket-0.7.bin /path/to/Pocket-1.8.5.bin
uv run tools/firmware/rehearse.py wifi /path/to/Pocket_WIFI_OTA_V3.bin /path/to/Pocket_WIFI_OTA_V11.bin
```

The first run of uv may download Python and the Unicorn CPU emulator.
Use `uv run --offline` with those dependencies cached. No Pocket credentials
are needed. The input size is capped at 1,000,000 bytes per package; larger
files are rejected without running them. Both complete-file SHA-256 hashes
must match [the recorded releases](rehearse.py) before any firmware runs.
The emulator uses addresses specific to those exact builds. Stop on a mismatch. The hashes identify files and cannot establish
a device's compatibility or replace signature verification.

## What to expect

* **Main 0.7.** The ARM emulator runs the transfer callback in a simulated
  authenticated session. It models storage and Bluetooth replies, compares
  all 863,744 staged bytes and stops at installer handoff. Expect two passes.
  The complete case uses 4,319 writes of at most 200 bytes. The second case
  omits one byte after validating the input and checks for an error and removal
  of the incomplete copy.
* **Wi-Fi V3.** The RISC-V emulator checks both image headers, internal digests,
  board strings and slot layouts. It simulates socket reads and flash writes.
  Expect two exact 891,256-byte copies with read limits of 2,048 and 1,379
  bytes. The final case simulates end of input after 887,160 bytes while
  advertising the original size. **The warning is expected.** V3 returns the
  same reply and requests activation in all three cases. The emulator stops
  at that request. Whether the bootloader would reject a partial image is unknown.

The scripts model neither radio reliability nor physical flash, power loss,
installation or boot. A zero exit status means the observed behavior was
reproduced, including the Wi-Fi warning. The package rejection tests run with
`pytest -q tests/test_firmware_rehearsal.py` without firmware or Unicorn.

## Observations from one PKT01

The main processor updated from 0.7 to 1.8.5 over Bluetooth while Wi-Fi stayed
at V3. Pairing and two recording entries persisted. USB storage needed to be
enabled again. The radio subsequently updated from V3 to V11. The first
Bluetooth version query still returned V3. After joining the recorder network,
the radio reported V11 and a fresh connection confirmed it. A local download
matched a 22,070-byte USB reference.

For any independent hardware report, record both versions before and after
restart, check USB settings and compare downloaded audio with a known copy.
Do not infer installation from the transfer reply or automatically retry an
uncertain update. Omit keys, addresses, network names, recordings and signed
download URLs. See the [protocol notes](../../PROTOCOL.md#firmware-transfers).
