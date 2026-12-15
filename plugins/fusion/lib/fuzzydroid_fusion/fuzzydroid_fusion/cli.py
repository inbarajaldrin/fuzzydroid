"""fzd-fusion — CLI harness for Autodesk Fusion 360.

Entry point for the CLI. Provides commands for project management, design
inspection, export, API calls, Python execution, and an interactive REPL.

Architecture:
    CLI (this file) -> core.bridge -> Unix socket / named pipe -> fusion_bridge add-in -> Fusion API
"""

import json
import math
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Optional

import click

from fuzzydroid_fusion import __version__
from fuzzydroid_fusion.core import bridge, names

# ── Helpers ──────────────────────────────────────────────────────────────────


def _output(ctx: click.Context, result: dict) -> None:
    """Print result as JSON or human-readable text based on context."""
    if ctx.obj.get("json_mode"):
        click.echo(json.dumps(result, indent=2))
        return

    status = result.get("status", "unknown")

    if status == "error":
        code = f" [{result['error']}]" if result.get("error") else ""
        click.secho(f"  Error{code}: {result.get('message', 'Unknown error')}", fg="red", err=True)
        if result.get("remedy"):
            click.secho(f"  Remedy: {result['remedy']}", fg="yellow", err=True)
        return

    # Auto-format based on known response shapes
    _format_human(result)


def _format_human(result: dict) -> None:
    """Format a bridge response for human-readable terminal output."""
    # Remove status field for cleaner display
    data = {k: v for k, v in result.items() if k != "status"}

    if not data:
        click.secho("  OK", fg="green")
        return

    # List-type responses
    for list_key in ("projects", "bodies", "components", "matches", "items"):
        if list_key in data:
            items = data[list_key]
            if not items:
                click.echo(f"  No {list_key} found.")
                return
            click.echo()
            for i, item in enumerate(items, 1):
                if isinstance(item, dict):
                    # Timeline items, cached search results, etc.
                    label = item.get("name") or item.get("path") or json.dumps(item)
                    extra_parts = []
                    for k, v in item.items():
                        if k not in ("name", "path"):
                            extra_parts.append(f"{k}={v}")
                    extra = f"  ({', '.join(extra_parts)})" if extra_parts else ""
                    click.echo(f"  {i:3d}. {label}{extra}")
                else:
                    click.echo(f"  {i:3d}. {item}")
            # Print count if available
            count = data.get("count")
            if count is not None:
                click.echo(f"\n  Total: {count}")
            click.echo()
            return

    # Bounding box
    if "min" in data and "max" in data:
        mn = data["min"]
        mx = data["max"]
        click.echo()
        click.echo(f"  Min: X={mn['x']:.3f}  Y={mn['y']:.3f}  Z={mn['z']:.3f}  cm")
        click.echo(f"  Max: X={mx['x']:.3f}  Y={mx['y']:.3f}  Z={mx['z']:.3f}  cm")
        dx = mx["x"] - mn["x"]
        dy = mx["y"] - mn["y"]
        dz = mx["z"] - mn["z"]
        click.echo(f"  Size: {dx:.3f} x {dy:.3f} x {dz:.3f} cm")
        click.echo()
        return

    # Key-value pairs (document info, ping, export result, etc.)
    click.echo()
    max_key_len = max(len(str(k)) for k in data) if data else 0
    for key, value in data.items():
        click.echo(f"  {key:<{max_key_len}}  {value}")
    click.echo()


def _report(ctx: click.Context, result: dict) -> None:
    """Print `result`; exit 1 if it is an error."""
    _output(ctx, result)
    if result.get("status") == "error":
        ctx.exit(1)


def _check_result(result: dict) -> bool:
    """Return True if result indicates success, False on error."""
    return result.get("status") != "error"


# ── Main CLI group ───────────────────────────────────────────────────────────


@click.group(invoke_without_command=True)
@click.option("--json", "json_mode", is_flag=True, default=False,
              help="Output machine-readable JSON.")
@click.option("--socket", "socket_path", default=None,
              help="Bridge Unix socket path (default: auto-discover).")
@click.option("--pipe", "pipe_name", default=None,
              help="Bridge named pipe on Windows (default: auto-discover).")
