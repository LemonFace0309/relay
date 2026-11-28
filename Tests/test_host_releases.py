import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Contracts.claude import base_env  # noqa: E402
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

        same_length = b"#!/bin/sh\necho 9.9.999\n"
        self.assertEqual(len(same_length), len(PAYLOAD))
        for tampered in (same_length, b"#!/bin/sh\necho 9.9.9\n", PAYLOAD + b"x"):
            other = self.root / "other"
            with self.assertRaises(HostError) as caught:
                releases.download("2.1.332", other, fake_fetch(served=tampered), fake_run("2.1.332\n"))
            self.assertEqual(str(caught.exception), "The download didn't match Claude's checksum.")
            self.assertFalse(other.exists())

    def test_a_mismatch_leaves_an_existing_version_folder_as_it_was(self):
        folder = self.root / "2.1.332"
        folder.mkdir(parents=True)
        (folder / "claude").write_bytes(b"the good copy")
        with self.assertRaises(HostError):
            releases.download("2.1.332", self.root, fake_fetch(served=b"#!/bin/sh\necho 9.9.999\n"), fake_run("2.1.332\n"))
        self.assertEqual([p.name for p in folder.iterdir()], ["claude"])
        self.assertEqual((folder / "claude").read_bytes(), b"the good copy")

    def test_a_fetch_that_fails_mid_download_leaves_nothing(self):
        def fetch(url, *a, **k):
            if url.endswith("/claude"):
                raise HostError("Couldn't reach Claude's release server.")
            return fake_fetch()(url)

        with self.assertRaises(HostError) as caught:
            releases.download("2.1.332", self.root / "claude", fetch, fake_run("2.1.332\n"))
        self.assertEqual(str(caught.exception), "Couldn't reach Claude's release server.")
        self.assertFalse((self.root / "claude" / "2.1.332").exists())

    def test_a_binary_that_times_out_is_removed(self):
        def run(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 30)

        with self.assertRaises(HostError) as caught:
            releases.download("2.1.332", self.root, fake_fetch(), run)
        self.assertIn("2.1.332", str(caught.exception))
        self.assertFalse(self.root.joinpath("2.1.332").exists())

    def test_download_checks_the_binary_reports_its_version(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="2.1.331 (Claude Code)\n", stderr="")

        with self.assertRaises(HostError) as caught:
            releases.download("2.1.332", self.root, fake_fetch(), run)
        self.assertIn("2.1.332", str(caught.exception))
        ((env, clear, *kept, binary, flag),) = calls  # run as every launch runs claude: env -i, Relay's few variables
        self.assertEqual((env, clear, binary, flag), ("/usr/bin/env", "-i", str(self.root / "2.1.332" / "claude"),
                                                      "--version"))
        self.assertEqual(kept, [f"{k}={v}" for k, v in base_env().items()])
        self.assertFalse((self.root / "2.1.332").exists())

    def test_download_runs_the_new_binary_without_the_hosts_environment(self):   # final review, Minor 7
        # As version_of runs a pinned one: what the daemon's own environment holds never reaches a release on trial.
        payload = b'#!/bin/sh\nif [ -n "$RELAY_LEAKED" ]; then exit 1; fi\necho "2.1.332 (Claude Code)"\n'
        with mock.patch.dict(os.environ, RELAY_LEAKED="a token the daemon holds"):
            path = releases.download("2.1.332", self.root, fake_fetch(payload=payload))
        self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(releases.version_of(str(path)), "2.1.332")

    def test_kept_lists_the_version_folders_oldest_first(self):
        self.assertEqual(releases.kept(self.root), [])  # none yet
        for name in ("2.1.99", "2.1.332", "2.1.330", "scratch", ".hidden"):
            (self.root / name).mkdir(parents=True)
        (self.root / "2.1.100").write_text("a file, not a version folder")
        (self.root / "2.1.400").symlink_to(self.root / "2.1.332")
        self.assertEqual(releases.kept(self.root), ["2.1.99", "2.1.330", "2.1.332"])

    def test_prune_keeps_only_the_named_versions(self):
        self.assertEqual(releases.prune(self.root, set()), [])
        for name in ("2.1.330", "2.1.331", "2.1.332", "scratch"):
            (self.root / name).mkdir(parents=True)
        (self.root / "2.1.100").write_text("a file, not a version folder")
        self.assertEqual(releases.prune(self.root, {"2.1.332"}), ["2.1.330", "2.1.331"])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["2.1.100", "2.1.332", "scratch"])


if __name__ == "__main__":
    unittest.main()
