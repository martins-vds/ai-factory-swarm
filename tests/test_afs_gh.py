"""afs-gh: in a local orchestrator session, `gh pr create` runs as the AFS GitHub App and the rest as the operator,
so the operator can approve the PRs the orchestrator opens (M7: stand-in #53 could never be signed off)."""
import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

FAKE_GH = '#!/bin/sh\necho "gh $* token=${GH_TOKEN:-none}"\n'


class Wrapper(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.gh = self.d / "gh"
        self.gh.write_text(FAKE_GH)
        self.gh.chmod(0o755)

    def run_gh(self, *args, **env_extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_TOKEN", "AFS_APP_TOKEN", "AFS_APP_CLIENT_ID", "AFS_APP_PRIVATE_KEY_FILE")}
        env.update(AFS_REAL_GH=str(self.gh), **env_extra)
        return subprocess.run([sys.executable, str(ROOT / "tools/afs-gh"), *args], capture_output=True, text=True,
                              env=env)

    def test_only_pr_create_runs_as_the_app(self):
        r = self.run_gh("pr", "create", "--repo", "o/r", "--title", "t", AFS_APP_TOKEN="app-token")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gh pr create --repo o/r --title t token=app-token", r.stdout)
        for args in (("issue", "create", "--title", "x"), ("pr", "merge", "53"), ("api", "user")):
            r = self.run_gh(*args, AFS_APP_TOKEN="app-token")
            self.assertIn("token=none", r.stdout, args)            # the operator's own gh login

    def test_pr_create_without_the_app_is_refused_with_the_reason(self):
        r = self.run_gh("pr", "create", "--repo", "o/r")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("can't be signed off by you", r.stderr)


class Launcher(unittest.TestCase):
    def test_the_shim_is_installed_only_with_the_app_configured(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("afs_orchestrate", str(ROOT / "tools/afs-orchestrate"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("afs_orchestrate", loader))
        loader.exec_module(mod)
        d = pathlib.Path(tempfile.mkdtemp())
        bin_ = d / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(FAKE_GH)
        (bin_ / "gh").chmod(0o755)
        env = {"PATH": str(bin_)}
        mod.install_gh_shim(d / "home", env)
        self.assertEqual(env["PATH"], str(bin_))                    # not configured: a warning, no shim
        env = {"PATH": str(bin_), "AFS_APP_CLIENT_ID": "Iv1.x", "AFS_APP_PRIVATE_KEY_FILE": "/k.pem"}
        mod.install_gh_shim(d / "home", env)
        self.assertTrue(env["PATH"].startswith(str(d / "home/gh-shim")))
        self.assertEqual(env["AFS_REAL_GH"], str(bin_ / "gh"))
        self.assertIn("afs-gh", (d / "home/gh-shim/gh").read_text())


class Jwt(unittest.TestCase):
    def test_the_jwt_is_signed_rs256_with_openssl_for_the_client_id(self):
        import afs_app_token
        d = pathlib.Path(tempfile.mkdtemp())
        key = d / "k.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
        token = afs_app_token.jwt("Iv1.abc", key, now=1_700_000_000)
        head, body, sig = token.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(head))), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(body))),
                         {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "Iv1.abc"})
        pub = d / "pub.pem"
        subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
        (d / "sig").write_bytes(base64.urlsafe_b64decode(pad(sig)))
        v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(d / "sig")],
                           input=f"{head}.{body}".encode(), capture_output=True)
        self.assertEqual(v.returncode, 0, v.stderr)


if __name__ == "__main__":
    unittest.main()
