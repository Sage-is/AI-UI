"""Folders on the Agents page are the tags the agents already carry.

Nothing is stored but the tags (`meta.tags`), so there is no second list to drift
from them: a folder exists while an agent carries it, or one below it. A `/` in a
tag nests it, so `Sales/Leads` sits inside `Sales`.

These are the rules on their own, with no saving and no page. The permissions
and the saving are the API's (`routers/models.py`, `update_tags`); what a reader is
shown and asked is `agents_panel.py`'s.
"""

from __future__ import annotations

from typing import Iterable

from sage_is_ai.models.models import tag_names


def clean(path) -> str:
    """The one spelling of a folder: `/Sales // Leads ` is `Sales/Leads`.

    Every path passes here, typed or stored, before it is compared or saved."""
    parts = (" ".join(part.split()) for part in str(path or "").split("/"))
    return "/".join(part for part in parts if part)


def inside(path: str, folder: str) -> bool:
    """Whether a path is this folder or below it. Whole parts only: `Sales` does
    not hold `Salesforce`."""
    return path == folder or path.startswith(f"{folder}/")


def parent(path: str) -> str:
    return path.rpartition("/")[0]


def shown(path: str) -> str:
    return path.replace("/", " / ")


def folders_of(model) -> list[str]:
    """The folders an agent is in, each once, however its tags are spelled."""
    return [path for path in dict.fromkeys(map(clean, tag_names(model))) if path]


def tree(models: Iterable) -> list[str]:
    """Every folder these agents make, parents included, each before its children."""
    paths = set()
    for path in {path for model in models for path in folders_of(model)}:
        while path:
            paths.add(path)
            path = parent(path)
    return sorted(paths, key=lambda p: [(part.casefold(), part) for part in p.split("/")])


def rewrite(names: list[str], old: str, new: str, below: bool = True) -> list[str]:
    """These tags with folder `old` now `new`, or gone when `new` is empty. What is
    below it follows, unless `below` is off. Every other tag stays as it is."""
    out: list[str] = []
    for name in names:
        path = clean(name)
        if path == old or (below and inside(path, old)):
            name = new and new + path[len(old) :]
        if name and name not in out:
            out.append(name)
    return out
