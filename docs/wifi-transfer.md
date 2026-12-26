# WiFi transfer

On firmware 1.7 and 1.8 the device can raise a WiFi access point and serve
recordings over it at about 1 MB/s, instead of the tens of KB/s that BLE manages. An hour
of audio (about 14 MB) takes 15 to 20 s instead of many minutes.

```bash
# Every recording not downloaded yet, into <output dir>/<date>/<timestamp>.mp3
pocket-libre wifi-transfer

# Only recent ones
pocket-libre wifi-transfer --since 2026-10-01

# One recording
pocket-libre wifi-transfer --date 2026-10-03 --timestamp 20261003143216
```

What it does:

1. Connects over BLE and authenticates. It checks the firmware (1.7 or 1.8)
   and the battery (above 10%).
2. Raises the device's access point and moves **this machine's WiFi** onto it.
   The network is hidden and WPA2-protected; its password is the first 8
   characters of your session key.
3. Requests each recording as a BLE transfer and switches it to WiFi, which is
   how the vendor app does it, then saves the file. The device serves two files
   per access-point session on 1.8 and one on 1.7, so the AP is restarted in
   between (about 15 s each time).
4. Lowers the access point and puts this machine back on its usual network. It
   does this after errors and Ctrl-C too.

Requirements and caveats:

- **Joining the network automatically** needs NetworkManager on Linux, netsh on
  Windows, or networksetup on macOS. The macOS backend is new and has not yet
  been confirmed against a real device
  ([#17](https://github.com/shahcolate/pocket-libre/issues/17)), if it gives
  you trouble, `--wifi manual` prints the network name and password and waits
  while you join it yourself. The network is hidden, so joining by hand means
  **Other Network…** in the WiFi menu, once per access-point session: before
  every file on firmware 1.7.
- **While it runs, this machine has no internet over WiFi.** With Ethernet
  connected you keep internet over the cable. On Linux, the temporary profile
  doesn't take over the default route.
- **The temporary profile holds the AP password while it exists** (NetworkManager
  or Windows profile store). It's deleted when the command ends.
- **Close the vendor app first.** The device takes one BLE connection at a
  time.

How the transfer works on the wire is in
[PROTOCOL.md](../PROTOCOL.md#wifi-transfer-fast--decoded-on-firmware-18).