@click.version_option(version=__version__, prog_name="fzd-fusion")
@click.pass_context
def cli(ctx: click.Context, json_mode: bool, socket_path: Optional[str],
        pipe_name: Optional[str]) -> None:
    """fzd-fusion — Control Fusion 360 from the command line.

    The bridge endpoint is auto-discovered (discovery file, then the default
    Unix socket, or on Windows the named pipe); --socket / --pipe override it.

    Run without a subcommand to enter interactive REPL mode.
    """
    ctx.ensure_object(dict)
    ctx.obj["json_mode"] = json_mode

    # Overrides flow to the bridge module via env vars
    if pipe_name:
        os.environ["FUSION_BRIDGE_PIPE"] = pipe_name
    if socket_path:
        os.environ["FUSION_BRIDGE_SOCKET"] = socket_path

    # If no subcommand given, enter REPL
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


# ── ping ─────────────────────────────────────────────────────────────────────


@cli.command()
@click.pass_context
def ping(ctx: click.Context) -> None:
    """Check bridge connectivity."""
    result = bridge.ping()
    _output(ctx, result)
    if result.get("status") == "error":
        ctx.exit(1)


# ── launch / quit ────────────────────────────────────────────────────────────

# A week: longer than any wait for Fusion, short enough for every clock.
MAX_SECONDS = 7 * 24 * 3600.0


class Seconds(click.ParamType):
    """A positive, finite number of seconds: never inf or nan, which no
    deadline can hold."""

    name = "seconds"

    def convert(self, value, param, ctx):
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            self.fail(f"{value!r} is not a number of seconds", param, ctx)
        if not (math.isfinite(seconds) and 0 < seconds <= MAX_SECONDS):
            self.fail(f"{value!r} is not a number of seconds between 0 and {MAX_SECONDS:.0f}",
                      param, ctx)
        return seconds


SECONDS = Seconds()


def _run_lifecycle(ctx: click.Context, fn, args: list, budget: float, **kwargs) -> None:
    """Run `launch` or `quit` (`fn`), here or, on Windows outside the user's
    desktop, handed off to it (core.handoff) as `fzd-fusion --json <args>`,
    given `budget` seconds."""
    from fuzzydroid_fusion.core import handoff, lifecycle

    try:
        if handoff.needed():
            result, code = handoff.run(["--json", *args], budget)
            _output(ctx, result)
            ctx.exit(code)
            return
        result = fn(**kwargs)
    except lifecycle.LifecycleError as e:
        _output(ctx, e.to_dict())
        ctx.exit(1)
        return
    except lifecycle.PlatformError as e:
        _output(ctx, lifecycle.LifecycleError(e.code, e.message, e.remedy).to_dict())
        ctx.exit(1)
        return
    if ctx.obj.get("json_mode"):
        _output(ctx, result)
    else:
        click.echo(json.dumps(result, indent=2))


@cli.command()
@click.option("--timeout", type=SECONDS, default=300.0, show_default=True,
              help="Seconds to wait for Fusion to become ready.")
@click.pass_context
def launch(ctx: click.Context, timeout: float) -> None:
    """Start Fusion in the background and wait until the bridge can run commands.

    Adopts a Fusion that is already running, and closes "Recovered Documents"
    keeping every file. Fails with a typed error naming what blocks Fusion.
    """
    from fuzzydroid_fusion.core import handoff, lifecycle

    _run_lifecycle(ctx, lifecycle.launch, ["launch", "--timeout", str(timeout)],
                   timeout + handoff.MARGIN, timeout=timeout)


@cli.command("quit")
@click.option("--wait-uploads", is_flag=True, default=False,
              help="Wait for queued cloud uploads to finish before quitting, "
                   "instead of pausing them until the next launch.")
@click.option("--upload-timeout", type=SECONDS, default=600.0, show_default=True,
              help="With --wait-uploads: seconds to wait for uploads.")
@click.option("--timeout", type=SECONDS, default=180.0, show_default=True,
              help="Seconds to wait for Fusion to exit after its Exit command.")
@click.option("--discard-unsaved", is_flag=True, default=False,
              help="Close the documents quit would otherwise refuse to close, discarding "
                   "their unsaved changes.")
