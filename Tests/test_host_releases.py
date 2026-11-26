import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host import HostError  # noqa: E402
from Host import releases  # noqa: E402

PAYLOAD = b"#!/bin/sh\necho 2.1.332\n"


def fake_fetch(version="2.1.332", payload=PAYLOAD, served=None):
    """A fetch that answers the release server's three URLs; `served` is what the binary URL returns."""
    base = f"{releases.BASE}/{version}"
    manifest = {"platforms": {releases.PLATFORM: {
        "checksum": hashlib.sha256(payload).hexdigest(), "size": len(payload)}}}
    urls = {
        f"{releases.BASE}/latest": f"{version}\n".encode(),
        f"{base}/manifest.json": json.dumps(manifest).encode(),
        f"{base}/{releases.PLATFORM}/claude": payload if served is None else served,
    }
    return lambda url, *a, **k: urls[url]


def fake_run(stdout):
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")
    return run


class ReleasesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "claude"

    def test_newer_compares_numbers_not_text(self):
        self.assertTrue(releases.newer("2.1.330", "2.1.99"))
        self.assertFalse(releases.newer("2.1.326", "2.1.330"))
        self.assertFalse(releases.newer("2.1.330", "2.1.330"))

    def test_latest_reads_the_version_and_refuses_anything_else(self):
        self.assertEqual(releases.latest(fake_fetch()), "2.1.332")
        with self.assertRaises(HostError):
            releases.latest(lambda url: b"<html>oops</html>")

    def test_download_checks_the_manifest_checksum_and_size(self):
        path = releases.download("2.1.332", self.root, fake_fetch(), fake_run("2.1.332 (Claude Code)\n"))
        self.assertEqual(path, self.root / "2.1.332" / "claude")
        self.assertEqual(path.read_bytes(), PAYLOAD)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o755)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["2.1.332"])

        for tampered in (b"#!/bin/sh\necho 9.9.9\n", PAYLOAD + b"x"):
            other = self.root / "other"
            with self.assertRaises(HostError) as caught:
                releases.download("2.1.332", other, fake_fetch(served=tampered), fake_run("2.1.332\n"))
            self.assertEqual(str(caught.exception), "The download didn't match Claude's checksum.")
            self.assertEqual(list(other.rglob("*")), [])

    def test_download_checks_the_binary_reports_its_version(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="2.1.331 (Claude Code)\n", stderr="")

        with self.assertRaises(HostError) as caught:
            releases.download("2.1.332", self.root, fake_fetch(), run)
        self.assertIn("2.1.332", str(caught.exception))
        self.assertEqual(calls, [[str(self.root / "2.1.332" / "claude"), "--version"]])
        self.assertEqual(list(self.root.rglob("*")), [])

    def test_prune_keeps_only_the_named_versions(self):
        self.assertEqual(releases.prune(self.root, set()), [])
        for name in ("2.1.330", "2.1.331", "2.1.332", "scratch"):
            (self.root / name).mkdir(parents=True)
        (self.root / "2.1.100").write_text("a file, not a version folder")
        self.assertEqual(releases.prune(self.root, {"2.1.332"}), ["2.1.330", "2.1.331"])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["2.1.100", "2.1.332", "scratch"])


if __name__ == "__main__":
    unittest.main()
