"""Every `error` code the CLI or the add-in can return has exactly one row in
the Errors table of `skills/fusion/references/lifecycle.md`, and every row
names a code the code can return.

Codes are read from the source where they are set: the first argument of
LifecycleError and PlatformError, the value of an "error" key in a dict, the
default of `.get("error", ...)`, a string assigned to a name `code`, and the
first item of the tuple `ui_access_error` returns.
"""
import ast
import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
SOURCES = [*sorted((PLUGIN / "lib/fuzzydroid_fusion/fuzzydroid_fusion").rglob("*.py")),
           PLUGIN / "addin/fusion_bridge/commands/bridgeServer/entry.py"]
LIFECYCLE = PLUGIN / "skills/fusion/references/lifecycle.md"
CODE = re.compile(r"[a-z][a-z0-9_]*")


def _str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and CODE.fullmatch(node.value):
        return node.value
    return None


def _targets(node):
    for t in node.targets if isinstance(node, ast.Assign) else []:
        yield from (t.elts if isinstance(t, ast.Tuple) else [t])


def codes_in(tree) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("LifecycleError", "PlatformError") and node.args:
                found.add(_str(node.args[0]))
            if name == "get" and len(node.args) == 2 and _str(node.args[0]) == "error":
                found.add(_str(node.args[1]))
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if k is not None and _str(k) == "error":
                    found.add(_str(v))
        elif isinstance(node, ast.Assign):
            names = [getattr(t, "id", None) for t in _targets(node)]
            values = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
            if "code" in names and len(values) == len(names):
                found.add(_str(values[names.index("code")]))
        elif isinstance(node, ast.FunctionDef) and node.name == "ui_access_error":
            for ret in ast.walk(node):
                if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple):
                    found.add(_str(ret.value.elts[0]))
    return found - {None}


def raised_codes() -> set:
    codes = set()
    for path in SOURCES:
        codes |= codes_in(ast.parse(path.read_text(encoding="utf-8")))
    return codes


def documented_rows() -> list:
    """The codes of each row of the Errors table, in order."""
    text = LIFECYCLE.read_text(encoding="utf-8")
    table = text[text.index("\n## Errors\n"):]
    body = table[table.index("\n|---"):].split("\n", 2)[2]  # after the header and its rule
    rows = []
    for line in body.splitlines():
        if line.startswith("| `"):
            first = line.split("|")[1]
            rows.append(re.findall(r"`([a-z0-9_]+)`", first))
    return rows


def test_every_code_has_exactly_one_row():
    rows = documented_rows()
    documented = [c for row in rows for c in row]
    raised = raised_codes()
    assert len(raised) > 40  # the extraction still finds the codes
    assert sorted(c for c in set(documented) if documented.count(c) > 1) == []
    assert sorted(raised - set(documented)) == [], "codes without a row"
    assert sorted(set(documented) - raised) == [], "rows for codes nothing returns"


def test_the_extraction_reads_each_form():
    tree = ast.parse('''
LifecycleError("a_code", "m")
PlatformError("b_code", "m")
x = {"error": "c_code", "message": "m"}
r.get("error", "d_code")
phase, code = "why", "e_code"
def ui_access_error(pid=None):
    return ("f_code", "reason", "remedy")
''')
    assert codes_in(tree) == {"a_code", "b_code", "c_code", "d_code", "e_code", "f_code"}
