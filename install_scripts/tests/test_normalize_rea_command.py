#!/usr/bin/env python3
import json
import pathlib
import sys
import tomllib
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from normalize_rea_command import normalize


class NormalizeReaCommandTests(unittest.TestCase):
    def test_opencode_commands_become_bare_rea(self):
        for command in (
            ["/opt/homebrew/bin/node", "/opt/homebrew/bin/rea", "mcp"],
            ["/opt/homebrew/bin/node", "rea", "mcp"],
            ["/home/user/.local/bin/rea", "mcp"],
            ["rea", "mcp"],
        ):
            for indent in (None, 2):
                with self.subTest(command=command, indent=indent):
                    fixed = normalize(json.dumps({"command": command}, indent=indent))
                    self.assertEqual(json.loads(fixed), {"command": ["rea", "mcp"]})

    def test_codex_commands_become_bare_rea(self):
        for command, args in (
            ("/opt/homebrew/bin/node", '["/opt/homebrew/bin/rea", "mcp"]'),
            ("/opt/homebrew/bin/node", '["rea", "mcp"]'),
            ("/opt/homebrew/bin/rea", '["mcp"]'),
            ("rea", '[ "mcp" ]'),
        ):
            with self.subTest(command=command, args=args):
                fixed = normalize(f'[mcp_servers.rea]\ncommand = "{command}"\nargs = {args}\n')
                self.assertEqual(
                    tomllib.loads(fixed)["mcp_servers"]["rea"], {"command": "rea", "args": ["mcp"]}
                )

    def test_other_node_servers_are_unchanged(self):
        text = 'command = "/opt/homebrew/bin/node"\nargs = ["server.js", "mcp"]\n["/usr/bin/node", "area", "mcp"]\n'
        self.assertEqual(normalize(text), text)


if __name__ == "__main__":
    unittest.main()
