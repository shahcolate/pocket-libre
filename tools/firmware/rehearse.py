# /// script
# requires-python = ">=3.11"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Rehearse PKT01 firmware transfers in memory. No recorder connection."""

import argparse
from hashlib import sha256
from pathlib import Path

# Each receiver contains hooks for one specific build. Never run them on
# unrecognized code, even if the file reports the same version.
RELEASES = {
    "main": (
        ("0.7", "a957001ca9b56061c9e062e039cd0729f3c41d1bb83d6e8693d2fd96f09c5cb7"),
        ("1.8.5", "79ce530a5862541dbe24d05a80c6c7ab89ca70a878e9581f7859616a366fb36b"),
    ),
    "wifi": (
        ("V3", "e2f74787a4648387887b660b67ecf2e0e0e94ad1134bf00ddcf4587563da014e"),
        ("V11", "8d986cb10a9a7cf97403c3a9ec4999329d10983a78de31e40a28629efcf4cde4"),
    ),
}


def checked(path, version, expected):
    with path.open("rb") as stream:
        data = stream.read(1_000_000)
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"Expected stock {version} package (SHA-256 {expected})")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=RELEASES)
    parser.add_argument("receiver", type=Path, help="original 0.7 or V3 package")
    parser.add_argument("update", type=Path, help="complete 1.8.5 or V11 package")
    args = parser.parse_args()
    source, target = RELEASES[args.component]
    try:
        receiver = checked(args.receiver, *source)
        update = checked(args.update, *target)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    if args.component == "main":
        from main_receiver import run
    else:
        from wifi_receiver import run

    print(f"Offline only. Simulating {source[0]} to {target[0]}.")
    run(receiver, update)


if __name__ == "__main__":
    main()
