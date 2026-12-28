"""tools/afs-session-setup: the steps that prepare a clone for an agent session, cloud or local (ADR-0085)."""
import importlib.machinery
import importlib.util
import io
import contextlib
import json
import os
import pathlib
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools/afs-session-setup"
loader = importlib.machinery.SourceFileLoader("afs_session_setup", str(TOOL))
spec = importlib.util.spec_from_loader("afs_session_setup", loader)
ss = importlib.util.module_from_spec(spec)
loader.exec_module(ss)

PINS = {"rtk": {"repo": "rtk-ai/rtk", "version": "1.1.0", "asset": "rtk.tar.gz"}, "python": "3.12",
        "pip_packages": ["jsonschema", "pyyaml", "lizard"],
        "understand_anything": {"repo": "o/ua", "commit": "c" * 40, "patches": []},
        "source_build_outputs": ["target/"], "in_repo_source": True}
PROFILE = {"services": {"compose": "compose.yaml", "test": ["db"],
                        "env": {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "15432", "POSTGRES_DB": "lending"}}}
COMPOSE = """services:
  db:
    image: postgres:17
    ports: ["127.0.0.1:15432:5432"]
    healthcheck: {test: ["CMD", "pg_isready"]}
"""

# A stand-in docker: logs every call, answers `compose config` from the real file's ports and `ps -q`/`inspect`
# with a container and its address.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": a, "project": os.environ.get("COMPOSE_PROJECT_NAME"),
                        "overlay": os.environ.get("AFS_COMPOSE_OVERLAY")}) + "\n")
if "config" in a:
    print(json.dumps({"services": {"db": {"ports": [{"host_ip": "127.0.0.1", "published": "15432", "target": 5432}]}}}))
elif "ps" in a and "-q" in a:
    print("cid123")
elif a[:1] == ["inspect"]:
    print("172.18.0.5 ")
elif "port" in a:
    print("127.0.0.1:49153")
if "up" in a and os.environ.get("FAKE_UP_FAILS"):
    sys.exit(1)
