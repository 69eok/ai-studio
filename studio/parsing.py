import json
from .tools import TOOL_MAP

def _is_tool_obj(obj):
    return isinstance(obj, dict) and "tool" in obj and obj["tool"] in TOOL_MAP

def extract_tools(text):
    decoder = json.JSONDecoder()
    results = []
    pos = 0
    while pos < len(text):
        brace = text.find("{", pos)
        bracket = text.find("[", pos)
        start = -1
        if brace != -1 and bracket != -1:
            start = min(brace, bracket)
        elif brace != -1:
            start = brace
        elif bracket != -1:
            start = bracket
        else:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
            if _is_tool_obj(obj):
                results.append(obj)
            elif isinstance(obj, list):
                for item in obj:
                    if _is_tool_obj(item):
                        results.append(item)
            pos = end
        except (json.JSONDecodeError, ValueError):
            pos = start + 1
    return results if results else None
