#!/usr/bin/env python3
"""Validate the commit's plugin assets and optionally ask Codex to load them.

Use --codex for a read-only smoke check with the installed Codex app server.
Neither mode installs plugins or changes the user's Codex configuration.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import selectors
import subprocess
import tempfile
import time
from pathlib import Path

from sync_plugins import ROOT, generated_files


# Collection plugins expose several peer skills, each opening one source, and no
# umbrella skill named after the plugin. Every other plugin exposes exactly one skill.
COLLECTIONS = {"robo-docs"}
# Every other plugin depends on the core, which holds the updater. Its one skill is the
# update command, so it is invoked as /fuzzydroid:update rather than /fuzzydroid:fuzzydroid.
CORE = "fuzzydroid"
MAIN_SKILLS = {CORE: "update"}


def check_links(name: str, skill: Path, directory: Path) -> list[str]:
    errors = []
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", skill.read_text()):
        if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
            continue
        path = (skill.parent / target.split("#", 1)[0]).resolve()
        if not path.is_relative_to(directory.resolve()) or not path.is_file():
            errors.append(f"{name}: missing or external internal reference: {target}")
    return errors


def check_plugin_layout(
    name: str,
    directory: Path,
    collections: set[str] = COLLECTIONS,
    main_skills: dict[str, str] = MAIN_SKILLS,
) -> list[str]:
    """Keep host discovery to the declared entry points and verify their local links."""
    errors = []
    actual = set(directory.rglob("SKILL.md"))
    if any((directory / "commands").rglob("*.md")):
        errors.append(
            f"{name}: commands/ exposes extra Claude entry points; use internal workflows"
        )
    if name in collections:
        if not actual:
            errors.append(f"{name}: a collection plugin needs at least one skill")
        for skill in sorted(actual):
            if skill.parent.parent != directory / "skills":
                errors.append(f"{name}: nested skill {skill.relative_to(directory)}")
                continue
            if not re.search(rf"^name: {re.escape(skill.parent.name)}$", skill.read_text(), re.MULTILINE):
                errors.append(f"{name}: {skill.relative_to(directory)} name must match its folder")
            errors.extend(check_links(name, skill, directory))
        return errors
    skill = main_skills.get(name, name)
    main = directory / "skills" / skill / "SKILL.md"
    if actual != {main}:
        errors.append(
            f"{name}: expected only skills/{skill}/SKILL.md; found "
            + ", ".join(str(p.relative_to(directory)) for p in sorted(actual))
        )
    if main.is_file():
        if not re.search(rf"^name: {re.escape(skill)}$", main.read_text(), re.MULTILINE):
            errors.append(f"{name}: main skill name must be {skill}")
        errors.extend(check_links(name, main, directory))
    return errors


def check_core(root: Path, catalog: dict, core: str = CORE) -> list[str]:
    """The core plugin ships the update notice hook, and every other plugin depends on it.

    Versions are tools/release.mjs check's concern: it compares every manifest with VERSION.
    """
    errors = []
    if core not in [entry["name"] for entry in catalog["plugins"]]:
        return [f"{core}: the core plugin is missing from the marketplace"]
    for entry in catalog["plugins"]:
        manifest = json.loads((root / entry["source"] / ".claude-plugin/plugin.json").read_text())
        dependencies = manifest.get("dependencies", [])
        if entry["name"] == core:
            if dependencies:
                errors.append(f"{core}: the core plugin must not depend on other plugins")
            if not (root / entry["source"] / "hooks/hooks.json").is_file():
                errors.append(f"{core}: hooks/hooks.json is missing")
        elif core not in dependencies:
            errors.append(f"{entry['name']}: .claude-plugin/plugin.json must depend on {core}")
    return errors


def check_files() -> list[str]:
    errors = []
    catalog = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    for entry in catalog["plugins"]:
        errors.extend(check_plugin_layout(entry["name"], ROOT / entry["source"]))
    errors.extend(check_core(ROOT, catalog))
    for path, expected in generated_files().items():
        if not path.is_file() or path.read_text() != expected:
            errors.append(f"{path.relative_to(ROOT)}: run tools/sync_plugins.py")
    # Include untracked additions and staged deletions in the release candidate.
    names = (
        subprocess.check_output(
            ["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"], cwd=ROOT
        )
        .decode()
        .split("\0")
    )
    for name in sorted(set(names) - {""}):
        path = ROOT / name
        if not path.is_file():
            continue
        if "/tutorials/" in name and name.startswith("plugins/"):
            errors.append(
                f"{name}: personal tutorials belong outside installable plugins"
            )
        if path.stat().st_size >= 100 * 1024 * 1024:
            errors.append(f"{name}: exceeds GitHub's 100 MiB file limit")
        if path.suffix == ".py":
            try:
                ast.parse(path.read_text(), filename=name)
            except (SyntaxError, UnicodeError) as exc:
                errors.append(f"{name}: {exc}")
        if path.name == "SKILL.md":
            if len(path.relative_to(ROOT / "plugins").parts) != 4:
                errors.append(f"{name}: nested tutorial would be discovered as a skill")
            text = path.read_text()
            front = text.split("---", 2)[1] if text.startswith("---\n") else ""
            fields = dict(
                re.findall(r"^(name|description): (.+)$", front, re.MULTILINE)
            )
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", fields.get("name", "")):
                errors.append(f"{name}: invalid skill name")
            if not 1 <= len(fields.get("description", "")) <= 1024:
                errors.append(f"{name}: description must contain 1–1024 characters")
    return errors


def check_codex() -> None:
    """Exercise the real host parser with explicit repo discovery context."""
    with tempfile.TemporaryFile(mode="w+") as log:
        process = subprocess.Popen(
            ["codex", "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
            bufsize=1,
        )
        assert process.stdin is not None and process.stdout is not None

        def request(request_id: int, method: str, params: dict) -> dict:
            process.stdin.write(
                json.dumps({"id": request_id, "method": method, "params": params})
                + "\n"
            )
            process.stdin.flush()
            deadline = time.monotonic() + 30
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while time.monotonic() < deadline:
                    if not selector.select(timeout=1):
                        continue
                    line = process.stdout.readline()
                    if not line:
                        raise RuntimeError("Codex app server exited unexpectedly")
                    response = json.loads(line)
                    if response.get("id") == request_id:
                        if "error" in response:
                            raise RuntimeError(f"{method}: {response['error']}")
                        return response["result"]
            raise TimeoutError(f"Codex did not answer {method} within 30 seconds")

        try:
            request(
                1,
                "initialize",
                {
                    "clientInfo": {"name": "fuzzydroid-check", "version": "0.1.0"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            process.stdin.write('{"method":"initialized","params":{}}\n')
            process.stdin.flush()
            result = request(2, "plugin/list", {"cwds": [str(ROOT)]})
            marketplace = next(
                (
                    m
                    for m in result["marketplaces"]
                    if m["name"] == "fuzzydroid"
                    and Path(m["path"]) == ROOT / ".agents/plugins/marketplace.json"
                ),
                None,
            )
            if marketplace is None:
                raise RuntimeError("Codex did not discover the repo marketplace")
            catalog = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
            for index, entry in enumerate(catalog["plugins"], 10):
                name = entry["name"]
                plugin = request(
                    index,
                    "plugin/read",
                    {"marketplacePath": marketplace["path"], "pluginName": name},
                )["plugin"]
                directory = ROOT / entry["source"]
                expected = {f"{name}:{skill.parent.name}" for skill in (directory / "skills").glob("*/SKILL.md")}
                actual = {s["name"] for s in plugin["skills"]}
                if actual != expected:
                    raise RuntimeError(
                        f"{name}: discovered skills {actual}, expected {expected}"
                    )
                mcp = directory / ".mcp.json"
                expected_servers = (
                    set(json.loads(mcp.read_text())["mcpServers"])
                    if mcp.exists()
                    else set()
                )
                if set(plugin["mcpServers"]) != expected_servers:
                    raise RuntimeError(
                        f"{name}: bundled MCP servers were not discovered"
                    )
                print(
                    f"Codex loaded {name}: {len(actual)} skills, {len(expected_servers)} MCP servers"
                )
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true")
    args = parser.parse_args()
    errors = check_files()
    if errors:
        print("\n".join(errors))
        return 1
    if args.codex:
        check_codex()
    print("Plugin packaging checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
