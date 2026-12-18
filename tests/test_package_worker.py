"""The afs-worker release archive, and installing it with afs-worker.sh as a worker machine would (ADR-0080)."""
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import package_worker as pw  # noqa: E402

PY = "%d.%d" % sys.version_info[:2]
# Stands in for uv offline: `uv venv` makes a venv that sees this interpreter's packages (PyYAML); the rest
# succeed and are recorded, so the test sees what setup asked uv to do.
FAKE_UV = f"""#!/usr/bin/env bash
echo "uv $*" >> "$UV_LOG"
if [[ "$1" == venv ]]; then "{sys.executable}" -m venv --system-site-packages "${{@: -1}}"; fi
"""


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_the_archive_holds_only_what_a_worker_machine_needs(self):
        archive = pw.build("0.1.0", self.tmp / "dist")
        with tarfile.open(archive) as tar:
            names = sorted(m.name for m in tar.getmembers())
            modes = {m.name: m.mode for m in tar.getmembers()}
            version = tar.extractfile("afs-worker-0.1.0/VERSION").read().decode()
        self.assertEqual(names, sorted(f"afs-worker-0.1.0/{n}" for n in [*pw.CONTENTS, "VERSION"]))
        self.assertEqual(version, "0.1.0\n")
        self.assertEqual(modes["afs-worker-0.1.0/afs-worker.sh"], 0o755)
        self.assertEqual(modes["afs-worker-0.1.0/README.md"], 0o644)
        # the wrapper's install copies exactly these files
        wrapper = (ROOT / "tools/afs-worker.sh").read_text()
        self.assertIn("FILES=(" + " ".join(["afs-worker", "afs_trace.py", "afs-worker.sh", "requirements.txt",
                                            "config.example.yaml", "VERSION", "README.md"]) + ")", wrapper)
        self.assertEqual(set(pw.CONTENTS) | {"VERSION"},
                         set(wrapper.split("FILES=(")[1].split(")")[0].split()))

    def test_the_archive_is_reproducible_and_carries_its_checksum(self):
        a = pw.build("0.1.0", self.tmp / "a").read_bytes()
        b = pw.build("0.1.0", self.tmp / "b").read_bytes()
        self.assertEqual(a, b)
        r = subprocess.run(["sha256sum", "-c", "afs-worker-0.1.0.tar.gz.sha256"], cwd=self.tmp / "a",
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_version_must_be_semver_and_a_tag_name_is_accepted(self):
        with self.assertRaises(ValueError):
            pw.build("latest", self.tmp)
        self.assertEqual(pw.main(["--version", "afs-worker-v1.2.3", "--out", str(self.tmp)]), 0)
        self.assertTrue((self.tmp / "afs-worker-1.2.3.tar.gz").exists())


@unittest.skipUnless(shutil.which("bash") and shutil.which("setsid"), "needs bash and setsid")
class InstallTest(unittest.TestCase):
    """Extract the archive into a fake home and install it the way docs/local-workers.md says."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "uv").write_text(FAKE_UV)
        (bin_ / "uv").chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": f"{bin_}:{os.environ['PATH']}", "UV_LOG": str(self.tmp / "uv.log"),
                    "AFS_WORKER_PYTHON": PY, "COPILOT_HOME": str(self.tmp / "copilot")}
        with tarfile.open(pw.build("0.1.0", self.tmp / "dist")) as tar:
            tar.extractall(self.tmp / "x", filter="data")

    def sh(self, *args, script=None):
        script = script or str(self.home / ".local/bin/afs-worker")
        return subprocess.run(["bash", script, *args], env=self.env, capture_output=True, text=True, timeout=120)

    def test_install_sets_up_a_uv_venv_with_the_pinned_python_and_a_starter_config(self):
        r = self.sh("install", script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        afs = self.home / ".afs-worker"
        self.assertEqual(os.readlink(afs / "current"), str(afs / "releases/0.1.0"))
        self.assertTrue((self.home / ".local/bin/afs-worker").exists())
        uv = (self.tmp / "uv.log").read_text()
        self.assertIn(f"uv python install {PY}", uv)
        self.assertIn(f"uv venv --clear --python {PY} {afs / 'venv'}", uv)
        self.assertIn(f"uv pip install --python {afs / 'venv/bin/python'} -r {afs / 'releases/0.1.0/requirements.txt'}",
                      uv)
        self.assertTrue((afs / "config.yaml").exists())
        self.assertEqual(self.sh("version").stdout.strip(), "0.1.0")

        # the starter config names no worker or targets, so preflight refuses and start never launches
        r = self.sh("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("worker_id", r.stderr)
        r = self.sh("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("preflight failed", r.stderr)
        self.assertIn("worker:  stopped", self.sh("status").stdout)

        # setup again keeps the venv when its Python already matches
        (self.tmp / "uv.log").write_text("")
        self.assertEqual(self.sh("setup").returncode, 0)
        self.assertNotIn("uv venv", (self.tmp / "uv.log").read_text())

    def test_without_uv_setup_says_how_to_get_it(self):
        self.env["PATH"] = "/usr/bin:/bin"
        if shutil.which("uv", path=self.env["PATH"]):
            self.skipTest("uv is installed system-wide here")
        r = self.sh("setup", script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("uv isn't on the PATH", r.stderr)


if __name__ == "__main__":
    unittest.main()