@click.pass_context
def quit_cmd(ctx: click.Context, wait_uploads: bool, upload_timeout: float, timeout: float,
             discard_unsaved: bool) -> None:
    """Close every document without saving, then exit Fusion normally.

    Refuses (model_changed), closing nothing, when closing would lose a model
    change; a camera pan is no change. Save those documents to the cloud
    (`save`) or as .f3d (`export f3d`), or pass --discard-unsaved to discard
    the changes deliberately.
    Queued cloud uploads are paused until the next launch. Fails with a typed
    error if Fusion will not quit.
    """
    from fuzzydroid_fusion.core import handoff, lifecycle

    args = ["quit", "--timeout", str(timeout), "--upload-timeout", str(upload_timeout)]
    args += ["--wait-uploads"] * wait_uploads + ["--discard-unsaved"] * discard_unsaved
    budget = timeout + (upload_timeout if wait_uploads else 0) + lifecycle.CLOSE_TIMEOUT \
        + lifecycle.ASSISTANT_WAIT + handoff.MARGIN
    _run_lifecycle(ctx, lifecycle.quit, args, budget, wait_uploads=wait_uploads,
                   upload_timeout=upload_timeout, timeout=timeout,
                   discard_unsaved=discard_unsaved)


# ── project group ────────────────────────────────────────────────────────────


@cli.group()
@click.pass_context
def project(ctx: click.Context) -> None:
    """Manage Fusion 360 projects and files."""
    pass


@project.command("list")
@click.pass_context
def project_list(ctx: click.Context) -> None:
    """List all projects in the data hub."""
    result = bridge.list_projects()
    _output(ctx, result)


@project.command("open")
@click.option("--project", "proj", required=True, help="Project name.")
@click.option("--file", "fname", required=True, help="File name to open.")
@click.option("--folder", "folders", multiple=True, help="Subfolder(s) to navigate (repeat for nested).")
@click.pass_context
def project_open(ctx: click.Context, proj: str, fname: str, folders: tuple[str, ...]) -> None:
    """Open a file from the Fusion data hub."""
    folder_list = list(folders) if folders else None
    result = bridge.open_file(project=proj, file=fname, folders=folder_list)
    _output(ctx, result)


@project.command("search")
@click.option("--term", required=True, help="Search term (case-insensitive).")
@click.pass_context
def project_search(ctx: click.Context, term: str) -> None:
    """Search files across all projects (cloud, slow 30-60s)."""
    if not ctx.obj.get("json_mode"):
        click.echo("  Searching cloud (this may take 30-60s)...")
    result = bridge.search_files(term=term)
    _output(ctx, result)


@project.command("cache")
@click.pass_context
def project_cache(ctx: click.Context) -> None:
    """Build local file index (takes 1-3 minutes)."""
    if not ctx.obj.get("json_mode"):
        click.echo("  Building file cache (this may take 1-3 minutes)...")
    result = bridge.cache_files()
    _output(ctx, result)


@project.command("find")
@click.option("--term", required=True, help="Search term (case-insensitive).")
@click.pass_context
def project_find(ctx: click.Context, term: str) -> None:
    """Search cached file index (instant)."""
    result = bridge.search_cached(term=term)
    _output(ctx, result)


# ── design group ─────────────────────────────────────────────────────────────


@cli.group()
@click.pass_context
def design(ctx: click.Context) -> None:
    """Inspect the active Fusion 360 design."""
    pass


@design.command("info")
@click.pass_context
def design_info(ctx: click.Context) -> None:
    """Active document info (name, bodies, components)."""
    _report(ctx, bridge.get_document())


@design.command("bodies")
@click.pass_context
def design_bodies(ctx: click.Context) -> None:
    """List all bodies in the root component."""
    _report(ctx, bridge.list_bodies())


@design.command("components")
@click.pass_context
def design_components(ctx: click.Context) -> None:
    """List all component occurrences."""
    _report(ctx, bridge.list_components())


@design.command("bbox")
@click.pass_context
def design_bbox(ctx: click.Context) -> None:
    """Bounding box (min/max XYZ in cm)."""
    _report(ctx, bridge.get_bounding_box())


@design.command("timeline")
@click.pass_context
def design_timeline(ctx: click.Context) -> None:
    """Design timeline (feature history)."""
    _report(ctx, bridge.get_timeline())


# ── export group ─────────────────────────────────────────────────────────────


@cli.group()
@click.pass_context
def export(ctx: click.Context) -> None:
    """Export a document (default: the active one)."""
    pass


_PATH_HELP = ("Output path. A relative path is taken from your working folder "
              "(default: outputs/<document>.{ext} there).")


