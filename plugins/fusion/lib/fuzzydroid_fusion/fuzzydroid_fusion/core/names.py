"""Names derived from a Fusion document's name: for files, and for ROS."""
from __future__ import annotations

import re


def document_stem(name: str) -> str:
    """A document's name without Fusion's version suffix (" v3")."""
    return re.sub(r"\s+v\d+$", "", name or "").strip() or "design"


def file_name(stem: str) -> str:
    """`stem` as a file name: spaces, and characters a file name cannot hold, become underscores."""
    return re.sub(r'[\s/\\:*?"<>|]+', "_", stem).strip("_") or "design"


def ros_name(stem: str) -> str:
    """`stem` as a ROS name: lowercase letters, digits and underscores, starting with a letter."""
    name = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_") or "robot"
    return name if name[0].isalpha() else f"robot_{name}"


def distinct_file_names(docs: list[dict]) -> list[str]:
    """A file name for each document ({"name", "id"}), none shared: a name
    several documents would share gets the shortest start (8 characters or
    more) of each one's id that tells them apart, or its place in `docs` when
    ids cannot."""
    names = [file_name(document_stem(d.get("name") or "")) for d in docs]
    ids = [re.sub(r"[^A-Za-z0-9]", "", d.get("id") or "") for d in docs]
    out = list(names)
    for n in set(names):
        same = [i for i, m in enumerate(names) if m == n]
        if len(same) < 2:
            continue
        group = [ids[i] for i in same]
        width = next((k for k in range(8, max(map(len, group)) + 1)
                      if all(group) and len({g[:k] for g in group}) == len(group)), None)
        for i in same:
            out[i] = f"{n}_{ids[i][:width] if width else i + 1}"
    return out
