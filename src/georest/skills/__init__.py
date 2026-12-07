"""Skills: short, tested workflows an agent loads only when it needs one.

An agent's instructions are read on every model call; a skill is read only
when a request needs it. The always-loaded part is one line per skill (its
name and when to use it, :func:`index_markdown`); the body is the workflow,
the one or two georest calls that do it with their signatures, and that
subject's pitfalls.

Each skill is a folder here holding ``SKILL.md`` with a short front matter::

    ---
    name: weather
    description: Weather for an area or points ... Load for ...
    ---
    # body: markdown

This is the open Agent Skills layout, so the same folders work in Claude
Code and other clients that read it, in geeViz (which gathers georest's
skills after its own), and from georest's MCP server (the ``load_skill``
tool, and ``skill://<name>/SKILL.md`` resources).

Example::

    from georest import skills
    print(skills.index_markdown())
    print(skills.load_skill("weather"))

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.S)
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _parse(text: str) -> tuple[dict, str]:
    """Front matter (simple ``key: value`` lines) and body."""
    m = _FRONT.match(text.replace("\r\n", "\n"))
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t", "#")):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("'\"")
    return meta, m.group(2).lstrip("\n")


def list_skills() -> dict[str, dict]:
    """Every skill, by name: ``{"name", "description", "path"}``, ``path``
    being its ``SKILL.md``. A folder whose front matter lacks a valid
    ``name`` or a ``description`` is skipped rather than guessed at."""
    found = {}
    for md in sorted(HERE.glob("*/SKILL.md")):
        meta, _ = _parse(md.read_text(encoding="utf-8"))
        name, desc = meta.get("name", ""), meta.get("description", "")
        if _NAME.match(name) and desc:
            found[name] = {"name": name, "description": desc, "path": md}
    return found


def index_markdown() -> str:
    """One line per skill: ``- `name`: description``."""
    return "\n".join(f"- `{s['name']}`: {s['description']}" for s in list_skills().values())


def read_skill(name: str) -> str:
    """A skill's whole ``SKILL.md``, front matter included."""
    found = list_skills()
    if name not in found:
        raise LookupError(f"No skill named {name!r}; the skills are: {', '.join(found) or 'none'}")
    return found[name]["path"].read_text(encoding="utf-8")


def load_skill(name: str) -> str:
    """A skill's body (markdown, without its front matter)."""
    return _parse(read_skill(name))[1]
