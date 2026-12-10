#!/usr/bin/env python3
"""Fetch public test geometry into /tmp and run all four lens acceptance cases."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import importlib.util
import subprocess
import sys
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

from articulated_example import write_example  # noqa: E402
PUBLIC_ROBOTS = "https://github.com/Gepetto/example-robot-data.git"
PUBLIC_ROBOTS_COMMIT = "8f5f4206ef32a3604d3c8f615e11e0c5554fc2dd"   # pinned, as the STEP sample is
PUBLIC_STEP = "https://raw.githubusercontent.com/trimesh/cascadio/0e8668de01bb3659c753d49efbe2395e4299e6b7/tests/models/featuretype.STEP"


def run(command: list[str], *, env: dict[str, str] | None = None, expect: set[int] = {0}) -> subprocess.CompletedProcess[str]:
    print("$ " + " ".join(command))
    result = subprocess.run(command, text=True, capture_output=True, env=env, timeout=1200)
    if result.stdout:
        print(result.stdout.rstrip())
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    print(f"[exit {result.returncode}]")
    if result.returncode not in expect:
        raise RuntimeError(f"command failed with exit {result.returncode}: {command}")
    return result


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    work = (args.work or Path("/tmp") / f"robo-render-acceptance-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}").resolve()
    if work.exists():
        raise SystemExit(f"acceptance work directory already exists: {work}")
    sources = work / "sources"
    specs = work / "specs"
    outputs = work / "outputs"
    sources.mkdir(parents=True)
    specs.mkdir()
    outputs.mkdir()

    robot_repo = sources / "example-robot-data"
    run(["git", "clone", "--filter=blob:none", "--sparse", "--no-checkout", PUBLIC_ROBOTS, str(robot_repo)])
    run(["git", "-C", str(robot_repo), "sparse-checkout", "set", "robots/so_arm_description"])
    run(["git", "-C", str(robot_repo), "checkout", "--quiet", PUBLIC_ROBOTS_COMMIT])
    commit = run(["git", "-C", str(robot_repo), "rev-parse", "HEAD"]).stdout.strip()
    if commit != PUBLIC_ROBOTS_COMMIT:
        raise RuntimeError(f"public robot checkout is at {commit}, not the pinned {PUBLIC_ROBOTS_COMMIT}")
    urdf = robot_repo / "robots" / "so_arm_description" / "urdf" / "so101.urdf"
    if not urdf.is_file():
        raise RuntimeError("public URDF fetch did not produce the expected file")
    step = sources / "featuretype.STEP"
    urllib.request.urlretrieve(PUBLIC_STEP, step)
    print(f"fetched STEP: {PUBLIC_STEP} -> {step} ({step.stat().st_size} bytes)")

    arm_spec = specs / "arm-care.json"
    arm_spec.write_text(
        "{\n"
        '  "schemaVersion":1, "title":"Which links of this arm need care?", "style":"warm",\n'
        f'  "assets":[{{"id":"arm","path":{json.dumps(str(urdf))},\n'
        f'    "packageRoots":{{"example-robot-data":{json.dumps(str(robot_repo))}}}}}],\n'
        '  "highlights":[{"target":"arm/lower_arm_link","color":"#ef4444"},{"target":"arm/wrist_link","color":"#f59e0b"}],\n'
        '  "labels":[{"target":"arm/lower_arm_link","text":"Long sweep — protect clearance"},\n'
        '    {"target":"arm/wrist_link","text":"Tight pinch and cable zone"}],\n'
        '  "jointValues":{"shoulder_pan":0.35,"shoulder_lift":-0.55,"elbow_flex":0.75},\n'
        '  "views":[{"id":"risk-overview","position":[0.65,0.48,0.65],"target":[0,0.2,0],"fov":34}]\n'
        "}\n",
        encoding="utf-8",
    )
    scene_spec = specs / "scene.json"
    write_json(scene_spec, {
        "schemaVersion": 1, "title": "Clearance volume", "style": "dark",
        "assets": [
            {"id": "base", "primitive": {"type": "box", "size": [0.5, 0.08, 0.35]}, "color": "#94a3b8"},
            {"id": "keepout", "primitive": {"type": "cylinder", "radius": 0.1, "height": 0.4}, "color": "#f59e0b", "opacity": 0.3, "pose": {"position": [0, 0.22, 0]}},
        ],
        "labels": [{"target": "keepout", "text": "Keep clear"}],
    })
    left = specs / "left.json"
    right = specs / "right.json"
    write_json(left, {"schemaVersion": 1, "title": "Before", "assets": [{"id": "part", "primitive": {"type": "box", "size": [0.4, 0.15, 0.2]}, "color": "#94a3b8"}]})
    write_json(right, {"schemaVersion": 1, "title": "After", "assets": [{"id": "part", "primitive": {"type": "box", "size": [0.4, 0.15, 0.2]}, "color": "#10b981"}]})
    compare_spec = specs / "compare.json"
    write_json(compare_spec, {"schemaVersion": 1, "title": "Before and after", "compare": [{"id": "before", "title": "Before", "spec": "left.json"}, {"id": "after", "title": "After", "spec": "right.json"}]})
    faces_spec = specs / "faces.json"
    write_json(faces_spec, {"schemaVersion": 1, "title": "Analytic face inspection", "style": "blueprint", "assets": [{"id": "part", "path": str(step), "upAxis": "Z"}], "labels": [{"target": "part", "text": "Click a face"}]})

    joint_spec = write_example(specs / "joint-animation")
    cases = [
        ("articulated", arm_spec, outputs / "articulated"),
        ("scene", scene_spec, outputs / "scene"),
        ("compare", compare_spec, outputs / "compare"),
        ("scene", ROOT / "examples" / "scene-animation.json", outputs / "animation"),
        ("articulated", joint_spec, outputs / "joint-animation"),
    ]
    for lens, source, output in cases:
        run([sys.executable, str(SCRIPTS / "validate_spec.py"), str(source)])
        run([sys.executable, str(SCRIPTS / "build_viewer.py"), str(source), "--lens", lens, "--out", str(output)])
        run([sys.executable, str(SCRIPTS / "validate_spec.py"), str(output / "assets" / "scene-spec.json"), "--emitted"])
        run([sys.executable, str(ROOT / "tests" / "check_output.py"), str(output)])

    # The STEP adapter needs its pinned cadquery-ocp (OCP). With it importable the faces lens builds;
    # without it the build must refuse DEPENDENCY_MISSING.
    faces_status = "built"
    if importlib.util.find_spec("OCP") is not None:
        run([sys.executable, str(SCRIPTS / "validate_spec.py"), str(faces_spec)])
        run([sys.executable, str(SCRIPTS / "build_viewer.py"), str(faces_spec), "--lens", "faces", "--out", str(outputs / "faces")])
        run([sys.executable, str(SCRIPTS / "validate_spec.py"), str(outputs / "faces" / "assets" / "scene-spec.json"), "--emitted"])
        run([sys.executable, str(ROOT / "tests" / "check_output.py"), str(outputs / "faces")])
    else:
        faces_status = "typed-refusal"
        refusal = run([sys.executable, str(SCRIPTS / "build_viewer.py"), str(faces_spec), "--lens", "faces", "--out", str(outputs / "faces")], expect={2})
        if "DEPENDENCY_MISSING" not in refusal.stderr:
            raise RuntimeError("faces adapter failed without the required typed refusal")

    for output in sorted(outputs.iterdir()):
        if output.is_dir():
            print(f"TREE {output}")
            for path in sorted(item for item in output.rglob("*") if item.is_file()):
                print(f"  {path.relative_to(output)} {path.stat().st_size}")
    print(json.dumps({
        "acceptance": "PASS",
        "work": str(work),
        "publicRobotCommit": commit,
        "armSpecLines": len(arm_spec.read_text(encoding="utf-8").splitlines()),
        "faces": faces_status,
        "outputs": sorted(path.name for path in outputs.iterdir() if path.is_dir()),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
