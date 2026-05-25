import os, json, re, queue, threading, tkinter as tk
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import ttk, scrolledtext, filedialog

from .backend import ModelBackend
from .tools import TOOL_MAP, TOOL_REQUIRED_ARGS, tool_undo_last
from .indexing import ProjectIndex, _app_index
from .parsing import extract_tools
from .utils import truncate_smart, _undo_stack, _last_diff, MAX_TOOL_RESULT, MAX_TOOL_STEPS, WORKSPACE, MODEL_PATH, HISTORY_DIR, PRESETS_DIR
from .prompts import DEFAULT_SYSTEM, TOOL_GRAMMAR
from .history import save_history, load_history, export_markdown

class StudioGUI:
    def __init__(self):
        global _app_index
        _app_index = ProjectIndex(WORKSPACE)
        _app_index.build()

        self.root = tk.Tk()
        self.root.title("AI Studio")
        self.root.geometry("1200x800")
        self.root.minsize(800, 500)

        self.model = ModelBackend()
        self.messages = [{"role": "system", "content": DEFAULT_SYSTEM}]
        self.running = False
        self._cancel = False
        self.history_name = None
        self._last_user_message = ""
        self._grammar_retry = False
        self._tool_steps = 0
        self._last_tool_call = None
        self._same_tool_count = 0
        self.token_queue = queue.Queue()
        self._flush_scheduled = False
        self._temperature = tk.DoubleVar(value=0.1)
        self._max_tokens = tk.IntVar(value=4096)
        self._search_term = ""
        self._cached_msg_len = -1
        self._msg_tokens = {}
        self._model_path = MODEL_PATH
        self._gpu_layers = tk.IntVar(value=0)
        self._plan_mode = tk.BooleanVar(value=False)
        self._plan_active = False
        self._plan_step = 0

        self._build_ui()
        self._bind_shortcuts()

        self._gui_append("System", "Loading model... (this may take a moment)", "system")
        self.model.load(callback=lambda err: self.root.after(0, self._on_model_loaded, err))

    def _invalidate_cache(self):
        self._cached_msg_len = -1
        self._msg_tokens.clear()

    def _build_ui(self):
        menubar = tk.Menu(self.root)

        sess = tk.Menu(menubar, tearoff=0)
        sess.add_command(label="New Session", command=self.cmd_new)
        sess.add_command(label="Open Model...", command=self.cmd_open_model)
        sess.add_separator()
        sess.add_command(label="Save History", command=self.cmd_save)
        sess.add_command(label="Load History", command=self.cmd_load)
        sess.add_separator()
        sess.add_command(label="Export as Markdown", command=self.cmd_export)
        sess.add_separator()
        sess.add_command(label="Exit", command=self.root.quit)
        menubar.add_cascade(label="Session", menu=sess)

        editmenu = tk.Menu(menubar, tearoff=0)
        editmenu.add_command(label="Edit System Prompt", command=self.cmd_edit_system)
        preset_menu = tk.Menu(editmenu, tearoff=0)
        editmenu.add_cascade(label="Load Preset", menu=preset_menu)
        editmenu.add_command(label="Save as Preset", command=self.cmd_save_preset)
        self._preset_menu = preset_menu
        menubar.add_cascade(label="Settings", menu=editmenu)

        self.root.config(menu=menubar)

        pw = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        side = ttk.Frame(pw, width=220)
        pw.add(side, weight=0)
        ttk.Label(side, text="Workspace", font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, padx=4, pady=2)
        ref_btn = ttk.Button(side, text="Refresh", command=self._refresh_sidebar)
        ref_btn.pack(anchor=tk.W, padx=4, pady=2)
        self.side_tree = ttk.Treeview(side, columns=("size",), displaycolumns="size", height=20)
        self.side_tree.heading("#0", text="Name")
        self.side_tree.heading("size", text="Size")
        self.side_tree.column("size", width=60)
        self.side_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=2)
        self.side_tree.bind("<Double-1>", self._on_sidebar_dclick)
        self._refresh_sidebar()

        right = ttk.Frame(pw)
        pw.add(right, weight=1)

        self.search_frame = ttk.Frame(right)
        ttk.Label(self.search_frame, text="Find:").pack(side=tk.LEFT, padx=2)
        self.search_entry = ttk.Entry(self.search_frame, width=25)
        self.search_entry.pack(side=tk.LEFT, padx=2)
        self.search_entry.bind("<Return>", lambda e: self._search_find())
        self.search_entry.bind("<Shift-Return>", lambda e: self._search_prev())
        nav_btn = ttk.Button(self.search_frame, text="▼", width=3, command=self._search_find)
        nav_btn.pack(side=tk.LEFT, padx=1)
        up_btn = ttk.Button(self.search_frame, text="▲", width=3, command=self._search_prev)
        up_btn.pack(side=tk.LEFT, padx=1)
        close_btn = ttk.Button(self.search_frame, text="✕", width=3, command=self._search_hide)
        close_btn.pack(side=tk.LEFT, padx=1)

        self.chat_text = scrolledtext.ScrolledText(right, wrap=tk.WORD, state=tk.DISABLED,
            font=("Consolas", 11), bg="#1e1e1e", fg="#d4d4d4", insertbackground="white")
        self.chat_text.pack(fill=tk.BOTH, expand=True)

        self.chat_text.tag_config("system", foreground="#888")
        self.chat_text.tag_config("user", foreground="#4fc3f7")
        self.chat_text.tag_config("assistant", foreground="#81c784")
        self.chat_text.tag_config("tool", foreground="#ffb74d")
        self.chat_text.tag_config("error", foreground="#e57373")
        self.chat_text.tag_config("bold", font=("Consolas", 11, "bold"))
        self.chat_text.tag_config("code", font=("Consolas", 10), foreground="#e6db74", background="#2d2d2d", spacing1=2, spacing2=2)
        self.chat_text.tag_config("kw", foreground="#569cd6")
        self.chat_text.tag_config("builtin", foreground="#4ec9b0")
        self.chat_text.tag_config("str", foreground="#ce9178")
        self.chat_text.tag_config("num", foreground="#b5cea8")
        self.chat_text.tag_config("comment", foreground="#6a9955")
        self.chat_text.tag_config("search_hl", background="#264f78")

        inp_frame = ttk.Frame(right)
        inp_frame.pack(fill=tk.X, pady=(6, 0))

        self.input_text = tk.Text(inp_frame, height=3, font=("Consolas", 11),
            bg="#252526", fg="#d4d4d4", insertbackground="white", relief=tk.FLAT, borderwidth=4)
        self.input_text.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.input_text.bind("<Return>", self._on_input_return)
        self.input_text.bind("<Shift-Return>", lambda e: self.input_text.insert(tk.INSERT, "\n"))
        self.input_text.focus()

        btn_col = ttk.Frame(inp_frame)
        btn_col.pack(side=tk.RIGHT)
        self.send_btn = ttk.Button(btn_col, text="Send", command=self.cmd_send)
        self.send_btn.pack(fill=tk.X)
        self.stop_btn = ttk.Button(btn_col, text="Stop", command=self.cmd_stop)
        self.stop_btn.pack(fill=tk.X, pady=(2, 0))

        param_frame = ttk.Frame(right)
        param_frame.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(param_frame, text="Temp:").pack(side=tk.LEFT)
        temp_s = ttk.Scale(param_frame, from_=0.0, to=2.0, variable=self._temperature,
            orient=tk.HORIZONTAL, length=100)
        temp_s.pack(side=tk.LEFT, padx=(2, 12))
        self.temp_lbl = ttk.Label(param_frame, text="0.1", width=4)
        self.temp_lbl.pack(side=tk.LEFT)
        self._temperature.trace_add("write", lambda *a: self.temp_lbl.config(text=f"{self._temperature.get():.1f}"))

        ttk.Label(param_frame, text="Max tokens:").pack(side=tk.LEFT, padx=(12, 2))
        tok_s = ttk.Scale(param_frame, from_=64, to=8192, variable=self._max_tokens,
            orient=tk.HORIZONTAL, length=120)
        tok_s.pack(side=tk.LEFT, padx=(2, 12))
        self.tok_lbl = ttk.Label(param_frame, text="4096", width=5)
        self.tok_lbl.pack(side=tk.LEFT)
        self._max_tokens.trace_add("write", lambda *a: self.tok_lbl.config(text=str(self._max_tokens.get())))

        ttk.Label(param_frame, text="GPU:").pack(side=tk.LEFT, padx=(12, 2))
        gpu_s = ttk.Scale(param_frame, from_=0, to=100, variable=self._gpu_layers,
            orient=tk.HORIZONTAL, length=80)
        gpu_s.pack(side=tk.LEFT, padx=(2, 4))
        self.gpu_lbl = ttk.Label(param_frame, text="0", width=3)
        self.gpu_lbl.pack(side=tk.LEFT)
        self._gpu_layers.trace_add("write", lambda *a: self.gpu_lbl.config(text=str(self._gpu_layers.get())))

        plan_cb = ttk.Checkbutton(param_frame, text="Plan", variable=self._plan_mode)
        plan_cb.pack(side=tk.LEFT, padx=(12, 2))

        ttk.Button(param_frame, text="↺ Undo", command=self.cmd_undo).pack(side=tk.RIGHT, padx=2)
        ttk.Button(param_frame, text="▬ Diff", command=self.cmd_show_diff).pack(side=tk.RIGHT, padx=2)
        retry_btn = ttk.Button(param_frame, text="↻ Retry", command=self.cmd_retry)
        retry_btn.pack(side=tk.RIGHT)

        status_frame = ttk.Frame(self.root)
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)

        self.model_lbl = ttk.Label(status_frame, text="model.gguf", font=("Segoe UI", 8), foreground="#888")
        self.model_lbl.pack(side=tk.LEFT, padx=4, pady=2)
        self.ctx_progress = ttk.Progressbar(status_frame, mode="determinate", length=200)
        self.ctx_progress.pack(side=tk.LEFT, padx=4, pady=2)
        self.ctx_label = ttk.Label(status_frame, text="0 / 8192")
        self.ctx_label.pack(side=tk.LEFT, padx=4)
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(status_frame, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        self._refresh_presets()

    def _bind_shortcuts(self):
        self.root.bind("<Control-Return>", lambda e: self.cmd_send())
        self.root.bind("<Control-f>", lambda e: self._search_show())
        self.root.bind("<Control-r>", lambda e: self.cmd_retry())

    def _refresh_presets(self):
        self._preset_menu.delete(0, "end")
        if os.path.isdir(PRESETS_DIR):
            for f in sorted(os.listdir(PRESETS_DIR)):
                if f.endswith(".txt"):
                    name = f[:-4]
                    self._preset_menu.add_command(label=name, command=lambda n=name: self._load_preset(n))

    def _search_show(self):
        self.search_frame.pack(fill=tk.X, before=self.chat_text)
        self.search_entry.delete(0, tk.END)
        self.search_entry.focus()

    def _search_hide(self):
        self.search_frame.pack_forget()
        self.chat_text.tag_remove("search_hl", "1.0", tk.END)
        self._search_term = ""

    def _search_find(self):
        term = self.search_entry.get()
        if not term:
            return
        self.chat_text.tag_remove("search_hl", "1.0", tk.END)
        self._search_term = term
        start = "1.0"
        while True:
            pos = self.chat_text.search(term, start, tk.END, nocase=True)
            if not pos:
                break
            end = f"{pos}+{len(term)}c"
            self.chat_text.tag_add("search_hl", pos, end)
            start = end
        self.chat_text.see(start)

    def _search_prev(self):
        term = self.search_entry.get()
        if not term:
            return
        pos = self.chat_text.search(term, tk.INSERT + "-1c", backwards=True, nocase=True)
        if pos:
            self.chat_text.see(pos)

    def _refresh_sidebar(self):
        for i in self.side_tree.get_children():
            self.side_tree.delete(i)
        for root, _, files in os.walk(WORKSPACE):
            for f in files:
                full = os.path.join(root, f)
                rel = os.path.relpath(full, WORKSPACE)
                size = os.path.getsize(full)
                size_str = f"{size}B" if size < 1024 else f"{size//1024}KB"
                self.side_tree.insert("", tk.END, text=rel, values=(size_str,))

    def _on_sidebar_dclick(self, event):
        sel = self.side_tree.selection()
        if sel:
            name = self.side_tree.item(sel[0], "text")
            self.input_text.delete(1.0, tk.END)
            self.input_text.insert(1.0, f"read the file {name}")

    def _on_model_loaded(self, error):
        if error:
            self._gui_append("System", f"Model load failed: {error}", "error")
            self.status_var.set("Model failed to load")
        else:
            name = os.path.basename(self._model_path)
            self._gui_append("System", f"Model ready: {name}", "system")
            self.status_var.set(f"Loaded: {name}")
            global _app_index
            if _app_index:
                _app_index.llm = self.model.llm
            self._update_context_meter()

    def _gui_append(self, role, text, tag=None):
        self.chat_text.config(state=tk.NORMAL)
        if tag:
            self.chat_text.insert(tk.END, f"{role}: ", ("bold", tag))
            self.chat_text.insert(tk.END, f"{text}\n\n", tag)
        else:
            self.chat_text.insert(tk.END, f"{role}: ", "bold")
            self.chat_text.insert(tk.END, f"{text}\n\n")
        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)

    def _flush_tokens(self):
        self._flush_scheduled = False
        tokens = []
        while True:
            try:
                tokens.append(self.token_queue.get_nowait())
            except queue.Empty:
                break
        if not tokens:
            return
        text = "".join(tokens)
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.insert(tk.END, text)
        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)

    def _queue_token(self, token):
        self.token_queue.put(token)
        if not self._flush_scheduled:
            self._flush_scheduled = True
            self.root.after(0, self._flush_tokens)

    def _insert_formatted(self, content, tag="assistant"):
        self.chat_text.config(state=tk.NORMAL)
        pattern = r'(```(\w*)\n?(.*?)```)'
        last_end = 0
        for m in re.finditer(pattern, content, re.DOTALL):
            if m.start() > last_end:
                self.chat_text.insert(tk.END, content[last_end:m.start()], tag)
            lang = m.group(2) if m.group(2) else ""
            code = m.group(3)
            if lang:
                self.chat_text.insert(tk.END, f"[{lang}]\n", tag)
            code_start = self.chat_text.index(tk.END)
            self.chat_text.insert(tk.END, code, "code")
            code_end = self.chat_text.index(tk.END + "-1c")
            if lang == "python":
                self._highlight_syntax(code, code_start, code_end)
            self.chat_text.insert(tk.END, "\n", tag)
            last_end = m.end()
        if last_end < len(content):
            self.chat_text.insert(tk.END, content[last_end:], tag)
        self.chat_text.insert(tk.END, "\n\n")
        self.chat_text.see(tk.END)
        self.chat_text.config(state=tk.DISABLED)

    def _highlight_syntax(self, code, start_idx, end_idx):
        bl, bc = map(int, start_idx.split('.'))
        # Build line boundary lookup for O(log n) line → number conversion
        ends = [-1]
        for i, c in enumerate(code):
            if c == '\n':
                ends.append(i)
        def tk_pos(pos):
            line = bisect_right(ends, pos) - 1
            col = pos - ends[line] - 1
            return f"{bl + line}.{col if line > 0 else bc + col}"
        # Single regex pass — one group per token type
        pat = re.compile(
            r'(#.*$)|'
            r'("[^"]*")|'
            r"('[^']*')|"
            r'\b(def|class|if|elif|else|for|while|return|import|from|as|try|except|finally|with|yield|async|await|pass|break|continue|in|not|and|or|is|lambda|raise|del|global|nonlocal|assert)\b|'
            r'\b(True|False|None)\b|'
            r'\b(\d+\.?\d*)\b',
            re.MULTILINE)
        tag_of = {1: "comment", 2: "str", 3: "str", 4: "kw", 5: "builtin", 6: "num"}
        for m in pat.finditer(code):
            for g, tag in tag_of.items():
                if m.group(g):
                    s = tk_pos(m.start())
                    e = tk_pos(m.end()) if tag != "comment" else f"{s} lineend"
                    self.chat_text.tag_add(tag, s, e)
                    break

    def _stream_done(self, error):
        if self._cancel:
            self._cancel = False
            self._grammar_retry = False
            self._last_raw = ""
            while not self.token_queue.empty():
                try:
                    self.token_queue.get_nowait()
                except queue.Empty:
                    break
            self._flush_scheduled = False
            self.chat_text.config(state=tk.NORMAL)
            if "ss" in self.chat_text.mark_names():
                self.chat_text.delete("ss", "se")
                self.chat_text.mark_unset("se")
            self.chat_text.config(state=tk.DISABLED)
            self._gui_append("System", "(stopped)", "system")
        elif error:
            self._gui_append("System", f"[ERROR] {error}", "error")
        else:
            raw = self._last_raw
            tools = extract_tools(raw)

            if not tools and re.search(r'\"tool\"\s*:', raw) and not self._grammar_retry:
                self._grammar_retry = True
                self.chat_text.config(state=tk.NORMAL)
                if "ss" in self.chat_text.mark_names():
                    self.chat_text.delete("ss", "se")
                    self.chat_text.mark_unset("se")
                self.chat_text.config(state=tk.DISABLED)
                self._do_model_call(grammar=TOOL_GRAMMAR, insert_label=False)
                return

            if tools:
                self.chat_text.config(state=tk.NORMAL)
                if "ss" in self.chat_text.mark_names():
                    self.chat_text.delete("ss", "se")
                    self.chat_text.mark_unset("se")
                self.chat_text.config(state=tk.DISABLED)

                validated = []
                for tool_obj in tools:
                    if self._tool_steps >= MAX_TOOL_STEPS:
                        self._gui_append("Tool", f"[MAX TOOL STEPS ({MAX_TOOL_STEPS}) REACHED]", "error")
                        break
                    if tool_obj == self._last_tool_call:
                        self._same_tool_count += 1
                    else:
                        self._last_tool_call = tool_obj
                        self._same_tool_count = 0
                    if self._same_tool_count >= 3:
                        self._gui_append("Tool", f"[STOPPED] Same call repeated {self._same_tool_count}x", "error")
                        break
                    tname = tool_obj.get("tool", "")
                    if tname not in TOOL_MAP:
                        self._gui_append("Tool", f"[ERROR] Unknown tool: {tname}", "error")
                        continue
                    required = TOOL_REQUIRED_ARGS.get(tname, [])
                    missing = [k for k in required if k not in tool_obj]
                    if missing:
                        self._gui_append("Tool", f"[ERROR] Missing required args for {tname}: {missing}", "error")
                        continue
                    self._tool_steps += 1
                    validated.append(tool_obj)

                results = []
                def run_one(t):
                    try:
                        return (t, TOOL_MAP[t["tool"]](t), None)
                    except Exception as e:
                        return (t, None, str(e))
                self.status_var.set(f"Running {len(validated)} tool(s)...")
                with ThreadPoolExecutor(max_workers=min(len(validated) or 1, 4)) as pool:
                    for tool_obj, result, error in pool.map(run_one, validated):
                        if error:
                            self._gui_append("Tool", f"[ERROR] {error}", "error")
                        else:
                            result_str = truncate_smart(str(result))
                            self._gui_append("Tool", f"[{tool_obj['tool']}] -> {result_str}", "tool")
                            results.append(f"Tool result for {tool_obj['tool']}:\n{result_str}")

                if results:
                    if self._plan_active:
                        self._plan_step += 1
                        results.append(f"[Plan] Step {self._plan_step} done. Continue with the next step.")
                    files = [f for f in os.listdir(WORKSPACE) if os.path.isfile(os.path.join(WORKSPACE, f))]
                    if files:
                        results.append(f"[Workspace files: {', '.join(sorted(files))}]")
                    self.messages.append({"role": "assistant", "content": raw})
                    for r in results:
                        self.messages.append({"role": "tool", "content": r})
                    self._invalidate_cache()
                    self._grammar_retry = False
                    if _app_index:
                        threading.Thread(target=_app_index.build, daemon=True).start()
                    self._do_model_call()
                    return
            else:
                self.messages.append({"role": "assistant", "content": raw})
                self._invalidate_cache()
        self.running = False
        self._plan_active = False
        self._plan_step = 0
        self._grammar_retry = False
        self._tool_steps = 0
        self._last_tool_call = None
        self._same_tool_count = 0
        self._set_input_state(True)
        self._update_context_meter()
        self._refresh_sidebar()
        self.status_var.set("Ready")

    def _do_model_call(self, grammar=None, insert_label=True):
        self._cancel = False
        self._last_raw = ""
        self.chat_text.config(state=tk.NORMAL)
        if insert_label:
            self.chat_text.insert(tk.END, "Assistant: ", ("bold", "assistant"))
        self.chat_text.mark_set("ss", tk.END)
        self.chat_text.mark_gravity("ss", "left")
        self.chat_text.mark_set("se", tk.END)
        self.chat_text.mark_gravity("se", "right")
        self.chat_text.config(state=tk.DISABLED)

        def on_token(t):
            if self._cancel:
                return
            self._last_raw += t
            self._queue_token(t)
        self.model.chat_stream(self.messages, on_token,
            lambda err: self.root.after(0, self._stream_done, err),
            max_tokens=self._max_tokens.get(), temperature=self._temperature.get(),
            cancel_flag=lambda: self._cancel, grammar=grammar)

    def _set_input_state(self, enabled):
        if enabled:
            st = tk.NORMAL
            self.stop_btn.config(state=tk.DISABLED)
            self.send_btn.config(state=tk.NORMAL)
        else:
            st = tk.DISABLED
            self.stop_btn.config(state=tk.NORMAL)
            self.send_btn.config(state=tk.DISABLED)
        self.input_text.config(state=st)
        if enabled:
            self.input_text.focus()

    def _on_input_return(self, event):
        self.cmd_send()
        return "break"

    def _update_context_meter(self):
        if not self.model.is_loaded():
            return
        try:
            if self._cached_msg_len != len(self.messages):
                self._cached_token_count = self._count_tokens()
                self._cached_msg_len = len(self.messages)
            total_tokens = self._cached_token_count
            max_ctx = self.model.llm.n_ctx() if hasattr(self.model.llm, 'n_ctx') else 8192
            self.ctx_label.config(text=f"{total_tokens} / {max_ctx}")
            pct = min(100, int(total_tokens / max_ctx * 100))
            self.ctx_progress["value"] = pct
            if pct > 85:
                self.ctx_label.config(foreground="#e57373")
            else:
                self.ctx_label.config(foreground="#d4d4d4")
        except Exception:
            pass

    def _count_tokens(self):
        if not self.model.is_loaded():
            return 0
        try:
            total = 0
            for m in self.messages:
                mid = id(m)
                if mid not in self._msg_tokens:
                    self._msg_tokens[mid] = len(self.model.llm.tokenize(m["content"].encode("utf-8")))
                total += self._msg_tokens[mid]
            return total
        except Exception:
            return 0

    def _summarize_if_needed(self):
        if not self.model.is_loaded() or len(self.messages) < 6:
            return
        try:
            max_ctx = self.model.llm.n_ctx() if hasattr(self.model.llm, 'n_ctx') else 8192
            ratio = self._count_tokens() / max_ctx
            if ratio < 0.70:
                return
        except Exception:
            return
        keep = 8
        system = self.messages[0]
        to_summarize = self.messages[1:-keep]
        recent = self.messages[-keep:] if keep > 0 else self.messages[1:]
        if not to_summarize:
            return
        lines = []
        for m in to_summarize:
            role = m["role"].upper()
            content = m["content"]
            if len(content) > 400:
                content = content[:400] + "..."
            lines.append(f"# {role}\n{content}")
        self.status_var.set(f"Summarizing {len(to_summarize)} messages...")
        self.root.update()
        try:
            r = self.model.llm.create_chat_completion(
                messages=[{"role": "user", "content": "Summarize the key facts, completed work, files modified, and current state from this conversation in 2-3 sentences:\n\n" + "\n\n".join(lines)}],
                max_tokens=256, temperature=0.2, stream=False
            )
            summary = r["choices"][0]["message"]["content"].strip()
        except Exception:
            return
        summary_msg = {"role": "system", "content": f"[Summary of earlier conversation]\n{summary}"}
        self.messages[:] = [system, summary_msg] + recent
        self._invalidate_cache()
        self._gui_append("System", f"Memory compressed: {len(to_summarize)} messages summarized", "system")

    def cmd_send(self):
        text = self.input_text.get(1.0, tk.END).strip()
        if not text or self.running or not self.model.is_loaded():
            return
        self.input_text.delete(1.0, tk.END)
        self._last_user_message = text
        self._grammar_retry = False
        if self._plan_mode.get():
            self._plan_active = True
            self._plan_step = 0
            text = "[Plan first] List your numbered steps, then execute them one at a time.\n\n" + text
            self._gui_append("System", "Planning mode — list steps before tools", "system")
        self.running = True
        self._set_input_state(False)
        self._summarize_if_needed()
        self.trim_history()
        self._gui_append("You", text, "user")
        self.messages.append({"role": "user", "content": text})
        self.status_var.set("Thinking...")
        self._do_model_call()

    def cmd_stop(self):
        self._cancel = True
        self.status_var.set("Stopping...")

    def cmd_open_model(self):
        path = filedialog.askopenfilename(
            title="Select GGUF Model",
            filetypes=[("GGUF files", "*.gguf"), ("All files", "*.*")])
        if not path:
            return
        if self.running:
            self._gui_append("System", "Stop the current task before switching models.", "error")
            return
        self._model_path = path
        name = os.path.basename(path)
        self.model_lbl.config(text=name)
        self._gui_append("System", f"Loading model: {name}...", "system")
        self.status_var.set("Loading...")
        self.model.load(model_path=path, n_gpu_layers=self._gpu_layers.get(),
            callback=lambda err: self.root.after(0, self._on_model_loaded, err))

    def trim_history(self, max_tokens=6000):
        if not self.model.is_loaded() or len(self.messages) < 4:
            return
        total = self._count_tokens()
        if total <= max_tokens:
            return
        system = self.messages[0]
        keep = [system]
        token_budget = max_tokens - len(self.model.llm.tokenize(system["content"].encode("utf-8")))
        for m in reversed(self.messages[1:]):
            cost = len(self.model.llm.tokenize(m["content"].encode("utf-8")))
            if token_budget - cost >= 0:
                keep.insert(1, m)
                token_budget -= cost
            else:
                break
        if len(keep) < 3:
            keep = [system] + self.messages[-(max(1, len(self.messages) - 1)):]
        self.messages = keep
        self._invalidate_cache()

    def cmd_retry(self):
        if not self._last_user_message or self.running or not self.model.is_loaded():
            return
        while self.messages:
            last = self.messages[-1]
            if last["role"] == "assistant":
                self.messages.pop()
            elif last["role"] == "tool":
                self.messages.pop()
            elif last["role"] == "user" and last["content"].startswith("Tool result for "):
                self.messages.pop()
            else:
                break
        self._grammar_retry = False
        self._tool_steps = 0
        self._invalidate_cache()
        self._gui_append("System", "(retrying...)", "system")
        self.running = True
        self._set_input_state(False)
        self.status_var.set("Thinking...")
        self._do_model_call()

    def cmd_new(self):
        self.messages = [{"role": "system", "content": DEFAULT_SYSTEM}]
        self.history_name = None
        self._invalidate_cache()
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.delete(1.0, tk.END)
        self.chat_text.config(state=tk.DISABLED)
        self._gui_append("System", "New session started.", "system")
        self._update_context_meter()

    def cmd_save(self):
        name = filedialog.asksaveasfilename(
            initialdir=HISTORY_DIR, defaultextension=".json",
            filetypes=[("JSON files", "*.json")])
        if name:
            save_history(self.messages, name)
            self.history_name = os.path.basename(name)
            self.status_var.set(f"Saved: {self.history_name}")

    def cmd_load(self):
        name = filedialog.askopenfilename(
            initialdir=HISTORY_DIR, filetypes=[("JSON files", "*.json")])
        if name:
            self.messages = load_history(name)
            self.history_name = os.path.basename(name)
            self._invalidate_cache()
            self.chat_text.config(state=tk.NORMAL)
            self.chat_text.delete(1.0, tk.END)
            self.chat_text.config(state=tk.DISABLED)
            for m in self.messages:
                if m["role"] == "system":
                    self._gui_append("System", m["content"][:100] + "...", "system")
                else:
                    tag = m["role"]
                    content = m["content"][:200] + "..." if len(m["content"]) > 200 else m["content"]
                    self._gui_append(m["role"].title(), content, tag)
            self.status_var.set(f"Loaded: {self.history_name}")
            self._update_context_meter()

    def cmd_export(self):
        name = filedialog.asksaveasfilename(
            defaultextension=".md", filetypes=[("Markdown", "*.md"), ("All files", "*.*")])
        if not name:
            return
        export_markdown(self.messages, name)
        self.status_var.set(f"Exported: {os.path.basename(name)}")

    def cmd_edit_system(self):
        win = tk.Toplevel(self.root)
        win.title("System Prompt")
        win.geometry("600x400")
        text = scrolledtext.ScrolledText(win, wrap=tk.WORD, font=("Consolas", 11))
        text.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        text.insert(1.0, self.messages[0]["content"] if self.messages else DEFAULT_SYSTEM)
        def save():
            content = text.get(1.0, tk.END).strip()
            if self.messages:
                self.messages[0]["content"] = content
            else:
                self.messages.insert(0, {"role": "system", "content": content})
            self._invalidate_cache()
            win.destroy()
            self._gui_append("System", "System prompt updated.", "system")
        ttk.Button(win, text="Save", command=save).pack(pady=8)

    def cmd_save_preset(self):
        name = filedialog.asksaveasfilename(
            initialdir=PRESETS_DIR, defaultextension=".txt",
            filetypes=[("Text files", "*.txt")])
        if name:
            current = self.messages[0]["content"] if self.messages else DEFAULT_SYSTEM
            with open(name, "w", encoding="utf-8") as f:
                f.write(current)
            self._refresh_presets()
            self.status_var.set(f"Preset saved: {os.path.basename(name)}")

    def _load_preset(self, name):
        path = os.path.join(PRESETS_DIR, name + ".txt")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            if self.messages:
                self.messages[0]["content"] = content
            else:
                self.messages.insert(0, {"role": "system", "content": content})
            self._invalidate_cache()
            self._gui_append("System", f"Preset '{name}' loaded.", "system")

    def cmd_undo(self):
        result = tool_undo_last({})
        self._gui_append("System", result, "system")
        self._refresh_sidebar()
        if _app_index:
            threading.Thread(target=_app_index.build, daemon=True).start()

    def cmd_show_diff(self):
        diff = _last_diff or "No diff"
        win = tk.Toplevel(self.root)
        win.title("Last Diff")
        win.geometry("900x600")
        txt = scrolledtext.ScrolledText(win, font=("Consolas", 10))
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        txt.insert("1.0", diff)

    def run(self):
        self.root.mainloop()
