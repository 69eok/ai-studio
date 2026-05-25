import ast, json, os, re, shlex, subprocess, sys, threading

from .security import resolve_path, BASH_ALLOWED, DELETE_BLOCKED
from .utils import truncate_smart, _push_undo, _set_diff, WORKSPACE, MAX_TOOL_STEPS
from .indexing import _app_index

try:
    import requests
except ImportError:
    requests = None

try:
    from bs4 import BeautifulSoup
    _BS4 = True
except ImportError:
    _BS4 = False

try:
    import trafilatura
    _TRAFILATURA = True
except ImportError:
    _TRAFILATURA = False

def tool_write_file(args):
    path = args["path"]; content = args.get("content", "")
    full = resolve_path(path)
    directory = os.path.dirname(full)
    if directory:
        os.makedirs(directory, exist_ok=True)
    if not isinstance(content, str):
        content = str(content)
    old = ""
    if os.path.exists(full):
        with open(full, "r", encoding="utf-8") as f:
            old = f.read()
        _push_undo(path)
        os.remove(full)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    if not os.path.exists(full):
        raise IOError(f"Write failed: {full}")
    if old is not None:
        _set_diff(old, content, path)
    size = os.path.getsize(full)
    return f"Written {size} bytes to {path}" if size else f"Emptied {path}"

def tool_read_file(args):
    path = args["path"]
    with open(resolve_path(path), "r", encoding="utf-8") as f:
        content = f.read()
    return content if content else "(empty file)"

def tool_list_files(args):
    files = []
    for root, _, names in os.walk(WORKSPACE):
        for n in names:
            files.append(os.path.relpath(os.path.join(root, n), WORKSPACE))
    return "\n".join(files) if files else "(empty)"

def tool_edit_file(args):
    path = args["path"]; find = args["find"]; replace = args["replace"]
    full = resolve_path(path)
    if not os.path.exists(full):
        raise FileNotFoundError(f"File not found: {path}")
    with open(full, "r", encoding="utf-8") as f:
        content = f.read()
    if find not in content:
        raise ValueError(f"String to replace not found in {path}")
    new_content = content.replace(find, replace, 1)
    _push_undo(path)
    with open(full, "w", encoding="utf-8") as f:
        f.write(new_content)
        f.flush()
        os.fsync(f.fileno())
    _set_diff(content, new_content, path)
    return f"Replaced in {path}: {len(find)} bytes -> {len(replace)} bytes"

def tool_delete_file(args):
    path = args["path"]
    full = resolve_path(path)
    if not os.path.exists(full):
        raise FileNotFoundError(f"File not found: {path}")
    base = os.path.basename(full)
    if base in DELETE_BLOCKED:
        raise ValueError(f"Cannot delete protected file: {base}")
    with open(full, "r", encoding="utf-8") as f:
        old = f.read()
    _push_undo(path)
    os.remove(full)
    _set_diff(old, "", path)
    return f"Deleted {path}"

