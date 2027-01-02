#!/usr/bin/env python3
"""Skill updates must not undo our own edits to vendored skills."""

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True
import port_selected_agent_skills as porter  # noqa: E402


def skill(name, description, body):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"


class SkillLocalEditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = pathlib.Path(temporary.name)

    def port(self, version):
        """Prepare upstream `version` of full-send, as the updater does."""
        source = self.dir / version / "full-send"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text(skill("full-send", "Ship it", version))
        (self.dir / "LICENSE").write_text("MIT License\n")
        return porter.prepare_skill(
            source_root=source.parent, source_path="full-send", source_repo="fixture", source_ref=version,
            license_path=self.dir / "LICENSE", name="full-send", staging_root=self.dir / version / "staged",
        )

    def test_edited_skill_is_kept_and_untouched_skill_is_updated(self):
        edited, untouched = self.dir / "edited", self.dir / "untouched"
        for destination in (edited, untouched):
            self.assertEqual(porter.atomic_install(self.port(f"v1-{destination.name}"), destination), "updated")
        with (edited / "SKILL.md").open("a") as file:
            file.write("Our merge gate\n")
        new = self.port("v2")
        self.assertEqual(porter.atomic_install(new, edited), "kept local edits")
        self.assertIn("Our merge gate", (edited / "SKILL.md").read_text())
        self.assertEqual(porter.atomic_install(new, untouched), "updated")
        self.assertIn("v2", (untouched / "SKILL.md").read_text())
        self.assertEqual(porter.atomic_install(new, untouched), "current")

    def test_incomplete_skill_is_repaired(self):
        destination, upstream = self.dir / "installed", self.port("v1")
        for name in ("SKILL.md", "LICENSE", "UPSTREAM"):
            for damage in (pathlib.Path.unlink, lambda path: path.write_text("")):
                with self.subTest(name=name):
                    porter.atomic_install(upstream, destination)
                    damage(destination / name)
                    self.assertEqual(porter.atomic_install(upstream, destination), "updated")
                    self.assertEqual((destination / name).read_bytes(), (upstream / name).read_bytes())

    def update(self, script, name, upstream):
        """Run an updater over an installed skill that has our short description."""
        installed = self.dir / "opencode/skills" / name / "SKILL.md"
        installed.parent.mkdir(parents=True)
        installed.write_text(skill(name, r"Ours \n & short", "old body"))
        upstream.mkdir(parents=True)
        (upstream / "SKILL.md").write_text(skill(name, "Long upstream text", "description: new body"))
        subprocess.run(
            ["bash", str(SCRIPTS / script), str(self.dir / "opencode")], check=True, capture_output=True,
            env=dict(os.environ, HOME=str(self.dir), PATH=f"{self.dir / 'bin'}:{os.environ['PATH']}"),
        )
        self.assertEqual(installed.read_text(), skill(name, r"Ours \n & short", "description: new body"))

    def test_frontend_design_update_keeps_our_description(self):
        plugin = ".claude/plugins/marketplaces/claude-plugins-official/plugins/frontend-design/skills/frontend-design"
        self.update("update_frontend_design_skill.sh", "frontend-design", self.dir / plugin)

    def test_swiftui_update_keeps_our_description(self):
        repository = self.dir / "repository"
        git = self.dir / "bin/git"
        git.parent.mkdir()
        git.write_text(f'#!/bin/sh\nfor target; do :; done\ncp -R "{repository}" "$target"\n')
        git.chmod(0o755)
        repository.mkdir()
        (repository / "LICENSE").write_text("MIT License\n")
        self.update("update_swiftui_expert_skill.sh", "swiftui-expert-skill", repository / "skills/swiftui-expert-skill")


if __name__ == "__main__":
    unittest.main()