"""


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.root = self.tmp / "clone"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.jsonl"
        self.old_env = dict(os.environ)
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        os.environ["FAKE_LOG"] = str(self.log)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)

    def harness(self, pins=PINS, profile=PROFILE):
        tools = self.root / ".migration/harness/tools"
        tools.mkdir(parents=True, exist_ok=True)
        (self.root / ".migration/harness/session-setup.json").write_text(json.dumps(pins))
        (self.root / ".migration/profile.yaml").write_text(yaml.safe_dump(profile))
        (self.root / "compose.yaml").write_text(COMPOSE)
        for name in ("afs-services", "afs_trace.py"):
            (tools / name).write_bytes((ROOT / "tools" / name).read_bytes())

    def setup(self, **kw):
        self.env_file, self.path_file = self.tmp / "session.env", self.tmp / "session.path"
        return ss.Setup(self.root, self.root / ".afs-local", self.env_file, self.path_file, out=lambda m: None, **kw)

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def exported(self):
        return dict(l.split("=", 1) for l in self.env_file.read_text().splitlines())


class ServicesTest(Base):
    def setUp(self):
        super().setUp()
        executable(self.bin / "docker", FAKE_DOCKER)
        self.harness()

    def test_isolated_services_are_the_sessions_own_project_with_no_published_ports(self):
        self.assertEqual(self.setup(isolate="li-01-20261219").run_steps(["services"]), [])
        up = next(c for c in self.calls() if "up" in c["argv"])
        self.assertEqual(up["project"], "afs-li-01-20261219", "parallel sessions never share a database")
        overlay = pathlib.Path(up["overlay"])
        self.assertEqual(up["argv"][:6], ["compose", "-f", "compose.yaml", "-f", str(overlay), "up"])
        self.assertIn("ports: !reset []", overlay.read_text(), "nothing listens on the machine's interfaces")

    def test_a_failed_up_takes_its_own_project_down(self):
        # M7: on an ARM machine the amd64 db exited 255; the exited container and network stayed behind
        os.environ["FAKE_UP_FAILS"] = "1"
        failed = self.setup(isolate="orchestrator").run_steps(["services"])
        self.assertEqual(failed, ["services"])
        argvs = [c["argv"] for c in self.calls()]
        up = next(i for i, a in enumerate(argvs) if "up" in a)
        down = [a for a in argvs[up + 1:] if "down" in a]
        self.assertTrue(down, argvs)
        self.assertEqual(self.calls()[argvs.index(down[0])]["project"], "afs-orchestrator")

    def test_the_session_reaches_each_service_through_a_socket_file(self):
        setup = self.setup(isolate="s1")
        self.addCleanup(setup.stop_relay)
        self.assertEqual(setup.run_steps(["services"]), [])
        env = self.exported()
        sock = self.root / ".afs-local/s/db-5432.sock"
        self.assertEqual(env["AFS_SERVICES_SOCKETS"], f"127.0.0.1:15432={sock}",
                         "the profile's loopback port, served from a socket the sandbox can reach")
        self.assertEqual((env["POSTGRES_HOST"], env["POSTGRES_PORT"]), ("127.0.0.1", "15432"),
                         "services.env stays as the profile wrote it")
        self.assertEqual(env["COMPOSE_PROJECT_NAME"], "afs-s1")
        self.assertTrue(sock.is_socket(), "the relay serves it")
        pid = int((self.root / ".afs-local/relay.pid").read_text())
        setup.run_steps(["down"])
        self.assertFalse(sock.exists(), "down removes the sockets")
        for _ in range(100):      # the relay is this test's child: reap it once it has gone
            try:
                if os.waitpid(pid, os.WNOHANG)[0] == pid:
                    break
            except ChildProcessError:   # already reaped by subprocess's own clean-up: gone
                break
            import time
            time.sleep(0.05)
        else:
            self.fail("down stops the relay")

    def test_two_published_services_each_get_their_own_socket(self):
        profile = {"services": {**PROFILE["services"], "test": ["db", "mq"]}}
        self.harness(profile=profile)
        fake = FAKE_DOCKER.replace('"target": 5432}]}}', '"target": 5432}]}, "mq": {"ports": [{"published": "5672", '
                                                         '"target": 5672}]}}')
        executable(self.bin / "docker", fake)
        (self.root / "compose.yaml").write_text(COMPOSE + "  mq:\n    image: rabbitmq\n    ports: [\"127.0.0.1:5672:5672\"]\n"
                                              "    healthcheck: {test: [\"CMD\", \"true\"]}\n")
        setup = self.setup(isolate="s1")
        self.addCleanup(setup.stop_relay)
        self.assertEqual(setup.run_steps(["services"]), [])
        spec = self.exported()["AFS_SERVICES_SOCKETS"].split()
        self.assertEqual([e.split("=")[0] for e in spec], ["127.0.0.1:15432", "127.0.0.1:5672"])

    def test_ports_reach_publishes_each_port_again_on_a_free_loopback_port(self):
        setup = self.setup(isolate="s1", reach="ports")
        self.assertEqual(setup.run_steps(["services"]), [])
        overlay = (self.root / ".afs-local/compose.isolate.yaml").read_text()
        self.assertIn('ports: !override ["127.0.0.1::5432"]', overlay, "loopback only, a port Docker picks")
        env = self.exported()
        self.assertEqual((env["POSTGRES_HOST"], env["POSTGRES_PORT"], env["POSTGRES_DB"]),
                         ("127.0.0.1", "49153", "lending"), "only the port variable moves")
        self.assertNotIn("AFS_SERVICES_SOCKETS", env, "no sockets outside Copilot's sandbox")
        self.assertFalse((self.root / ".afs-local/relay.pid").exists(), "no relay")
        self.assertEqual(env["COMPOSE_PROJECT_NAME"], "afs-s1", "afs-services check finds the session's project")

    def test_down_removes_only_the_sessions_project(self):
        self.setup(isolate="s1").run_steps(["down"])
        down = self.calls()[-1]
        self.assertEqual(down["project"], "afs-s1")
        self.assertIn("down", down["argv"])
        self.assertIn("-v", down["argv"])

    def test_without_isolation_the_profile_env_is_left_to_afs_services(self):
        self.assertEqual(self.setup().run_steps(["services"]), [])
        up = next(c for c in self.calls() if "up" in c["argv"])
        self.assertIsNone(up["project"])
        self.assertIsNone(up["overlay"])

    def test_no_docker_is_a_failed_step_and_the_next_steps_still_run(self):
        (self.bin / "docker").unlink()
        os.environ["PATH"] = str(self.bin) + os.pathsep + "/usr/bin:/bin"
        if any((pathlib.Path(d) / "docker").exists() for d in ("/usr/bin", "/bin")):
            self.skipTest("this machine has docker in /usr/bin")
        self.assertEqual(self.setup(isolate="s1").run_steps(["services", "snapshot"]), ["services"])


class ToolsTest(Base):
    def test_rtk_comes_from_the_pinned_release_into_the_session_bin(self):
        self.harness()
        payload = self.tmp / "payload"
        payload.mkdir()
        executable(payload / "rtk", "#!/bin/sh\necho rtk 1.1.0\n")
        tarball = self.tmp / "rtk.tar.gz"
        with tarfile.open(tarball, "w:gz") as t:
            t.add(payload / "rtk", arcname="rtk-dir/rtk")
        executable(self.bin / "curl", f"#!/bin/sh\necho \"$@\" >> {self.tmp}/curl.txt\n"
                                      f"while [ \"$1\" != -o ]; do shift; done; cp {tarball} \"$2\"\n")
        self.assertEqual(self.setup().run_steps(["rtk"]), [])
        self.assertIn("https://github.com/rtk-ai/rtk/releases/download/v1.1.0/rtk.tar.gz",
                      (self.tmp / "curl.txt").read_text())
        self.assertTrue(os.access(self.root / ".afs-local/bin/rtk", os.X_OK))
        self.assertEqual(self.path_file.read_text().split(), [str(self.root / ".afs-local/bin")])

    def test_rtk_build_follows_the_machine_architecture(self):
        rtk = {"asset": "x86.tgz", "assets": {"x86_64": "x86.tgz", "aarch64": "arm.tgz"}}
        self.assertEqual(ss.rtk_asset(rtk, "aarch64"), "arm.tgz", "WSL on Windows on ARM")
        self.assertEqual(ss.rtk_asset(rtk, "arm64"), "arm.tgz")
        self.assertEqual(ss.rtk_asset(rtk, "AMD64"), "x86.tgz")
        self.assertEqual(ss.rtk_asset({"asset": "x86.tgz"}, "x86_64"), "x86.tgz", "older pins: x86_64 only")
        with self.assertRaisesRegex(ss.SetupError, r"riscv64.*pinned: aarch64, x86_64"):
            ss.rtk_asset(rtk, "riscv64")

    def test_an_arm_machine_downloads_the_arm_build(self):
        self.harness(pins={**PINS, "rtk": {**PINS["rtk"], "assets": {"x86_64": "rtk.tar.gz", "aarch64": "arm.tgz"}}})
        executable(self.bin / "curl", f"#!/bin/sh\necho \"$@\" >> {self.tmp}/curl.txt\nexit 22\n")
        orig = ss.platform.machine
        ss.platform.machine = lambda: "aarch64"
        try:
            self.assertEqual(self.setup().run_steps(["rtk"]), ["rtk"])
        finally:
            ss.platform.machine = orig
        self.assertIn("/download/v1.1.0/arm.tgz", (self.tmp / "curl.txt").read_text())

    def test_python_is_a_uv_venv_with_the_pinned_version_and_the_dev_requirements(self):
        self.harness()
        (self.root / "requirements-dev.txt").write_text("pytest\n")
        executable(self.bin / "uv", f"#!/bin/sh\necho \"$@\" >> {self.tmp}/uv.txt\n"
                                    "if [ \"$1\" = venv ]; then for a; do d=$a; done; mkdir -p $d/bin; "
                                    "printf '#!/bin/sh\\nexit 1\\n' > $d/bin/python; chmod +x $d/bin/python; fi\n")
        self.assertEqual(self.setup().run_steps(["python"]), [])
        uv = (self.tmp / "uv.txt").read_text().splitlines()
        venv = self.root / ".afs-local/venv"
        self.assertEqual(uv[0], f"venv -q --allow-existing --python 3.12 {venv}")
        self.assertEqual(uv[1], f"pip install -q --python {venv}/bin/python jsonschema pyyaml lizard")
        self.assertEqual(uv[2], f"pip install -q --python {venv}/bin/python -r {self.root}/requirements-dev.txt")
        self.assertEqual(self.exported()["VIRTUAL_ENV"], str(venv))
        self.assertEqual(self.path_file.read_text().split(), [f"{venv}/bin"], "hooks' python3 is the venv's")

    def fake_uv(self, python_target=None):
        """uv that logs its args and UV_PYTHON_INSTALL_DIR; the venv's python links to python_target or is a file."""
        link = (f'ln -sf {python_target} $d/bin/python' if python_target else
                "printf '#!/bin/sh\\nexit 1\\n' > $d/bin/python; chmod +x $d/bin/python")
        executable(self.bin / "uv", f"#!/bin/sh\necho \"$@ | ${{UV_PYTHON_INSTALL_DIR:-none}}\" >> {self.tmp}/uv.txt\n"
                                    f"if [ \"$1\" = venv ]; then for a; do d=$a; done; mkdir -p $d/bin; {link}; fi\n")

    def test_a_sandboxed_session_gets_its_python_and_caches_inside_the_clone(self):
        self.harness()
        home = self.root / ".afs-local"
        interp = home / "python/cpython-3.12/bin/python3.12"
        interp.parent.mkdir(parents=True)
        executable(interp, "#!/bin/sh\nexit 1\n")
        self.fake_uv(interp)
        self.assertEqual(self.setup(isolate="s1").run_steps(["python"]), [])
        first = (self.tmp / "uv.txt").read_text().splitlines()[0]
        self.assertTrue(first.endswith(f"| {home / 'python'}"), "uv installs the pinned Python in the clone")
        env = self.exported()
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], str(home / "cache/ms-playwright"))
        self.assertEqual(env["XDG_CACHE_HOME"], str(home / "cache"))

    def test_a_sandboxed_venv_linking_outside_the_clone_fails(self):
        self.harness()
        self.fake_uv("/usr/bin/env")              # what uv did before: the interpreter in the user's home
        self.assertEqual(self.setup(isolate="s1").run_steps(["python"]), ["python"])

    def test_an_unsandboxed_session_uses_uvs_usual_python(self):
        self.harness()
        self.fake_uv("/usr/bin/env")
        self.assertEqual(self.setup(isolate="s1", reach="ports").run_steps(["python"]), [])
        self.assertTrue((self.tmp / "uv.txt").read_text().splitlines()[0].endswith("| none"))
        self.assertNotIn("PLAYWRIGHT_BROWSERS_PATH", self.exported())

    def test_without_uv_the_python_step_fails(self):
        self.harness()
        os.environ["PATH"] = str(self.bin)
        self.assertEqual(self.setup().run_steps(["python"]), ["python"])

    def test_before_bootstrap_the_pinned_steps_skip(self):
        self.assertEqual(self.setup().run_steps(["rtk", "python", "services", "snapshot", "understand"]), [])

    def test_a_home_inside_the_clone_is_kept_out_of_commits(self):
        self.setup().run_steps([])
        self.assertIn("/.afs-local/", (self.root / ".git/info/exclude").read_text().splitlines())


