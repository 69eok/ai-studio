import json, os

from .utils import HISTORY_DIR

def save_history(messages, filepath=None):
    path = filepath
    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(messages, f, ensure_ascii=False, indent=2)
    return path

def load_history(filepath):
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)

def export_markdown(messages, filepath):
    lines = ["# AI Studio Conversation\n"]
    for m in messages:
        role = m["role"].upper()
        content = m["content"]
        if role == "SYSTEM":
            lines.append(f"> **System:** {content}\n")
        elif role in ("USER", "TOOL"):
            lines.append(f"## {role.title()}\n\n{content}\n")
        elif role == "ASSISTANT":
            lines.append(f"## Assistant\n\n{content}\n")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
