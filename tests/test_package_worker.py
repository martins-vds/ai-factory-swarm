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


def _worker_id_default():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("afs_worker_pkgtest", str(ROOT / "tools/afs-worker"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_worker_pkgtest", loader))
    loader.exec_module(mod)
    return mod.default_worker_id()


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

    def sh(self, *args, script=None, answers=""):
        script = script or str(self.home / ".afs-worker/bin/afs-worker")
        return subprocess.run(["bash", script, *args], env=self.env, capture_output=True, text=True, timeout=120,
                              input=answers)

    def config(self):
        import yaml
        return yaml.safe_load((self.home / ".afs-worker/config.yaml").read_text())

    def test_install_sets_up_a_uv_venv_with_the_pinned_python_and_a_starter_config(self):
        r = self.sh("install", "--unattended", script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        afs = self.home / ".afs-worker"
        self.assertEqual(os.readlink(afs / "current"), str(afs / "releases/0.1.0"))
        self.assertTrue((self.home / ".afs-worker/bin/afs-worker").exists())
        uv = (self.tmp / "uv.log").read_text()
        self.assertIn(f"uv python install {PY}", uv)
        self.assertIn(f"uv venv --clear --python {PY} {afs / 'venv'}", uv)
        self.assertIn(f"uv pip install --python {afs / 'venv/bin/python'} -r {afs / 'releases/0.1.0/requirements.txt'}",
                      uv)
        self.assertTrue((afs / "config.yaml").exists())
        self.assertEqual(self.sh("version").stdout.strip(), "0.1.0")

        # unattended without settings: the hostname's worker id, and no targets yet, so preflight refuses
        self.assertEqual(self.config()["worker_id"], _worker_id_default())
        r = self.sh("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("targets", r.stderr)
        r = self.sh("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("preflight failed", r.stderr)
        status = self.sh("status").stdout
        self.assertIn("worker:  stopped", status)
        self.assertIn("sessions: 0 of 3", status)
        r = self.sh("drain")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(draining)", self.sh("status").stdout)
        r = self.sh("stop")
        self.assertIn("sessions keep running", r.stdout)
        r = self.sh("stop", "--session", "HM-07")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no session matches 'HM-07'; held: none", r.stderr)

        # setup again keeps the venv when its Python already matches
        (self.tmp / "uv.log").write_text("")
        self.assertEqual(self.sh("setup").returncode, 0)
        self.assertNotIn("uv venv", (self.tmp / "uv.log").read_text())

    def test_install_passes_settings_through_and_asks_for_the_rest_when_interactive(self):
        r = self.sh("install", "--interactive", "--worker-id", "wsl-a", "--target", "o/r",
                    script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"), answers="/srv/afs\n2\n\n\n\n\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Work folder [~/afs-work]: ", r.stderr)
        self.assertNotIn("Worker ID", r.stderr)
        cfg = self.config()
        self.assertEqual((cfg["worker_id"], cfg["targets"], cfg["work_root"], cfg["max_parallel"]),
                         ("wsl-a", ["o/r"], "/srv/afs", 2))
        # configure alone changes one setting and keeps the rest
        r = self.sh("configure", "--unattended", "--interval", "30")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.config()["interval"], self.config()["worker_id"]), (30, "wsl-a"))

    def test_an_invalid_setting_fails_the_install(self):
        r = self.sh("install", "--worker-id", "My Box", script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("1-20 characters", r.stderr)

    def test_without_uv_setup_says_how_to_get_it(self):
        self.env["PATH"] = "/usr/bin:/bin"
        if shutil.which("uv", path=self.env["PATH"]):
            self.skipTest("uv is installed system-wide here")
        r = self.sh("setup", script=str(self.tmp / "x/afs-worker-0.1.0/afs-worker.sh"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("uv isn't on the PATH", r.stderr)


FAKE_CURL = r"""#!/usr/bin/env bash
# curl -fsSL [-o DEST] URL: the releases API lists FAKE_TAGS; a release download copies from FAKE_RELEASE.
dest=""; url=""
while (($#)); do case "$1" in -o) dest="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac; done
echo "curl $url" >> "$NET_LOG"
case "$url" in
  https://api.github.com/repos/*/releases*)
    printf '[{"tag_name": "other-v9.9.9"}'; for t in $FAKE_TAGS; do printf ', {"tag_name": "%s"}' "$t"; done; echo ']' ;;
  https://github.com/*/releases/download/*)
    [[ -z "$FAKE_CURL_DOWN" ]] || exit 22
    tag="$(echo "$url" | sed 's#.*/download/\([^/]*\)/.*#\1#')"; file="${url##*/}"
    [[ " $FAKE_TAGS " == *" $tag "* && -f "$FAKE_RELEASE/$file" ]] || exit 22
    cp "$FAKE_RELEASE/$file" "$dest" ;;
  *) exit 22 ;;
esac
"""

FAKE_GH = """#!/usr/bin/env bash
# gh release download TAG --repo R --pattern FILE --clobber: the fallback for a private --repo
echo "gh $*" >> "$NET_LOG"
[[ "$1 $2" == "release download" ]] || exit 2
while (($#)); do [[ "$1" == --pattern ]] && file="$2"; shift; done
cp "$FAKE_RELEASE/$file" .
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("sha256sum"), "needs bash and sha256sum")
class InstallerTest(unittest.TestCase):
    """tools/install-afs-worker.sh, piped into bash as `curl ... | bash -s -- ARGS` would: a verified install on the
    PATH, with no gh needed for the public repository."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # gh is a logging stand-in: the public install must never call it (it needs only curl, tar and sha256sum)
        for name, text in (("uv", FAKE_UV), ("curl", FAKE_CURL), ("gh", FAKE_GH)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.release = self.tmp / "release"
        pw.build("0.1.0", self.release)
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}", "UV_LOG": str(self.tmp / "uv.log"),
                    "NET_LOG": str(self.tmp / "net.log"), "FAKE_RELEASE": str(self.release),
                    "FAKE_TAGS": "afs-worker-v0.1.0 afs-worker-v0.0.9", "FAKE_CURL_DOWN": "",
                    "AFS_WORKER_PYTHON": PY, "COPILOT_HOME": str(self.tmp / "copilot")}

    def install(self, *args, ok=True):
        script = (ROOT / "tools/install-afs-worker.sh").read_text()
        r = subprocess.run(["bash", "-s", "--", *args], env=self.env, input=script, capture_output=True, text=True,
                           timeout=120)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def bashrc(self):
        return (self.home / ".bashrc").read_text()

    def net(self):
        return (self.tmp / "net.log").read_text()

    def test_piped_into_bash_a_tag_and_a_folder_give_a_verified_install_on_the_path(self):
        (self.home / ".bashrc").write_text("alias ll='ls -l'\n")
        target = self.tmp / "tools/afs"
        r = self.install("--tag", "0.1.0", "--dir", str(target), "--unattended", "--worker-id", "wsl-a",
                         "--target", "o/r")
        self.assertIn("curl https://github.com/martins-vds/ai-factory-swarm/releases/download/afs-worker-v0.1.0/"
                      "afs-worker-0.1.0.tar.gz", self.net())
        self.assertTrue((target / "bin/afs-worker").exists())
        self.assertTrue((target / "releases/0.1.0/afs-worker").exists())
        self.assertIn('worker_id: "wsl-a"', (target / "config.yaml").read_text())
        self.assertIn(f'export PATH="{target}/bin:$PATH"', self.bashrc())
        self.assertIn("alias ll='ls -l'", self.bashrc(), "the rest of .bashrc is kept")
        self.assertIn("Fix what check reported", r.stdout, "check ran to the end (here it finds no sandbox)")
        self.assertNotIn("gh release", self.net(), "a public install downloads without gh, so needs no sign-in")
        self.assertIn("gh auth status", self.net(), "check then names the sign-ins working needs")
        status = subprocess.run([str(target / "bin/afs-worker"), "status"], env=self.env, capture_output=True,
                                text=True).stdout
        self.assertIn(f"config:  {target}/config.yaml", status, "the installed command finds its own folder")

    def test_the_latest_release_is_the_default_and_a_reinstall_keeps_one_path_block(self):
        self.install("--dir", str(self.tmp / "a"), "--unattended")
        self.assertIn("releases/download/afs-worker-v0.1.0/", self.net(), "the newest afs-worker tag, not other-v*")
        self.install("--dir", str(self.tmp / "b"), "--unattended")
        text = self.bashrc()
        self.assertEqual(text.count("# >>> afs-worker >>>"), 1)
        self.assertIn(f"{self.tmp}/b/bin", text)
        self.assertNotIn(f"{self.tmp}/a/bin", text)

    def test_no_path_leaves_bashrc_alone_and_help_works_through_a_pipe(self):
        self.install("--dir", str(self.tmp / "a"), "--no-path", "--unattended")
        self.assertFalse((self.home / ".bashrc").exists())
        self.assertIn("bash -s -- [--tag TAG]", self.install("--help").stdout)

    def test_a_private_repo_falls_back_to_gh(self):
        self.env["FAKE_CURL_DOWN"] = "1"
        self.install("--tag", "v0.1.0", "--dir", str(self.tmp / "a"), "--unattended")
        self.assertIn("gh release download afs-worker-v0.1.0", self.net())
        self.assertTrue((self.tmp / "a/bin/afs-worker").exists())

    def test_a_release_from_before_this_installer_still_lands_in_the_folder_and_on_the_path(self):
        # afs-worker 0.1.0's wrapper links ~/.local/bin and knows its folder only from AFS_WORKER_HOME
        old_root = self.tmp / "old"
        for name, src in pw.CONTENTS.items():
            (old_root / src).parent.mkdir(parents=True, exist_ok=True)
            (old_root / src).write_bytes((ROOT / src).read_bytes())
        wrapper = subprocess.run(["git", "-C", str(ROOT), "show", "f5f1821:tools/afs-worker.sh"], capture_output=True,
                                 text=True)
        if wrapper.returncode:
            self.skipTest("the 0.1.0 wrapper isn't in this checkout's history")
        (old_root / "tools/afs-worker.sh").write_text(wrapper.stdout)
        shutil.rmtree(self.release)
        pw.build("0.1.0", self.release, root=old_root)
        target = self.tmp / "custom"
        r = self.install("--tag", "0.1.0", "--dir", str(target), "--unattended", "--worker-id", "wsl-a")
        self.assertNotIn("No such file", r.stdout + r.stderr)
        self.assertTrue((target / "bin/afs-worker").exists())
        self.assertIn(f'export AFS_WORKER_HOME="{target}"', self.bashrc())
        env = {**self.env, "AFS_WORKER_HOME": str(target)}          # what a new shell gets from .bashrc
        status = subprocess.run([str(target / "bin/afs-worker"), "status"], env=env, capture_output=True,
                                text=True).stdout
        self.assertIn(f"config:  {target}/config.yaml", status)

    def test_a_bad_checksum_or_tag_installs_nothing(self):
        (self.release / "afs-worker-0.1.0.tar.gz.sha256").write_text("0" * 64 + "  afs-worker-0.1.0.tar.gz\n")
        r = self.install("--tag", "0.1.0", "--dir", str(self.tmp / "a"), "--unattended", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("checksum mismatch", r.stderr)
        self.assertFalse((self.tmp / "a/bin").exists())
        r = self.install("--tag", "latest", "--dir", str(self.tmp / "a"), ok=False)
        self.assertIn("isn't afs-worker-vX.Y.Z", r.stderr)

if __name__ == "__main__":
    unittest.main()
