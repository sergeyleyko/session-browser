"""Test helper: take named functions and statements out of page.html and run them under node, so a test drives the
page's own code with a stand-in for the DOM instead of a copy of it.
"""
import os
import re
import shutil
import subprocess
import tempfile

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessionbrowser", "page.html")
NODE = shutil.which("node")


def _lines():
    with open(PAGE, encoding="utf-8") as f:
        return f.read().split("\n")


def _block(lines, start, closing):
    """One line if it closes itself, else up to the first line `closing`."""
    if lines[start].split("  //")[0].rstrip().endswith((";", "}")):
        return lines[start]
    end = next(i for i in range(start + 1, len(lines)) if lines[i].rstrip() == closing)
    return "\n".join(lines[start:end + 1])


def block_source(name):
    """The lines between `// <name>` and `// </name>`: a part of the page that uses no DOM."""
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    return text[text.index(f"// <{name}>"):text.index(f"// </{name}>")]


def function_source(name):
    """The source of the top-level `function name(` or `async function name(`."""
    lines = _lines()
    head = re.compile(rf"(async )?function {re.escape(name)}\(")
    start = next((i for i, line in enumerate(lines) if head.match(line)), None)
    if start is None:
        raise ValueError(f"page.html has no function {name}")
    if lines[start].rstrip().endswith("}"):
        return lines[start]
    end = next(i for i in range(start + 1, len(lines)) if lines[i].rstrip() == "}")
    return "\n".join(lines[start:end + 1])


def statement_source(prefix, closing="};"):
    """The top-level statement that starts with `prefix` (a declaration, a handler assignment)."""
    lines = _lines()
    start = next((i for i, line in enumerate(lines) if line.startswith(prefix)), None)
    if start is None:
        raise ValueError(f"page.html has no statement {prefix!r}")
    return _block(lines, start, closing)


def run_node(script):
    """Run a script and return its stdout; a failing script raises with node's message."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "t.js")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(script)
        out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    if out.returncode:
        raise AssertionError("node failed:\n" + out.stderr.decode("utf-8", "replace"))
    return out.stdout.decode("utf-8")