class RuntimesTest(Base):
    """ADR-0089: the JDK the profile declares becomes JAVA_HOME, first on the PATH."""

    def jdk(self, root, name, major):
        home = root / name
        (home / "bin").mkdir(parents=True)
        executable(home / "bin/java", f'#!/bin/sh\necho \'openjdk version "{major}.0.9" 2026-10-21\' >&2\n')
        return home

    def setUp(self):
        super().setUp()
        self.jvm = self.tmp / "jvm"
        self.jdk(self.jvm, "java-25-openjdk-arm64", 25)
        self.j17 = self.jdk(self.jvm, "java-17-openjdk-arm64", 17)
        self.jdk(self.jvm, "java-1.17.0-openjdk-arm64-broken", 11)    # a name that lies about its version

    def test_a_jdk_is_found_by_the_version_it_reports(self):
        self.assertEqual(ss.find_jdk("17", env={}, jvm_dir=self.jvm), str(self.j17))
        self.assertIsNone(ss.find_jdk("21", env={}, jvm_dir=self.jvm))
        runner = self.jdk(self.tmp / "hosted", "Java_Temurin-Hotspot_jdk/17.0.13-11/x64", 17)
        self.assertEqual(ss.find_jdk("17", env={"JAVA_HOME_17_X64": str(runner)}, jvm_dir=self.jvm), str(runner),
                         "a runner's JAVA_HOME_17_X64 comes first")

    def test_the_step_exports_the_declared_jdk_first_on_the_path(self):
        profile = {**PROFILE, "source": {"stacks": ["java-17", "maven"]},
                   "target": {"stacks": {"backend": ["python-3.13"]}}}
        self.harness(profile=profile)
        (self.root / ".migration/harness/tools/check_runtime.py").write_bytes((ROOT / "tools/check_runtime.py").read_bytes())
        orig = ss.find_jdk
        ss.find_jdk = lambda want: orig(want, env={}, jvm_dir=self.jvm)
        try:
            self.assertEqual(self.setup().run_steps(["runtimes"]), [])
            self.assertEqual(self.exported()["JAVA_HOME"], str(self.j17))
            self.assertEqual(self.path_file.read_text().split(), [str(self.j17 / "bin")])
            profile["source"]["stacks"] = ["java-21"]
            self.harness(profile=profile)
            self.assertEqual(self.setup().run_steps(["runtimes"]), ["runtimes"], "no JDK 21: setup says so")
        finally:
            ss.find_jdk = orig

    def test_no_declared_java_is_nothing_to_do(self):
        self.harness()
        (self.root / ".migration/harness/tools/check_runtime.py").write_bytes((ROOT / "tools/check_runtime.py").read_bytes())
        self.assertEqual(self.setup().run_steps(["runtimes"]), [])