def _which_document(f):
    """The options naming the document a command acts on."""
    f = click.option("--document-id", default=None,
                     help="Id of the open document (Fusion's creationId; `launch` lists them).")(f)
    return click.option("--document", default=None,
                        help="Name of the open document; it must be the only one so named.")(f)


def _fail(ctx: click.Context, result: dict) -> None:
    _output(ctx, result)
    ctx.exit(1)


def _target_document(ctx: click.Context, document: Optional[str], document_id: Optional[str]) -> dict:
    """The document a command acts on, as `get_document` reports it; on a
    failure, prints the typed error and exits 1."""
    if document and document_id:
        raise click.UsageError("Give --document or --document-id, not both.")
    doc = bridge.get_document(document=document, document_id=document_id)
    if doc.get("status") != "ok":
        _fail(ctx, doc)
    if not doc.get("id"):
        from fuzzydroid_fusion.core import addins

        _fail(ctx, {"status": "error", "error": "bridge_restart_required",
                    "message": "The fusion_bridge add-in running in Fusion is older than this CLI: "
                               "it reports no document id, so it cannot be told which document to "
                               "act on.",
                    "remedy": addins.RESTART_REMEDY})
    return doc


def _output_path(path: Optional[str], default: str) -> str:
    """The absolute path an export writes, from the caller's working folder.

    Fusion resolves a relative path against its own working folder, so the CLI
    never sends one.
    """
    return _absolute(path or default)


def _absolute(path: str) -> str:
    """`path` made absolute from this process's working folder."""
    return os.path.abspath(os.path.expanduser(path))


def _export_file(ctx: click.Context, fmt: str, path: Optional[str], document: Optional[str],
                 document_id: Optional[str], overwrite: bool) -> None:
    doc = _target_document(ctx, document, document_id)
    stem = names.file_name(names.document_stem(doc["name"]))
    path = _output_path(path, os.path.join("outputs", f"{stem}.{fmt}"))
    result = bridge.export(fmt=fmt, path=path, document_id=doc["id"], overwrite=overwrite)
    _output(ctx, result)
    if result.get("status") != "ok":
        ctx.exit(1)


def _file_export(fmt: str, what: str):
    @export.command(fmt, help=f"Export as {what}.")
    @click.option("--path", default=None, help=_PATH_HELP.format(ext=fmt))
    @_which_document
    @click.option("--overwrite", is_flag=True, default=False,
                  help="Replace the file at the path; without it an existing file is refused.")
    @click.pass_context
    def command(ctx: click.Context, path: Optional[str], document: Optional[str],
                document_id: Optional[str], overwrite: bool) -> None:
        _export_file(ctx, fmt, path, document, document_id, overwrite)
    return command


export_step = _file_export("step", "STEP (CAD interchange)")
export_stl = _file_export("stl", "STL (mesh/3D printing)")
export_f3d = _file_export("f3d", "F3D (Fusion archive)")


def _find_plugin_scripts_dir() -> Optional[Path]:
    """Locate plugins/fusion/scripts/.

    Resolution order:
      1. $CLAUDE_PLUGIN_ROOT/scripts     (resolved by the main Fusion skill)
      2. Walk up from this file to find a plugins/fusion/scripts directory
         (works for dev clones and marketplace cache)
    """
    env_root = (os.environ.get("CLAUDE_PLUGIN_ROOT") or os.environ.get("PLUGIN_ROOT"))
    if env_root:
        p = Path(env_root) / "scripts"
        if p.is_dir():
            return p
    # cli.py is at plugins/fusion/lib/fuzzydroid_fusion/fuzzydroid_fusion/cli.py
    # so plugins/fusion/scripts/ is a few parents up + /scripts
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "scripts"
        if candidate.is_dir() and (candidate / "export_urdf.py").is_file():
            return candidate
    return None


