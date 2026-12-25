"""Lists every text of the server that a person may read, as the key it has in castwerk/languages/*.json.

    python tools/texts.py            what is missing in the German table
    python tools/texts.py all        everything

A text with values in it has {} in their places: f"takes at most {n} files" is "takes at most {} files".
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).parents[1] / "castwerk"
sys.path.insert(0, str(ROOT.parent))
# What these get is for programs or for the log of the server.
MACHINE = {
    "compile", "search", "match", "fullmatch", "sub", "split", "findall", "finditer", "run", "one", "all", "execute", "executescript", "evaluate", "evaluate_all",
    "warning", "info", "debug", "exception", "critical", "locator", "add_init_script", "strftime", "strptime", "getenv", "get", "add_argument", "set_default_timeout",
    "startswith", "endswith", "partition", "rpartition", "removeprefix", "encode", "header", "goto", "wait_for_function", "wait_for_selector", "shell", "replace",
    "ArgumentParser", "FastAPI", "Field", "StringConstraints", "getLogger", "basicConfig", "_run", "_exec", "Popen", "create_subprocess_exec", "join", "press", "strip",
}
# Neither a sentence nor a label: SQL, addresses, patterns, styles, scripts, headers.
CODE = re.compile(
    r"^\s*(SELECT|INSERT|UPDATE|DELETE|ALTER|CREATE|PRAGMA|BEGIN|COMMIT|WHERE|ORDER|AND|OR|FROM|UNION|--)\b|^\s*(?!\{\})[({\[<#./]|=>|\\[bdsw(]|\(\?|https?://\S+$|;\s*$"
    r"|^[\w-]+/[\w.+-]+|^(xpath|css|text|role)=|\bfunction\b|default-src|^\S+$"
    r"|^(Accept|Authorization|Cache-Control|Content|Cookie|Origin|Set-Cookie|X)[\w-]*: |^[^A-Za-zÄÖÜäöü]*$|%[YmdHMS]|^\w+=|\bpx\b",
)


def _calls_a_machine(node: ast.Call) -> bool:
    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
    return name in MACHINE or isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") in ("LOG", "logging", "re", "os", "shutil")


def _template(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _template(node.left), _template(node.right)
        return None if left is None or right is None else left + right
    return None


def _walk(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Call) and _calls_a_machine(node):
        for part in [*node.args, *(keyword.value for keyword in node.keywords)]:
            if not isinstance(part, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                yield from _walk(part)
        yield from _walk(node.func)
        return
    if (text := _template(node)) is not None:
        yield text
        for part in ast.walk(node):  # what is chosen inside of the braces
            if isinstance(part, ast.FormattedValue):
                yield from _walk(part.value)
        return
    body = getattr(node, "body", None)
    for part in ast.iter_child_nodes(node):
        first = isinstance(body, list) and body and part is body[0]
        if first and isinstance(part, ast.Expr) and isinstance(part.value, ast.Constant):
            continue  # a docstring
        yield from _walk(part)


def in_code() -> set[str]:
    texts = {text for file in ROOT.rglob("*.py") for text in _walk(ast.parse(file.read_text()))}
    return {text for text in texts if " " in text.strip() and not CODE.search(text)}


def in_catalogue() -> set[str]:
    from castwerk.platforms import DRIVERS

    found: set[str] = set()

    def look(part: object, key: str = "") -> None:
        if isinstance(part, dict):
            for name, value in part.items():
                look(value, name)
        elif isinstance(part, list):
            for value in part:
                look(value, key)
        elif isinstance(part, str) and part and key in ("label", "help", "note", "risk_note", "setup_help", "leaves"):
            found.add(part)

    look([driver.platform.public() for driver in DRIVERS.values()])
    return found


def missing(code: str = "de") -> list[str]:
    known = json.loads((ROOT / "languages" / f"{code}.json").read_text())
    private = json.loads((Path(__file__).parent / "not_for_people.json").read_text())
    return sorted((in_code() | in_catalogue()) - known.keys() - set(private))


if __name__ == "__main__":
    for text in sorted(in_code() | in_catalogue()) if "all" in sys.argv else missing():
        print(json.dumps(text, ensure_ascii=False))
