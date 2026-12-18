"""Regression checks for the public plugin surface, without installing a host."""

import json
import tempfile
import unittest
from pathlib import Path

from check_plugins import check_core, check_plugin_layout
from sync_plugins import ROOT, generated_files


class PluginLayoutTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.plugin = Path(self.temporary.name)
        self.main = self.plugin / "skills/example/SKILL.md"
        self.main.parent.mkdir(parents=True)
        self.main.write_text("---\nname: example\ndescription: Example\n---\n")

    def check(self):
        return check_plugin_layout("example", self.plugin)

    def test_internal_workflow_is_allowed(self):
        workflow = self.main.parent / "references/workflows/setup.md"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("# Setup\n")
        self.main.write_text(
            self.main.read_text() + "[Setup](references/workflows/setup.md)\n"
        )
        self.assertEqual(self.check(), [])

    def test_additional_or_nested_skill_is_rejected(self):
        for relative in ["skills/setup/SKILL.md", "skills/example/references/SKILL.md"]:
            with self.subTest(relative=relative):
                extra = self.plugin / relative
                extra.parent.mkdir(parents=True, exist_ok=True)
                extra.write_text("---\nname: setup\ndescription: Setup\n---\n")
                self.assertTrue(self.check())
                extra.unlink()

    def test_collection_of_peer_skills_is_allowed(self):
        self.main.unlink()
        for source in ["alpha", "beta"]:
            skill = self.plugin / f"skills/{source}/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {source}\ndescription: {source}\n---\n")
        self.assertEqual(check_plugin_layout("example", self.plugin, {"example"}), [])

    def test_collection_rejects_misnamed_or_nested_skill(self):
        self.main.write_text("---\nname: wrong\ndescription: Example\n---\n")
        self.assertTrue(check_plugin_layout("example", self.plugin, {"example"}))
        self.main.write_text("---\nname: example\ndescription: Example\n---\n")
        nested = self.main.parent / "references/SKILL.md"
        nested.parent.mkdir(parents=True)
        nested.write_text("---\nname: references\ndescription: x\n---\n")
        self.assertTrue(check_plugin_layout("example", self.plugin, {"example"}))

    def test_peer_skills_need_the_collection_allowlist(self):
        extra = self.plugin / "skills/setup/SKILL.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("---\nname: setup\ndescription: Setup\n---\n")
        self.assertTrue(self.check())

    def test_plugin_commands_directory_is_rejected(self):
        command = self.plugin / "commands/setup.md"
        command.parent.mkdir()
        command.write_text("# Setup\n")
        self.assertTrue(self.check())

    def test_missing_main_is_rejected(self):
        self.main.unlink()
        self.assertTrue(self.check())

    def test_broken_or_external_workflow_is_rejected(self):
        for target in ["references/workflows/missing.md", "../../../../outside.md"]:
            with self.subTest(target=target):
                self.main.write_text(
                    "---\nname: example\n---\n" + f"[Setup]({target})\n"
                )
                self.assertTrue(self.check())

    def test_core_exposes_its_named_skill_only(self):
        self.main.unlink()
        update = self.plugin / "skills/update/SKILL.md"
        update.parent.mkdir(parents=True)
        update.write_text("---\nname: update\ndescription: Update\n---\n")
        self.assertEqual(check_plugin_layout("example", self.plugin, set(), {"example": "update"}), [])
        self.assertTrue(self.check())
        update.write_text("---\nname: example\ndescription: Update\n---\n")
        self.assertTrue(check_plugin_layout("example", self.plugin, set(), {"example": "update"}))


class CoreDependencyTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.catalog = {"plugins": []}
        self.add("fuzzydroid", [])
        (self.root / "plugins/fuzzydroid/hooks").mkdir()
        (self.root / "plugins/fuzzydroid/hooks/hooks.json").write_text("{}")
        self.add("fusion", ["fuzzydroid"])

    def add(self, name, dependencies):
        folder = self.root / "plugins" / name / ".claude-plugin"
        folder.mkdir(parents=True)
        manifest = {"name": name, "version": "1.0.0", "dependencies": dependencies}
        (folder / "plugin.json").write_text(json.dumps(manifest))
        self.catalog["plugins"].append({"name": name, "source": f"./plugins/{name}"})

    def test_plugins_depending_on_the_core_pass(self):
        self.assertEqual(check_core(self.root, self.catalog), [])

    def test_a_plugin_without_the_core_dependency_is_rejected(self):
        self.add("kicad", [])
        self.assertEqual(
            check_core(self.root, self.catalog),
            ["kicad: .claude-plugin/plugin.json must depend on fuzzydroid"],
        )

    def test_the_core_needs_its_hook_and_no_dependencies(self):
        (self.root / "plugins/fuzzydroid/hooks/hooks.json").unlink()
        self.assertEqual(check_core(self.root, self.catalog), ["fuzzydroid: hooks/hooks.json is missing"])
        self.catalog["plugins"] = self.catalog["plugins"][1:]
        self.assertEqual(
            check_core(self.root, self.catalog),
            ["fuzzydroid: the core plugin is missing from the marketplace"],
        )


class GeneratedManifestTest(unittest.TestCase):
    def test_codex_manifests_carry_the_release_version_and_core_dependency(self):
        expected = (ROOT / "VERSION").read_text().strip()
        manifests = {
            path: json.loads(text)
            for path, text in generated_files().items()
            if path.name == "plugin.json"
        }
        self.assertTrue(manifests)
        for path, manifest in manifests.items():
            with self.subTest(plugin=path.parent.parent.name):
                self.assertEqual(manifest["version"], expected)
                if path.parent.parent.name != "fuzzydroid":
                    self.assertIn("fuzzydroid", manifest["dependencies"])


if __name__ == "__main__":
    unittest.main()