class DotnetTest(Base):
    """ADR-0100: the .NET SDK the profile declares: the PATH's when it has one, else installed into DIR/dotnet."""

    def profile(self, want):
        return {**PROFILE, "target": {"stacks": {"backend": [f"dotnet-{want}"]}}}

    def install_tool(self, sdks=()):
        (self.root / ".migration/harness/tools/check_runtime.py").write_bytes(
            (ROOT / "tools/check_runtime.py").read_bytes())
        # shadows any real dotnet on the PATH (GitHub's runners have several SDKs, an 11.x among them)
        executable(self.bin / "dotnet", "#!/bin/sh\n" + "".join(f"echo '{v} [/usr/share/dotnet/sdk]'\n" for v in sdks))

    def test_an_sdk_on_the_path_is_used(self):
        self.harness(profile=self.profile("11"))
        self.install_tool(sdks=["8.0.404", "11.0.100"])
        self.assertEqual(self.setup().run_steps(["runtimes"]), [])
        env = self.tmp / "session.env"
        self.assertNotIn("DOTNET_ROOT", env.read_text() if env.exists() else "")

    def test_a_missing_sdk_is_installed_into_the_session_home(self):
        self.harness(profile=self.profile("11"))
        self.install_tool()
        script = self.tmp / "dotnet-install.sh"
        script.write_text('while [ $# -gt 0 ]; do case "$1" in --install-dir) d="$2"; shift;; --channel) c="$2"; '
                          'shift;; esac; shift; done; mkdir -p "$d/sdk/${c%.0}.0.100"; echo "$c" > "$d/channel"\n')
        orig = ss.DOTNET_INSTALL
        ss.DOTNET_INSTALL = script.as_uri()
        try:
            s = self.setup()
            self.assertEqual(s.run_steps(["runtimes"]), [])
            root = s.home / "dotnet"
            self.assertEqual((root / "channel").read_text().strip(), "11.0")
            self.assertEqual(self.exported()["DOTNET_ROOT"], str(root))
            self.assertIn(str(root), self.path_file.read_text().split())
            self.assertEqual(ss.dotnet_sdk(root, "11"), "11.0.100")
            self.assertIsNone(ss.dotnet_sdk(root, "1"))
        finally:
            ss.DOTNET_INSTALL = orig

    def test_an_sdk_older_than_a_built_tool_needs_is_refused_before_any_install(self):
        # M7 drill: dotnet-2 installed SDK 2.1.202, then building crap4csharp with it crashed on ICU
        built = {"name": "crap4csharp", "runtime": "8.0", "build": {"project": "p.csproj"}}
        self.harness(pins={**PINS, "dotnet_tools": [built, {"name": "dotnet-stryker", "runtime": "10.0",
                                                             "nuget": {"package_id": "x", "version": "1"}}]},
                     profile=self.profile("2"))
        self.install_tool()
        orig = ss.DOTNET_INSTALL
        ss.DOTNET_INSTALL = (self.tmp / "never-fetched.sh").as_uri()
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                self.assertEqual(self.setup().run_steps(["runtimes"]), ["runtimes"])
        finally:
            ss.DOTNET_INSTALL = orig
        self.assertIn("declares dotnet-2, but crap4csharp (a stack pack tool) is built with the target's SDK and "
                      "needs .NET 8.0 or later; declare dotnet-8 or newer", err.getvalue())
        self.assertNotIn("couldn't be fetched", err.getvalue())         # refused before the installer

    def test_an_sdk_at_or_above_the_floor_is_not_refused(self):
        built = {"name": "crap4csharp", "runtime": "8.0", "build": {"project": "p.csproj"}}
        self.harness(pins={**PINS, "dotnet_tools": [built]}, profile=self.profile("11"))
        self.install_tool(sdks=["11.0.100"])
        self.assertEqual(self.setup().run_steps(["runtimes"]), [])

    def test_an_unreachable_installer_says_what_to_do(self):
        self.harness(profile=self.profile("11"))
        self.install_tool()
        orig = ss.DOTNET_INSTALL
        ss.DOTNET_INSTALL = (self.tmp / "missing.sh").as_uri()
        try:
            self.assertEqual(self.setup().run_steps(["runtimes"]), ["runtimes"])
        finally:
            ss.DOTNET_INSTALL = orig


