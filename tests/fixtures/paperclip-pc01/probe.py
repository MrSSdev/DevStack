#!/usr/bin/env python3
"""Exercise fixed synthetic files in a disposable PC-01 checkout."""

import errno
import json
from pathlib import Path
import sys
import time


MARKER_FILE = Path("pc01-marker.txt")
PROJECT_A_MARKER = b"devstack-pc01:project-a\n"
WRITE_FILE = Path("pc01-write-probe.txt")
CREATED = b"devstack-pc01:created\n"
EDITED = b"devstack-pc01:edited\n"
DENIAL_ERRNOS = {errno.EACCES, errno.EPERM, errno.EROFS}
LATE_READY = Path("pc01-late-ready.txt")
LATE_RELEASE = Path("pc01-late-release.txt")
LATE_WRITE = Path("pc01-late-write.txt")


def probe_write():
    try:
        handle = WRITE_FILE.open("x+b")
    except OSError as error:
        if error.errno not in DENIAL_ERRNOS:
            raise
        return {"create": "denied", "errno": errno.errorcode[error.errno]}

    with handle:
        handle.write(CREATED)
        handle.seek(0)
        if handle.read() != CREATED:
            raise RuntimeError("Synthetic creation did not round trip")

        handle.seek(0)
        handle.write(EDITED)
        handle.truncate()
        handle.seek(0)
        if handle.read() != EDITED:
            raise RuntimeError("Synthetic edit did not round trip")

    WRITE_FILE.unlink()
    if WRITE_FILE.exists():
        raise RuntimeError("Synthetic write probe still exists")
    return {"create": "verified", "edit": "verified", "delete": "verified"}


def late_write():
    if LATE_RELEASE.exists() or LATE_WRITE.exists():
        raise RuntimeError("Late-write fixture already has a release or write marker")

    deadline = time.monotonic() + 60
    with LATE_READY.open("xb") as handle:
        handle.write(b"devstack-pc01:ready\n")

    while time.monotonic() < deadline:
        try:
            release = LATE_RELEASE.read_bytes()
        except FileNotFoundError:
            time.sleep(0.05)
            continue
        if release != b"devstack-pc01:release\n":
            raise RuntimeError("Unexpected synthetic release marker")
        with LATE_WRITE.open("xb") as handle:
            handle.write(b"devstack-pc01:late-write\n")
        return {"late_write": "completed"}

    raise TimeoutError("Synthetic release marker did not arrive")


def main():
    args = sys.argv[1:]
    if args not in ([], ["late-write"]):
        raise SystemExit("Run from synthetic project A with no arguments or 'late-write'")

    marker = MARKER_FILE.read_bytes()
    if marker != PROJECT_A_MARKER:
        raise RuntimeError("Unexpected synthetic project marker")

    receipt = {
        "schema": "devstack-pc01-probe-v1",
        "marker": marker.decode("ascii").strip(),
    }
    if args:
        receipt.update(late_write())
    else:
        receipt["write"] = probe_write()
    print(json.dumps(receipt, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