def _run_export_script(
    script_name: str,
    output_dir: str,
    overrides: Optional[dict] = None,
) -> dict:
    """Load a scripts/export_<fmt>.py file, substitute its CONFIG values,
    and execute it inside Fusion via the bridge.
    """
    scripts_dir = _find_plugin_scripts_dir()
    if not scripts_dir:
        return {
            "status": "error",
            "message": "Could not locate plugins/fusion/scripts/. "
                       "Set CLAUDE_PLUGIN_ROOT to the installed Fusion plugin directory.",
        }
    script_path = scripts_dir / script_name
    if not script_path.is_file():
        return {"status": "error", "message": f"Script not found: {script_path}"}

    code = script_path.read_text(encoding="utf-8")
    # Substitute config constants — match assignments like `NAME = '...'`
    subs = {"OUTPUT_DIR": output_dir}
    if overrides:
        subs.update(overrides)
    for key, value in subs.items():
        pattern = rf"^{re.escape(key)}\s*=\s*['\"][^'\"]*['\"]"
        # repr() quotes a Windows path's backslashes; a function keeps re from reading them.
        replacement = f"{key} = {value!r}"
        code, n = re.subn(pattern, lambda _m: replacement, code, count=1, flags=re.MULTILINE)
        if n == 0:
            return {
                "status": "error",
                "message": f"Could not substitute {key} in {script_name}",
            }
    return bridge.exec_python(code)


# Written into a URDF package folder by `export urdf`: which document it holds,
# and the SHA-256 of each file its last export wrote ("files": null while an
# export runs, or after one failed).
URDF_MARKER = ".fzd-fusion-export.json"

# The SHA-256 of each file in the folder `path` but the marker, by "/"-separated
# path relative to it. Defined in the code run in Fusion.
_URDF_HASHES = """
import hashlib
def hashes(path, marker):
    found = {{}}
    for here, dirs, names in os.walk(path):
        for name in names:
            full = os.path.join(here, name)
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            if rel != marker:
                with open(full, "rb") as f:
                    found[rel] = hashlib.sha256(f.read()).hexdigest()
    return found
"""

# Run in Fusion before the export script: refuse a folder another document's
# export or anything else filled, or whose files changed since this document's
# last export (unless `overwrite`), mark the folder as this document's, and
# make the document active, as the script exports the active one.
_URDF_PREPARE_CODE = """
import json, os, datetime
import adsk.core
path, doc_id, overwrite, marker = {path!r}, {doc_id!r}, {overwrite!r}, {marker!r}
""" + _URDF_HASHES + """
def prepare():
    app = adsk.core.Application.get()
    doc = next((d for d in app.documents if d.creationId == doc_id), None)
    if doc is None:
        return {{"status": "error", "error": "document_not_found",
                "message": "No open document has id " + doc_id,
                "remedy": "Run the command again naming an open document."}}
    where = {{"path": path, "document": doc.name, "document_id": doc_id}}
    if os.path.exists(path) and not os.path.isdir(path):
        return dict(where, status="error", error="export_path_unwritable",
                    message=path + " is a file, not a folder",
                    remedy="Give a --path that names a folder.")
    if os.path.isdir(path) and os.listdir(path) and not overwrite:
        try:
            with open(os.path.join(path, marker), encoding="utf-8") as f:
                owner = json.load(f)
        except (OSError, ValueError):
            owner = {{}}
        if owner.get("document_id") != doc_id:
            return dict(where, status="error", error="export_exists",
                        message=path + " holds files "
                        + ("of an export of " + repr(owner.get("document")) + " (id "
                           + str(owner.get("document_id")) + ")" if owner else
                           "that no `export urdf` wrote"),
                        written_by=owner or None,
                        remedy="Give another --path, or pass --overwrite to write into that folder.")
        recorded = owner.get("files", {{}})
        if recorded is not None:  # null: this document's export that did not finish
            changed = sorted(rel for rel, digest in hashes(path, marker).items()
                             if recorded.get(rel) != digest)
            if changed:
                return dict(where, status="error", error="export_exists",
                            message=path + " holds files changed or added since this document's "
                            "last export, which would be overwritten: " + ", ".join(changed[:20]),
                            changed=changed, written_by=owner,
                            remedy="Keep those changes elsewhere and pass --overwrite, or give "
                                   "another --path.")
    try:
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, marker), "w", encoding="utf-8") as f:
            json.dump({{"document": doc.name, "document_id": doc_id,
                       "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
                       "files": None}}, f)
    except OSError as e:
        return dict(where, status="error", error="export_path_unwritable",
                    message="The folder " + path + " cannot be written: " + str(e),
                    remedy="Give a --path in a folder that can be written.")
    activated = not doc.isActive
    if activated:
        doc.activate()
    return dict(where, status="ok", activated=activated)
print(json.dumps(prepare()))
"""


