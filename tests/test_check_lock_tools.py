"""check_lock: a tool pinned per architecture (ADR-0086)."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def check(tool):
    lock = json.loads((ROOT / "skills.lock.json").read_text())
    lock["tools"] = [tool]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(lock, f)
    return subprocess.run([sys.executable, str(ROOT / "tools/check_lock.py"), "--lock", f.name],
                          capture_output=True, text=True)


RTK = {"name": "rtk", "repo": "rtk-ai/rtk", "version": "1.1.0", "license": "Apache-2.0",
       "asset": "x.tar.gz", "assets": {"x86_64": "x.tar.gz", "aarch64": "a.tar.gz"}}


class ToolAssetsTest(unittest.TestCase):
    def test_the_real_lock_pins_an_arm_build_of_rtk(self):
        rtk = json.loads((ROOT / "skills.lock.json").read_text())["tools"][0]
        self.assertIn("aarch64", rtk["assets"], "WSL on Windows on ARM runs local sessions")

    def test_consistent_assets_pass(self):
        self.assertEqual(check(RTK).returncode, 0)

    def test_asset_must_be_the_x86_64_build_cloud_runners_use(self):
        r = check(dict(RTK, asset="a.tar.gz"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("assets.x86_64", r.stderr)

    def test_an_unknown_architecture_is_refused(self):
        r = check(dict(RTK, assets={**RTK["assets"], "riscv": "r.tar.gz"}))
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown architectures", r.stderr)


if __name__ == "__main__":
    unittest.main()
