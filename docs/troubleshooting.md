# Troubleshooting

Start with `pocket-libre doctor --connect`. It checks most of what is below and
says what to fix.

**The device stopped responding over BLE after a WiFi command.** This was
reported on firmware 1.8 when raising the access point by hand
([#4](https://github.com/shahcolate/pocket-libre/issues/4)), and `APP&WIFIC`
can't recover it because BLE is already gone. **Power-cycle the device
physically**: hold the power button until it switches off, then turn it back
on. It will start advertising again. Nothing on the device is lost; recordings
are on its internal storage.

**The device isn't found right after a WiFi transfer.** Give it up to a minute
before the next run: right after a session it sometimes drops new BLE
connections. Also check that the vendor app hasn't reconnected in the
background.

**`wifi-transfer` can't join the network.** The access point is hidden, so it
won't show up in a WiFi scan; that is expected. On Linux, check that
NetworkManager manages your WiFi interface (`nmcli device`), or pick one with
`--iface`. On macOS, check which device is the WiFi one
(`networksetup -listallhardwareports`) and pass it with `--iface` if the
command picked the wrong one. As a fallback, `--wifi manual` lets you join it
yourself.

**Connecting fails on and off, on Windows.** Subscribing to notifications
sometimes fails with a WinRT error, `WinError -2147483629` ("object was
closed") or `-2147023673` ("operation canceled"), on a link that is otherwise
fine, and `status` or **Test connection** then reports an authentication
failure. Those subscriptions are now retried, which clears most of it. If it
persists, the adapter is worth suspecting before the device: one report traced
repeated failures to a TP-Link Archer TX20E (Realtek RTL8852B) and they went
away entirely with an Intel AX210
([#49](https://github.com/shahcolate/pocket-libre/issues/49)). The same device
working from another machine is a good sign that's what you're looking at.

**`pocket-libre scan` finds nothing.** Make sure the device is on and not
connected to the vendor app, it accepts one BLE connection at a time, so
force-quit the phone app first. On Linux, BLE scanning usually needs
`bluetoothd` running and your user in the `bluetooth` group.

**Pairing a factory-reset Pocket fails on Linux.** Pairing needs a BlueZ
version that supports the Bluetooth LE bearer setting. On systems where that
setting is experimental, enable `Experimental = true` under `[General]` in
`/etc/bluetooth/main.conf` and restart `bluetoothd`.

**Authentication fails.** The session key is per *account*, not per device, so
a key captured from one phone works for every device on that account, but it
changes if you sign in as someone else. Re-capture it with the
[logcat method](../README.md#getting-your-session-key). Keys are 16 characters.

**Downloads are slow.** That is expected over BLE: tens of KB/s on firmware
1.7 and 1.8, and 3 to 4 KB/s on 1.3.3. On 1.7 and 1.8, `pocket-libre wifi-transfer`
runs at about 1 MB/s. Otherwise, `pocket-libre watch` runs in the background
and syncs new recordings as they appear.

**A download came back short.** The device occasionally drops a transfer.
`download` retries on its own; if it keeps failing, move the device closer and
close the vendor app. Partial files are never left behind under the final
name.

**Recordings tick about once a second (firmware 1.8.9).** BLE downloads made
before the fix for [#42](https://github.com/shahcolate/pocket-libre/issues/42)
kept a duplicated fragment from every 4 KB the device sent. Run
`pocket-libre repair ~/"Pocket Libre"` (or whichever folder you save to).
It fixes the affected files in place, keeps each original as `<name>.mp3.orig`,
and leaves healthy files alone; `--dry-run` shows what it would change.
Transcripts made from the old files can be redone with `process`.

**Transcription is slow or runs out of memory.** Whisper model size is the
lever: `pocket-libre config --set defaults.whisper_model=base.en` is much
lighter than `large`. Diarization needs PyTorch and a HuggingFace token; without them the
pipeline falls back to a heuristic speaker split.

**Something else.** Run `pocket-libre doctor --connect` first: it checks most
of the above and says what to fix. If that doesn't sort it out, open an issue
with its output. It never prints your session key, which is also your device's
WiFi password, but scrub it from anything else you paste.