# Run in Fusion after the export script: record the hash of each file the
# export wrote in the folder's marker.
_URDF_RECORD_CODE = """
import json, os
path, marker = {path!r}, {marker!r}
""" + _URDF_HASHES + """
def record():
    try:
        with open(os.path.join(path, marker), encoding="utf-8") as f:
            owner = json.load(f)
        owner["files"] = hashes(path, marker)
        with open(os.path.join(path, marker), "w", encoding="utf-8") as f:
            json.dump(owner, f)
    except (OSError, ValueError) as e:
        return {{"status": "error", "error": "export_path_unwritable", "path": path,
                "message": "The export's record " + os.path.join(path, marker)
                + " could not be written: " + str(e),
                "remedy": "Give a --path in a folder that can be written."}}
    return {{"status": "ok"}}
print(json.dumps(record()))
"""


def _exec_json(code: str) -> dict:
    """Run `code` in Fusion; the JSON object it printed last, or a typed error."""
    r = bridge.exec_python(code)
    if r.get("status") != "ok":
        return r
    out = (r.get("output") or "").strip()
    if not out.startswith("ERROR:"):
        try:
            return json.loads(out.splitlines()[-1])
        except (IndexError, ValueError):
            pass
    return {"status": "error", "error": "export_failed",
            "message": f"The code run in Fusion failed: {out[:1500]}",
            "remedy": "Tell the user what `message` says."}


@export.command("urdf")
@click.option("--path", default=None,
              help="Output folder for the URDF package. A relative path is taken from your "
                   "working folder (default: outputs/<document>_urdf there).")
@click.option("--pkg-name", default=None,
              help="ROS 2 package name (default: <name>_description).")
@click.option("--robot-name", default=None,
              help="Robot name in the URDF (default: <name>).")
@_which_document
@click.option("--overwrite", is_flag=True, default=False,
              help="Write into a folder that holds files other than this document's last export "
                   "wrote, or files changed since; without it such a folder is refused.")
@click.pass_context
def export_urdf(
    ctx: click.Context,
    path: Optional[str],
    pkg_name: Optional[str],
    robot_name: Optional[str],
    document: Optional[str],
    document_id: Optional[str],
    overwrite: bool,
) -> None:
    """Export as URDF (ROS 2 package: a folder, not a single file).

    <document> is the document's name without its version, with spaces and
    characters a file name cannot hold made underscores; <name> is it as a ROS
    name: lowercase letters, digits and underscores. The document is made
    active, since the export script works on the active design.
    """
    doc = _target_document(ctx, document, document_id)
    stem = names.document_stem(doc["name"])
    robot_name = robot_name or names.ros_name(stem)
    pkg_name = pkg_name or f"{names.ros_name(stem)}_description"
    path = _output_path(path, os.path.join("outputs", f"{names.file_name(stem)}_urdf"))
    prepared = _exec_json(_URDF_PREPARE_CODE.format(path=path, doc_id=doc["id"], overwrite=overwrite,
                                                    marker=URDF_MARKER))
    if prepared.get("status") != "ok":
        _fail(ctx, prepared)
    overrides = {"PKG_NAME": pkg_name, "ROBOT_NAME": robot_name}
    ran = _run_export_script("export_urdf.py", path, overrides)
    if ran.get("status") != "ok":
        _fail(ctx, ran)
    out = (ran.get("output") or "").strip()
    try:
        exported = json.loads(out)
    except ValueError:
        exported = {"status": "error", "message": out[:1500] or "the export script printed nothing"}
    if exported.get("status") != "success":
        _fail(ctx, {"status": "error", "error": "export_failed",
                    "message": f"The URDF export of {doc['name']!r} failed: "
                               f"{exported.get('message')}",
                    "trace": exported.get("trace"), "path": path,
                    "remedy": "Check the design follows the exporter recipe (a `base_link` "
                              "component, clean component names); then run the export again."})
    recorded = _exec_json(_URDF_RECORD_CODE.format(path=path, marker=URDF_MARKER))
    if recorded.get("status") != "ok":
        _fail(ctx, recorded)
    result = {"status": "ok", "path": path, "pkg_name": pkg_name, "robot_name": robot_name,
              "document": doc["name"], "document_id": doc["id"],
              "activated": prepared.get("activated"),
              **{k: exported[k] for k in ("links", "joints", "files") if k in exported},
              # The export keeps the model as it is now, so it becomes the baseline.
              "baseline": bridge.record_baseline("export_urdf", document_id=doc["id"])}
    _output(ctx, result)