def tool_run_python(args):
    path = args["path"]
    r = subprocess.run([sys.executable, resolve_path(path)], capture_output=True, text=True, timeout=60, shell=False,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP') else 0)
    parts = []
    if r.stdout: parts.append(truncate_smart(r.stdout))
    if r.stderr: parts.append(f"[stderr]\n{truncate_smart(r.stderr)}")
    if not parts: parts.append(f"[exit code {r.returncode}]")
    return truncate_smart("\n".join(parts))

def tool_bash(args):
    command = args.get("command", "")
    try:
        parts = shlex.split(command, posix=False)
        parts = [p.strip("\u0022").strip("\u0027") for p in parts]
    except Exception as e:
        return f"[ERROR] Could not parse command: {e}"
    if not parts:
        return "[ERROR] Empty command"
    cmd = parts[0].lower()
    if cmd not in BASH_ALLOWED:
        return f"[BLOCKED] '{cmd}' is not in the allowed commands list"
    r = subprocess.run(parts, capture_output=True, text=True, cwd=WORKSPACE, timeout=60, shell=False,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP') else 0)
    out = []
    if r.stdout: out.append(truncate_smart(r.stdout))
    if r.stderr: out.append(f"[stderr]\n{truncate_smart(r.stderr)}")
    if not out: out.append(f"[exit code {r.returncode}]")
    return truncate_smart("\n".join(out))

def tool_web_search(args):
    if requests is None:
        return "[ERROR: requests library not installed]"
    query = args["query"]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}
    try:
        r = requests.post("https://html.duckduckgo.com/html/", data={"q": query}, headers=headers, timeout=15)
        r.raise_for_status()
        results = []
        for m in re.finditer(r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>', r.text, re.DOTALL):
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if title:
                results.append(f"{title}\n{m.group(1)}")
        if not results:
            for m in re.finditer(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', r.text, re.DOTALL):
                title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
                if title and "duckduckgo" not in title.lower():
                    results.append(f"{title}\n{m.group(1)}")
                    if len(results) >= 5: break
        return "\n\n".join(results[:5]) if results else "(no results)"
    except requests.exceptions.Timeout:
        return "[ERROR: search timed out]"
    except Exception as e:
        return f"[ERROR: {e}]"

def tool_web_fetch(args):
    if requests is None:
        return "[ERROR: requests library not installed]"
    url = args["url"]
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        if _TRAFILATURA:
            text = trafilatura.extract(r.text)
            if text:
                return truncate_smart(text)
        if _BS4:
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup(["script", "style", "nav", "footer", "header"]):
                tag.decompose()
            text = soup.get_text(separator=" ", strip=True)
        else:
            text = re.sub(r"<style[^>]*>.*?</style>|<script[^>]*>.*?</script>", "", r.text, flags=re.DOTALL)
            text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return truncate_smart(text)
    except Exception as e:
        return f"[ERROR: {e}]"

def tool_run_code(args):
    code = args["code"]
    try:
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=30, cwd=WORKSPACE, shell=False,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP') else 0)
        parts = []
        if r.stdout: parts.append(truncate_smart(r.stdout))
        if r.stderr: parts.append(f"[stderr]\n{truncate_smart(r.stderr)}")
        if not parts: parts.append(f"[exit code {r.returncode}]")
        return truncate_smart("\n".join(parts))
    except subprocess.TimeoutExpired:
        return "[ERROR: execution timed out after 30s]"
    except Exception as e:
        return f"[ERROR: {e}]"

def tool_ast_edit_python(args):
    path = args["path"]; symbol = args["symbol"]; new_code = args["new_code"]
    full = resolve_path(path)
    with open(full, "r", encoding="utf-8") as f:
        content = f.read()
    tree = ast.parse(content)
    lines = content.splitlines()
    target = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            target = node; break
    if not target:
        raise ValueError(f"Symbol '{symbol}' not found in {path}")
    start, end = target.lineno - 1, target.end_lineno
    new_content = "\n".join(lines[:start] + new_code.splitlines() + lines[end:])
    try:
        ast.parse(new_content)
    except SyntaxError as e:
        raise ValueError(f"Syntax error after edit: {e}")
    _push_undo(path)
    _set_diff(content, new_content, path)
    with open(full, "w", encoding="utf-8") as f:
        f.write(new_content)
        f.flush()
        os.fsync(f.fileno())
    return f"AST-edited {symbol} in {path}"

def tool_semantic_search(args):
    query = args["query"]
    idx = _app_index
    results = idx.semantic_search(query) if idx else []
    return "\n".join(results) if results else "(no results)"

def tool_undo_last(args):
    from .utils import _undo_stack
    if not _undo_stack:
        return "Nothing to undo"
    path, content = _undo_stack.pop()
    full = resolve_path(path)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    return f"Undid {path}"

def tool_show_diff(args):
    from .utils import _last_diff
    return _last_diff or "No diff"

TOOL_MAP = {
    "write_file": tool_write_file,
    "read_file": tool_read_file,
    "list_files": tool_list_files,
    "edit_file": tool_edit_file,
    "delete_file": tool_delete_file,
    "ast_edit_python": tool_ast_edit_python,
    "run_python": tool_run_python,
    "run_code": tool_run_code,
    "bash": tool_bash,
    "web_search": tool_web_search,
    "web_fetch": tool_web_fetch,
    "semantic_search": tool_semantic_search,
    "undo_last": tool_undo_last,
    "show_diff": tool_show_diff,
}

TOOL_REQUIRED_ARGS = {
    "write_file": ["path", "content"],
    "read_file": ["path"],
    "list_files": [],
    "edit_file": ["path", "find", "replace"],
    "delete_file": ["path"],
    "ast_edit_python": ["path", "symbol", "new_code"],
    "run_python": ["path"],
    "run_code": ["code"],
    "bash": ["command"],
    "web_search": ["query"],
    "web_fetch": ["url"],
    "semantic_search": ["query"],
    "undo_last": [],
    "show_diff": [],
}