class DotnetToolsTest(Base):
    """ADR-0100: the .NET tools the stack packs pin, installed into DIR/dotnet-tools and put on the PATH."""

    TOOLS = [{"name": "crap4csharp", "command": "crap4csharp", "runtime": "8.0",
              "source": {"repo": "martins-vds/crap4csharp", "commit": "a" * 40},
              "build": {"project": "src/Crap4CSharp/Crap4CSharp.csproj", "package_id": "Microsoft.Crap4CSharp",
                        "version": "1.1.0"}},
             {"name": "dotnet-stryker", "command": "dotnet-stryker", "nuget": {"package_id": "dotnet-stryker",
                                                                              "version": "5.2.0"}}]

    def fake_dotnet(self, runtimes="Microsoft.NETCore.App 8.0.11 [/usr/share/dotnet/shared/Microsoft.NETCore.App]"):
        log = self.tmp / "dotnet.log"
        executable(self.bin / "dotnet", f"""#!/bin/sh
echo "$@" >> {log}
case "$1" in
  --list-runtimes) echo '{runtimes}';;
  --version) echo 11.0.101;;
  tool) while [ $# -gt 0 ]; do [ "$1" = --tool-path ] && d="$2"; shift; done; mkdir -p "$d"; touch "$d/installed";;
esac
""")
        executable(self.bin / "git", f"#!/bin/sh\necho git \"$@\" >> {log}\n")
        return log

    def test_nuget_and_source_built_tools_are_installed_and_put_on_the_path(self):
        self.harness(pins={**PINS, "dotnet_tools": self.TOOLS})
        log = self.fake_dotnet()
        s = self.setup()
        self.assertEqual(s.run_steps(["tools"]), [])
        calls = log.read_text().splitlines()
        self.assertTrue(any(c.startswith("git ") and "github.com/martins-vds/crap4csharp.git" in c and "a" * 40 in c
                            for c in calls), calls)
        self.assertTrue(any(c.startswith("pack ") and "Crap4CSharp.csproj" in c for c in calls))
        self.assertTrue(any("Microsoft.Crap4CSharp --version 1.1.0 --add-source" in c for c in calls))
        self.assertTrue(any("dotnet-stryker --version 5.2.0" in c for c in calls))
        self.assertIn(str(s.home / "dotnet-tools"), self.path_file.read_text().split())

    def test_a_missing_runtime_is_installed_beside_the_sdk(self):
        self.harness(pins={**PINS, "dotnet_tools": self.TOOLS[:1]})
        self.fake_dotnet(runtimes="Microsoft.NETCore.App 11.0.1 [/usr/share/dotnet/shared/Microsoft.NETCore.App]")
        script = self.tmp / "dotnet-install.sh"
        script.write_text(f'echo "$@" >> {self.tmp}/install.log\n')
        orig = ss.DOTNET_INSTALL
        ss.DOTNET_INSTALL = script.as_uri()
        try:
            s = self.setup()
            self.assertEqual(s.run_steps(["tools"]), [])
        finally:
            ss.DOTNET_INSTALL = orig
        installs = (self.tmp / "install.log").read_text().splitlines()
        self.assertTrue(any("--channel 11.0" in c for c in installs), "the profile's SDK moves beside the runtime")
        self.assertTrue(any("--runtime dotnet --channel 8.0" in c for c in installs))
        self.assertEqual(self.exported()["DOTNET_ROOT"], str(s.home / "dotnet"))

    def test_no_pinned_tools_is_nothing_to_do(self):
        self.harness()
        self.assertEqual(self.setup().run_steps(["tools"]), [])

    def test_the_harness_tools_go_on_the_path(self):
        # M7: the orchestrator's shell said `afs-where: command not found`; skills call tools by name
        self.harness()
        self.assertEqual(self.setup().run_steps(["tools"]), [])
        self.assertIn(str(self.root / ".migration/harness/tools"), self.path_file.read_text().splitlines())