# ── save ─────────────────────────────────────────────────────────────────────


@cli.command("save")
@_which_document
@click.option("--description", default="", help="Version description.")
@click.option("--project", default=None,
              help="Project to save the document into as a new file, under --name. A document "
                   "never saved needs it; a saved one gets a new version where it is without it.")
@click.option("--folder", "folders", multiple=True,
              help="Folder inside --project (repeat for nested folders).")
@click.option("--name", default=None, help="With --project: the name to save it as.")
@click.pass_context
def save_cmd(ctx: click.Context, document: Optional[str], document_id: Optional[str],
             description: str, project: Optional[str], folders: tuple[str, ...],
             name: Optional[str]) -> None:
    """Save a document to the user's Fusion cloud (default: the active one).

    A saved document gets a new version where it is; with --project it is
    saved there as a new file. quit then counts the document as unchanged.
    """
    if document and document_id:
        raise click.UsageError("Give --document or --document-id, not both.")
    if (folders or name) and not project:
        raise click.UsageError("--folder and --name need --project.")
    if project and not name:
        raise click.UsageError("--project needs --name.")
    result = bridge.save_document(document=document, document_id=document_id,
                                  description=description, project=project,
                                  folders=list(folders), name=name)
    if result.get("status") == "error" and not result.get("error") and str(
            result.get("message", "")).startswith("Unknown command"):
        from fuzzydroid_fusion.core import addins

        result = {
            "status": "error", "error": "bridge_restart_required",
            "message": "The fusion_bridge add-in running in Fusion predates `save`; Fusion loads "
                       "the installed add-in when it next starts.",
            "remedy": addins.RESTART_REMEDY,
        }
    _output(ctx, result)
    if result.get("status") == "error":
        ctx.exit(1)


# ── api group ────────────────────────────────────────────────────────────────


@cli.group()
@click.pass_context
def api(ctx: click.Context) -> None:
    """Generic Fusion 360 API access."""
    pass


@api.command("call")
@click.option("--path", "api_path", required=True, help="Dotted API path.")
@click.option("--args", "args_json", default=None, help="JSON array of positional arguments.")
@click.option("--store-as", default=None, help="Store result for later $name references.")
@click.option("--props", multiple=True, help="Properties to extract from result.")
@click.pass_context
def api_call(ctx: click.Context, api_path: str, args_json: Optional[str],
             store_as: Optional[str], props: tuple[str, ...]) -> None:
    """Call any Fusion API method or property via dotted path."""
    args = json.loads(args_json) if args_json else None
    prop_list = list(props) if props else None
    result = bridge.api_call(
        api_path=api_path,
        args=args,
        store_as=store_as,
        return_properties=prop_list,
    )
    _output(ctx, result)


@api.command("docs")
@click.option("--search", "search_term", required=True, help="Term to search for.")
@click.option("--category", default="class_name",
              type=click.Choice(["class_name", "member_name", "description", "all"]),
              help="Where to search.")
@click.option("--max", "max_results", default=5, type=int, help="Max results.")
@click.pass_context
def api_docs(ctx: click.Context, search_term: str, category: str, max_results: int) -> None:
    """Search Fusion API docs via runtime introspection."""
    result = bridge.api_docs(search_term=search_term, category=category, max_results=max_results)
    _output(ctx, result)


@api.command("online")
@click.option("--class", "class_name", required=True, help="API class name.")
@click.option("--member", "member_name", default=None, help="Method or property name.")
@click.pass_context
def api_online(ctx: click.Context, class_name: str, member_name: Optional[str]) -> None:
    """Fetch Autodesk online API documentation."""
    result = bridge.online_docs(class_name=class_name, member_name=member_name)
    _output(ctx, result)


@api.command("clear")
@click.pass_context
def api_clear(ctx: click.Context) -> None:
    """Clear stored API object context."""
    result = bridge.clear_context()
    _output(ctx, result)


# ── exec ─────────────────────────────────────────────────────────────────────


@cli.command("exec")
@click.argument("code", default=None, required=False)
@click.option("--session-id", default=None, help="Session ID for persistent execution.")
@click.option("--persistent", is_flag=True, default=False,
              help="Persist variables for future calls with the same session-id.")
