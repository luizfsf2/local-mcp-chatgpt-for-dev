"""No credentials, network, subprocess launches or model calls in these tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from herdr_bridge import tunnel


class TunnelTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_dotenv_key_only(self):
        (self.root / ".env").write_text(
            'CONTROL_PLANE_API_KEY="fixture-token"\nUNRELATED_SECRET=fixture-secret\n',
            encoding="utf-8-sig",
        )
        source = {"PATH": "fixture-path"}
        self.assertEqual(tunnel.tunnel_env(self.root, source),
                         {"PATH": "fixture-path", tunnel.KEY: "fixture-token"})
        self.assertEqual(source, {"PATH": "fixture-path"})

    def test_explicit_environment_wins(self):
        (self.root / ".env").write_text("CONTROL_PLANE_API_KEY=fixture-file\n",
                                       encoding="utf-8")
        self.assertEqual(tunnel.tunnel_env(self.root, {tunnel.KEY: "fixture-env"})[tunnel.KEY],
                         "fixture-env")

    def test_missing_or_invalid_key(self):
        with self.assertRaises(tunnel.StartupError):
            tunnel.tunnel_env(self.root, {})
        (self.root / ".env").write_text("UNRELATED_SECRET=fixture-secret\n",
                                       encoding="utf-8")
        with self.assertRaises(tunnel.StartupError) as error:
            tunnel.tunnel_env(self.root, {})
        self.assertNotIn("fixture-secret", str(error.exception))
        with self.assertRaises(tunnel.StartupError):
            tunnel.tunnel_env(self.root, {tunnel.KEY: "fixture\ninvalid"})

    def test_fixed_command_and_forward_slashes(self):
        root = self.root / "project with spaces"
        python = root / ".venv" / "Scripts" / "python.exe"
        client = root / "tunnel-client" / "bin" / "tunnel-client.exe"
        server = root / "dedicated_server.py"
        for path in (python, client, server):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.assertEqual(tunnel.tunnel_command(root, python, root / ".venv"),
                         [str(client), "run", "--profile", "herdr-bridge",
                          "--mcp.command", f'"{python.as_posix()}" "{server.as_posix()}"'])
        with self.assertRaises(tunnel.StartupError):
            tunnel.tunnel_command(root, root / "other.exe", root / ".venv")
        alias = root / ".." / root.name / ".venv"
        self.assertEqual(tunnel.tunnel_command(root, alias / "Scripts" / "python.exe", alias),
                         tunnel.tunnel_command(root, python, root / ".venv"))
        with self.assertRaisesRegex(tunnel.StartupError, "Ambiente virtual diferente"):
            tunnel.tunnel_command(root, python, root)
        client.unlink()
        with self.assertRaises(tunnel.StartupError):
            tunnel.tunnel_command(root, python, root / ".venv")

    def test_missing_sdk_fails_before_start(self):
        with patch.object(tunnel.metadata, "version", side_effect=tunnel.metadata.PackageNotFoundError):
            with self.assertRaises(tunnel.StartupError):
                tunnel.check_sdk()
