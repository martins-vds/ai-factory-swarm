"""understand.py creates its SDK session with config discovery, and without it where the runtime refuses."""
import asyncio
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import understand  # noqa: E402


class FakeClient:
    def __init__(self, refuse):
        self.refuse, self.calls = refuse, []

    async def create_session(self, **kw):
        self.calls.append(kw["enable_config_discovery"])
        if kw["enable_config_discovery"] and self.refuse:
            raise RuntimeError(self.refuse)
        return "session"


class CreateSessionTest(unittest.TestCase):
    a = types.SimpleNamespace(dir=pathlib.Path("/x"), plugin=pathlib.Path("/ua"), model=None)

    def create(self, refuse):
        client = FakeClient(refuse)
        return asyncio.run(understand.create_session(client, None, self.a)), client.calls

    def test_discovery_first(self):
        self.assertEqual(self.create(None), ("session", [True]))

    def test_without_discovery_where_user_extensions_break_it(self):
        """WSL 2026-12-20: JsonRpcError -32603, extensionSdkPath is required when standalone extensions are
        requested; the full local build failed in 2 s."""
        msg = "Failed to initialize standalone session extensions: extensionSdkPath is required"
        self.assertEqual(self.create(msg), ("session", [True, False]))

    def test_other_errors_still_fail(self):
        with self.assertRaises(RuntimeError):
            self.create("quota exhausted")


if __name__ == "__main__":
    unittest.main()
