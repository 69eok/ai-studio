import os

from .utils import WORKSPACE

BASH_ALLOWED = {"python", "pip", "git", "find", "more", "mkdir", "where", "sort", "fc", "attrib", "comp"}
DELETE_BLOCKED = {".project_index.json"}

def resolve_path(path):
    full = os.path.abspath(os.path.join(WORKSPACE, path))
    ws = os.path.abspath(WORKSPACE)
    if os.path.relpath(full, ws).startswith(".."):
        raise ValueError(f"Path escapes workspace: {path}")
    return full
