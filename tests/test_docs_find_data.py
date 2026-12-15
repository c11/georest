"""The README's and the docstrings' examples find their data before using it.

A data URL typed into an example teaches the reader to type URLs, and goes
stale when the service moves; a search shows where the data came from and
keeps working. The URLs allowed are the reader's own: their organization's
portal, their own bucket, the local sign-in callback.
"""
import ast
import pathlib
import re
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "georest"
URL = re.compile(r"""["']((?:https?|s3|gs|az)://[^"']*)["']""")
YOURS = ("myorg.", "myagency.", "my-bucket", "gs://bucket/", "127.0.0.1", "nasa.maps.arcgis.com",
         "services.arcgis.com/abc/",
         # 01_discover's own-portal example: a city's portal stands for the reader's, typed as theirs would be
         "austin.maps.arcgis.com")


def _code_blocks(doc):
    """The literal blocks (after a line ending in ``::``) and doctest lines of a docstring."""
    lines = doc.split("\n")
    i = 0
    while i < len(lines):
        if lines[i].rstrip().endswith("::") or lines[i].lstrip().startswith(">>>"):
            start = i + 1 if lines[i].rstrip().endswith("::") else i
            base, j, body = None, start, []
            while j < len(lines):
                line = lines[j]
                if line.strip():
                    indent = len(line) - len(line.lstrip())
                    base = indent if base is None else base
                    if indent < base:
                        break
                body.append(line)
                j += 1
            yield textwrap.dedent("\n".join(body))
            i = j
        else:
            i += 1


def _typed(code):
    """URLs in the code, leaving out comments (they show what a call returns)."""
    code = "\n".join(re.sub(r"(^|\s)#\s.*$", "", line) for line in code.split("\n"))
    return [u for u in URL.findall(code) if not any(y in u for y in YOURS) and "..." not in u]


def test_readme_examples_type_no_data_urls():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    typed = [u for block in re.findall(r"```python\n(.*?)```", readme, re.S) for u in _typed(block)]
    assert not typed, typed


def test_docstring_examples_type_no_data_urls():
    typed = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                doc = ast.get_docstring(node)
                for block in _code_blocks(doc or ""):
                    typed += [f"{path.relative_to(SRC)}: {u}" for u in _typed(block)]
    assert not typed, typed