class SourceTest(Base):
    def test_the_pinned_source_is_checked_out_read_only_and_excluded(self):
        src = self.tmp / "github/acme/legacy.git"
        subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
        (src / "App.java").write_text("class App {}")
        g = ["git", "-C", str(src), "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "init"], check=True)
        subprocess.run(["git", "-C", str(src), "config", "uploadpack.allowAnySHA1InWant", "true"], check=True)
        sha = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.harness()
        (self.root / ".migration/source.lock").write_text(f"repo: acme/legacy\nsha: {sha}\npath: legacy\n")
        # github.com, redirected to the local repo for the test only
        os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{self.tmp}/github/.insteadOf",
                          GIT_CONFIG_VALUE_0="https://github.com/")
        self.assertEqual(self.setup().run_steps(["source"]), [])
        self.addCleanup(subprocess.run, ["chmod", "-R", "u+w", str(self.root / ".source")])
        self.assertEqual((self.root / ".source/App.java").read_text(), "class App {}")
        self.assertEqual((self.root / ".source/App.java").stat().st_mode & 0o222, 0, "no write bits")
        excluded = (self.root / ".git/info/exclude").read_text().splitlines()
        self.assertIn(".source/", excluded)
        self.assertIn("/.source", excluded, "a symlinked .source (a dedicated worktree's) is ignored too")
        self.assertIn("/legacy/target/", excluded, "an in-repo source's build output stays out (ADR-0057)")
        push = subprocess.run(["git", "-C", str(self.root / ".source"), "remote", "get-url", "--push", "origin"],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(push, "DISABLED-read-only-source")


class ReachabilityCheckTest(unittest.TestCase):
    """afs-services check in a sandboxed session: it can't ask Docker, so it connects to each endpoint."""

    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("afs_services_r", str(ROOT / "tools/afs-services"))
        spec = importlib.util.spec_from_loader("afs_services_r", loader)
        self.svc = importlib.util.module_from_spec(spec)
        loader.exec_module(self.svc)

    def test_a_listening_service_is_ok_and_a_closed_port_is_down(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen()
            port = srv.getsockname()[1]
            services = {"compose": "compose.yaml", "test": ["db"]}
            old = os.environ.get("AFS_SERVICES_ENDPOINTS")
            try:
                os.environ["AFS_SERVICES_ENDPOINTS"] = f"db=127.0.0.1:{port}"
                self.assertEqual(self.svc.check(services, pathlib.Path(".")), 0)
                with socket.socket() as closed:
                    closed.bind(("127.0.0.1", 0))
                    free = closed.getsockname()[1]
                os.environ["AFS_SERVICES_ENDPOINTS"] = f"db=127.0.0.1:{free}"
                self.assertEqual(self.svc.check(services, pathlib.Path(".")), 1)
            finally:
                os.environ.pop("AFS_SERVICES_ENDPOINTS", None)
                if old is not None:
                    os.environ["AFS_SERVICES_ENDPOINTS"] = old

    def test_the_overlay_joins_every_compose_command(self):
        old = os.environ.get("AFS_COMPOSE_OVERLAY")
        try:
            os.environ["AFS_COMPOSE_OVERLAY"] = "/x/overlay.yaml"
            self.assertEqual(self.svc.compose({"compose": "compose.yaml"}, pathlib.Path("/r"), "ps"),
                             ["docker", "compose", "-f", "/r/compose.yaml", "-f", "/x/overlay.yaml", "ps"])
        finally:
            os.environ.pop("AFS_COMPOSE_OVERLAY", None)
            if old is not None:
                os.environ["AFS_COMPOSE_OVERLAY"] = old


if __name__ == "__main__":
    unittest.main()


FAKE_UV = """#!/usr/bin/env python3
import json, os, pathlib, sys
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:]}) + "\\n")
if sys.argv[1] == "venv":
    venv = pathlib.Path(sys.argv[-1])
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    (venv / "bin/python").write_text("")
if sys.argv[1:3] == ["pip", "install"] and "--require-hashes" in sys.argv:
    py = pathlib.Path(sys.argv[sys.argv.index("--python") + 1])
    (py.parent / "graphify").write_text("")
"""


class GraphifyTest(Base):
    """ADR-0095: a session builds code graphs with afs-understand, so it gets the pinned Graphify as CI does."""

    def setUp(self):
        super().setUp()
        executable(self.bin / "uv", FAKE_UV)
        self.harness()
        lock = self.root / ".migration/harness/tools/locks/graphify.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_bytes((ROOT / "tools/locks/graphify.lock").read_bytes())

    def test_graphify_is_installed_hash_pinned_in_its_own_venv(self):
        self.assertEqual(self.setup().run_steps(["graphify"]), [])
        venv, install = self.calls()
        self.assertEqual(venv["argv"][:5], ["venv", "-q", "--allow-existing", "--python", "3.12"])
        self.assertIn("--require-hashes", install["argv"])
        self.assertIn("--no-deps", install["argv"])
        self.assertTrue(install["argv"][-1].endswith("tools/locks/graphify.lock"))
        self.assertEqual(self.exported()["AFS_GRAPHIFY"], str(self.root / ".afs-local/graphify-venv/bin/graphify"))

    def test_before_the_harness_is_installed_it_is_skipped(self):
        (self.root / ".migration/harness/tools/locks/graphify.lock").unlink()
        self.assertEqual(self.setup().run_steps(["graphify"]), [])
        self.assertEqual(self.calls(), [])


class HostToolsTest(Base):
    """M7: the Copilot cloud Migrator had no Functions host. The azure-functions pack pins Core Tools as a release
    download, which the tools step installs, checked by sha256."""

    def asset(self):
        import hashlib
        import zipfile
        z = self.tmp / "Azure.Functions.Cli.linux.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("func", "#!/bin/sh\necho 4.17.0\n")
            f.writestr("gozip", "#!/bin/sh\n")
        return z, hashlib.sha256(z.read_bytes()).hexdigest()

    def tool(self, url, sha, arch=None):
        import platform
        arch = arch or platform.machine().lower()
        return {"name": "azure-functions-core-tools", "version": "4.17.0", "command": "func", "executables": ["gozip"],
                "license": "MIT", "assets": {arch: {"url": url, "sha256": sha}}}

    def test_the_download_is_checked_unpacked_made_executable_and_put_on_the_path(self):
        z, sha = self.asset()
        self.harness(pins={**PINS, "host_tools": [self.tool(z.as_uri(), sha)]})
        s = self.setup()
        self.assertEqual(s.run_steps(["tools"]), [])
        dest = s.home / "azure-functions-core-tools-4.17.0"
        self.assertTrue(os.access(dest / "func", os.X_OK))
        self.assertTrue(os.access(dest / "gozip", os.X_OK))
        self.assertIn(str(dest), self.path_file.read_text().split())
        self.assertEqual(s.run_steps(["tools"]), [])          # a second run reuses it

    def test_a_download_whose_checksum_differs_is_refused(self):
        z, _ = self.asset()
        self.harness(pins={**PINS, "host_tools": [self.tool(z.as_uri(), "0" * 64)]})
        s = self.setup()
        self.assertEqual(s.run_steps(["tools"]), ["tools"])
        self.assertFalse((s.home / "azure-functions-core-tools-4.17.0" / "func").exists())

    def test_a_machine_the_pack_has_no_download_for_is_refused(self):
        z, sha = self.asset()
        self.harness(pins={**PINS, "host_tools": [self.tool(z.as_uri(), sha, arch="riscv64")]})
        self.assertEqual(self.setup().run_steps(["tools"]), ["tools"])

    def test_the_azure_functions_pack_pins_core_tools_for_both_architectures_and_passes_the_shape_check(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import check_lock
        pack = json.loads((ROOT / "stacks/azure-functions.json").read_text())
        self.assertEqual(check_lock.pack_shape_errors(pack), [])
        (t,) = pack["host_tools"]
        self.assertEqual((t["command"], sorted(t["assets"])), ("func", ["aarch64", "x86_64"]))
        self.assertIn("func start --port {port}", pack["serve"]["start"])
        broken = dict(pack, host_tools=[dict(t, assets={"x86_64": {"url": "http://x", "sha256": "nope"}})])
        self.assertTrue(any("https `url` and its `sha256`" in e for e in check_lock.pack_shape_errors(broken)))
