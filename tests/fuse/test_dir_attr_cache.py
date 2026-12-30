#!/usr/bin/env python3
"""Freshness of directory attributes answered from the FUSE daemon's cache (dir_attr_cache_timeout, default 5 s).

A change made through this mount must be visible at once, and one made through another mount within the smaller of
dir_attr_cache_timeout and attr_timeout. The directory is used through an open fd, so that no LOOKUP refreshes it.

Usage: python3 test_dir_attr_cache.py <workdir on mount 1> <the same directory on mount 2>
"""
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.fs.meta_json import meta_json_ioctl

CACHE_TIMEOUT = 5
MARGIN = 0.7


def find_mount(path):
    while not (path / "3fs-virt" / "set-conf").is_dir():
        assert path != path.parent, "could not locate 3fs-virt/set-conf"
        path = path.parent
    return path


class Config:
    """Sets a per-user value on a mount and restores it."""

    def __init__(self, mount, key, value):
        self.path, self.value = mount / "3fs-virt" / "set-conf" / key, value
        self.previous = os.readlink(mount / "3fs-virt" / "get-conf" / key)

    def __enter__(self):
        os.symlink(str(self.value), self.path)

    def __exit__(self, *_):
        os.symlink(self.previous, self.path)


class Dir:
    def __init__(self, path):
        self.path = path
        path.mkdir()
        os.chmod(path, 0o755)
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)

    def stat(self):
        """The attributes after an entry change made the kernel drop its own."""
        os.close(os.open("entry", os.O_CREAT | os.O_WRONLY, 0o644, dir_fd=self.fd))
        os.unlink("entry", dir_fd=self.fd)
        return os.fstat(self.fd)

    def mode(self):
        return stat.S_IMODE(self.stat().st_mode)


def test_local_changes(work):
    d = Dir(work / "local")
    for mode in (0o700, 0o775, 0o755):
        d.stat()  # cached
        os.chmod(d.path, mode)
        assert d.mode() == mode, oct(d.mode())
    d.stat()
    os.utime(d.path, (1_700_000_000, 1_700_000_000))
    assert d.stat().st_mtime == 1_700_000_000

    before = d.stat().st_ctime_ns
    (work / "parent").mkdir()
    os.rename(d.path, work / "parent" / "moved")
    assert d.stat().st_ctime_ns > before, "ctime of a moved directory"

    if os.getuid() == 0:
        for uid in (1234, 4321, 0):
            d.stat()
            meta_json_ioctl(d.fd, json.dumps({"op": "chown", "args": {"uid": uid}}))
            assert d.stat().st_uid == uid, (d.stat().st_uid, uid)
    os.close(d.fd)


def test_local_changes_under_load(work):
    """Entry changes and stats of other threads keep GETATTRs in flight while the attributes change."""
    d = Dir(work / "load")
    stop = threading.Event()

    def churn(i):
        while not stop.is_set():
            os.close(os.open(f"f{i}", os.O_CREAT | os.O_WRONLY, 0o644, dir_fd=d.fd))
            os.fstat(d.fd)
            os.unlink(f"f{i}", dir_fd=d.fd)

    threads = [threading.Thread(target=churn, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    try:
        end, rounds = time.monotonic() + 10, 0
        while time.monotonic() < end:
            mode, uid = (0o700, 0o755)[rounds % 2], 1000 + rounds % 7
            os.chmod(d.path, mode)
            if os.getuid() == 0:
                meta_json_ioctl(d.fd, json.dumps({"op": "chown", "args": {"uid": uid}}))
            for _ in range(2):
                st = d.stat()
                assert stat.S_IMODE(st.st_mode) == mode, (rounds, oct(st.st_mode), oct(mode))
                assert os.getuid() != 0 or st.st_uid == uid, (rounds, st.st_uid, uid)
            rounds += 1
    finally:
        stop.set()
        for t in threads:
            t.join()
    print(f"  {rounds} rounds")
    os.close(d.fd)


def test_remote_change(work, peer, attr_timeout):
    bound = min(CACHE_TIMEOUT, attr_timeout)
    with Config(find_mount(work), "usr.attr_timeout", attr_timeout):
        d = Dir(work / f"remote-{attr_timeout}")
        (peer / d.path.name).stat()
        start = time.monotonic()
        assert d.mode() == 0o755
        os.chmod(peer / d.path.name, 0o700)
        # Entry changes make the kernel ask again, then nothing else does until the attributes expire.
        time.sleep(max(0, start + bound / 2 - time.monotonic()))
        cached = d.mode() == 0o755
        time.sleep(max(0, start + bound + MARGIN - time.monotonic()))
        mode = stat.S_IMODE(os.fstat(d.fd).st_mode)
        print(f"  attr_timeout {attr_timeout}: old mode served in between: {cached}")
        assert mode == 0o700, f"attr_timeout {attr_timeout}: {oct(mode)} after {bound + MARGIN}s"
        os.close(d.fd)


def main():
    work, peer = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    failed = 0
    for name, test in (
        ("local changes", lambda: test_local_changes(work)),
        ("local changes under load", lambda: test_local_changes_under_load(work)),
        ("remote change, long attr_timeout", lambda: test_remote_change(work, peer, 60)),
        ("remote change, short attr_timeout", lambda: test_remote_change(work, peer, 1)),
    ):
        print(f"### {name}", flush=True)
        try:
            test()
        except AssertionError as error:
            failed += 1
            print(f"  FAIL: {error}", flush=True)
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
