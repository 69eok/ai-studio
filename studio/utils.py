import os, difflib

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
MODEL_PATH = os.path.join(PARENT, "Gemma.gguf")
WORKSPACE = os.path.join(PARENT, "workspace")
HISTORY_DIR = os.path.join(PARENT, "history")
PRESETS_DIR = os.path.join(PARENT, "presets")
INDEX_PATH = os.path.join(PARENT, ".project_index.json")
os.makedirs(WORKSPACE, exist_ok=True)
os.makedirs(HISTORY_DIR, exist_ok=True)
os.makedirs(PRESETS_DIR, exist_ok=True)

MAX_TOOL_RESULT = 4000
MAX_TOOL_STEPS = 8

def truncate_smart(text, max_length=MAX_TOOL_RESULT):
    if len(text) <= max_length:
        return text
    half = (max_length // 2) - 30
    truncated = len(text) - max_length
    return text[:half] + f"\n... [{truncated} more bytes] ...\n" + text[-half:] + f"\n[truncated: {truncated} bytes saved]"

_undo_stack = []
_last_diff = ""

def _push_undo(path):
    from .security import resolve_path
    full = resolve_path(path)
    if os.path.exists(full):
        with open(full, "r", encoding="utf-8", errors="ignore") as f:
            _undo_stack.append((path, f.read()))

def _set_diff(old, new, path):
    global _last_diff
    _last_diff = difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=f"old/{path}", tofile=f"new/{path}", lineterm="")
    _last_diff = "\n".join(_last_diff)