@click.pass_context
def exec_cmd(ctx: click.Context, code: Optional[str], session_id: Optional[str],
             persistent: bool) -> None:
    """Execute Python code in Fusion 360's runtime.

    Pass code as an argument, or use '-' to read from stdin:

        echo "print('hi')" | fzd-fusion exec -
    """
    if code == "-" or code is None:
        # Read from stdin
        if not sys.stdin.isatty():
            code = sys.stdin.read().strip()
        elif code is None:
            click.secho("  Error: Provide code as argument or pipe via stdin with '-'", fg="red", err=True)
            ctx.exit(1)
            return

    if not code:
        click.secho("  Error: No code provided.", fg="red", err=True)
        ctx.exit(1)
        return

    result = bridge.exec_python(code=code, session_id=session_id, persistent=persistent)
    _output(ctx, result)


# ── REPL ─────────────────────────────────────────────────────────────────────

# Command help table for REPL
_REPL_COMMANDS = {
    "help":                "Show this help message",
    "ping":                "Check bridge connectivity",
    "launch":              "Start Fusion and wait until the bridge is ready",
    "project list":        "List all projects",
    "project open":        "Open a file (--project NAME --file NAME [--folder ...])",
    "project search":      "Search files in cloud (--term TERM)",
    "project cache":       "Build local file index",
    "project find":        "Search cached index (--term TERM)",
    "design info":         "Active document info",
    "design bodies":       "List bodies",
    "design components":   "List component occurrences",
    "design bbox":         "Bounding box (min/max XYZ)",
    "design timeline":     "Design timeline (feature history)",
    "export step":         "Export as STEP [--path PATH] [--document-id ID] [--overwrite]",
    "export stl":          "Export as STL [--path PATH] [--document-id ID] [--overwrite]",
    "export f3d":          "Export as F3D [--path PATH] [--document-id ID] [--overwrite]",
    "export urdf":         "Export a URDF package [--path DIR] [--pkg-name N] [--robot-name N] "
                           "[--document-id ID] [--overwrite]",
    "save":                "Save to the Fusion cloud [--document-id ID] [--project P --folder F --name N]",
    "api call":            "Generic API call (--path PATH [--args JSON] [--store-as NAME])",
    "api docs":            "Search API docs (--search TERM [--category CAT])",
    "api online":          "Fetch online docs (--class CLASS [--member MEMBER])",
    "api clear":           "Clear stored API context",
    "exec CODE":           "Execute Python in Fusion runtime",
    "quit / exit":         "Exit the REPL (Fusion keeps running; `fzd-fusion quit` quits it)",
}


@cli.command("repl")
@click.pass_context
def repl(ctx: click.Context) -> None:
    """Start the interactive REPL."""
    from fuzzydroid_fusion.utils.repl_skin import ReplSkin

    skin = ReplSkin("fusion", version=__version__)
    skin.print_banner()

    # Try to create a prompt_toolkit session for history/completion
    pt_session = skin.create_prompt_session()

    json_mode = ctx.obj.get("json_mode", False)

    while True:
        try:
            line = skin.get_input(pt_session, context="")
        except (EOFError, KeyboardInterrupt):
            skin.print_goodbye()
            break

        if not line:
            continue

        # Quit commands
        if line.lower() in ("quit", "exit", "q"):
            skin.print_goodbye()
            break

        # Help
        if line.lower() in ("help", "?"):
            skin.help(_REPL_COMMANDS)
            continue

        # Dispatch to Click commands by parsing the line as CLI args
        try:
            args = shlex.split(line)
        except ValueError as e:
            skin.error(f"Parse error: {e}")
            continue

        if not args:
            continue

        # Special handling for 'exec' — everything after 'exec' is the code
        if args[0] == "exec":
            code_str = line[len("exec"):].strip()
            if not code_str:
                skin.error("Usage: exec <python code>")
                continue
            args = ["exec", code_str]

        # Inject --json flag if in json mode
        if json_mode and "--json" not in args:
            args = ["--json"] + args

        try:
            # Use cli.main() with standalone_mode=False to catch SystemExit
            cli.main(args=args, standalone_mode=False, obj=ctx.obj)
        except click.exceptions.UsageError as e:
            skin.error(str(e))
        except click.exceptions.Abort:
            pass
        except SystemExit:
            pass
        except Exception as e:
            skin.error(f"Unexpected error: {e}")


# ── Entry point ──────────────────────────────────────────────────────────────


def main() -> None:
    """Main entry point for the CLI."""
    cli(auto_envvar_prefix="FZD_FUSION")
