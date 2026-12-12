"""LunaUX desktop GUI: offline decompile / disassemble / CFG using the local engine.

Also opens .rbxlx / .rbxmx files and exports them as a folder tree with every
script decompiled (see PlaceExport.py).

Run:  python GUI.py [bytecode-or-place-file]

Needs luna.pyd (Windows) or luna.so (Linux) built for the Python version you
run this with (3.13). Stdlib only: tkinter + LocalAPI.py from this folder.
"""

import base64
import binascii
import json
import os
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from LocalAPI import LunaError, LunaUXClient  # noqa: E402
from PlaceExport import PLACE_EXTS, PlaceError, export_place  # noqa: E402

APP_TITLE = "LunaUX Decompiler"
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".lunaux_gui.json")
DEFAULT_ENGINE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "luna.pyd" if os.name == "nt" else "luna.so"
)

# (name, default, description) - mirrors the options table in the README.
OPTIONS = [
    ("transformCompoundAssignments", True, "Collapse x = x + 1 into x += 1"),
    ("virtualizeContinues", True, "Reconstruct continue for loop-back jumps"),
    ("showFunctionInfo", True, "Comment with source line and closure name"),
    ("upvalueComments", True, "Comment listing captured upvalues"),
    ("forNumericSugaring", False, "Keep numeric for step explicit"),
    ("genericForSugaring", False, "Keep trailing nil in next, tbl, nil"),
    ("collapseGuardClasuses", True, "One-line guard clauses"),
    ("expandWhileCondition", False, "Keep loop guard as break in body"),
    ("inlineEmptyFunctions", True, "Close empty functions on one line"),
    ("emitUtf", True, "Raw UTF-8 instead of octal escapes"),
    ("useConst", False, "Emit const for never-reassigned locals"),
    ("stringInterpolation", True, "Rewrite (\"%s\"):format(x) to `{x}`"),
    ("typeAnnotations", True, "Annotate inferred Luau types"),
    ("inlineTroughBlock", False, "Inline expressions across blocks"),
]

MODES = ("Decompile", "Disassemble", "CFG")

LUAU_KEYWORDS = (
    "and break continue do else elseif end export false for function if in local "
    "nil not or repeat return then true type typeof until while const"
).split()

THEME = {
    "bg": "#1e1e2e", "panel": "#181825", "fg": "#cdd6f4", "muted": "#7f849c",
    "accent": "#cba6f7", "select": "#45475a", "keyword": "#cba6f7",
    "string": "#a6e3a1", "number": "#fab387", "comment": "#6c7086",
}


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


def parse_bytecode_text(text):
    """Accept base64 or hex bytecode pasted as text."""
    compact = re.sub(r"\s+", "", text)
    if not compact:
        raise ValueError("no bytecode pasted")
    if re.fullmatch(r"(?:[0-9a-fA-F]{2})+", compact):
        return bytes.fromhex(compact)
    try:
        return base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("pasted text is neither base64 nor hex bytecode") from None


class CodeView(ttk.Frame):
    """Read-only text widget with line numbers and light Luau highlighting."""

    def __init__(self, master):
        super().__init__(master)
        mono = ("Consolas", 11) if os.name == "nt" else ("DejaVu Sans Mono", 10)
        common = dict(bg=THEME["bg"], fg=THEME["fg"], font=mono, bd=0, highlightthickness=0)
        self.lines = tk.Text(self, width=5, padx=6, takefocus=0, state="disabled",
                             fg=THEME["muted"], **{k: v for k, v in common.items() if k != "fg"})
        self.text = tk.Text(self, wrap="none", undo=False, insertbackground=THEME["fg"],
                            selectbackground=THEME["select"], padx=8, **common)
        ys = ttk.Scrollbar(self, orient="vertical", command=self._yview)
        xs = ttk.Scrollbar(self, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=lambda a, b: (ys.set(a, b), self.lines.yview_moveto(a)),
                            xscrollcommand=xs.set)
        self.lines.grid(row=0, column=0, sticky="ns")
        self.text.grid(row=0, column=1, sticky="nsew")
        ys.grid(row=0, column=2, sticky="ns")
        xs.grid(row=1, column=1, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        for tag in ("keyword", "string", "number", "comment"):
            self.text.tag_configure(tag, foreground=THEME[tag])
        self.text.tag_configure("found", background="#f9e2af", foreground="#1e1e2e")
        # Read-only but still selectable / copyable.
        self.text.bind("<Key>", self._block_edits)
        self.lines.bind("<MouseWheel>", lambda e: "break")

    def _yview(self, *args):
        self.text.yview(*args)
        self.lines.yview(*args)

    @staticmethod
    def _block_edits(event):
        if event.state & 0x4 and event.keysym.lower() in ("c", "a"):
            if event.keysym.lower() == "a":
                event.widget.tag_add("sel", "1.0", "end-1c")
                return "break"
            return None
        if event.keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"):
            return None
        return "break"

    def set(self, content, highlight=True):
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        count = int(self.text.index("end-1c").split(".")[0])
        self.lines.configure(state="normal")
        self.lines.delete("1.0", "end")
        self.lines.insert("1.0", "\n".join(str(i) for i in range(1, count + 1)))
        self.lines.configure(state="disabled", width=max(4, len(str(count)) + 1))
        if highlight and len(content) < 2_000_000:
            self._highlight(content)

    def get(self):
        return self.text.get("1.0", "end-1c")

    def _highlight(self, content):
        patterns = [
            ("comment", r"--\[(?P<ceq>=*)\[.*?\](?P=ceq)\]|--[^\n]*"),
            ("string", r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|\[(?P<seq>=*)\[.*?\](?P=seq)\]"),
            ("number", r"\b0[xX][0-9a-fA-F_]+\b|\b0[bB][01_]+\b|\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\b"),
            ("keyword", r"\b(?:" + "|".join(LUAU_KEYWORDS) + r")\b"),
        ]
        master = re.compile("|".join(f"(?P<{n}>{p})" for n, p in patterns), re.S)
        for m in master.finditer(content):
            tag = m.lastgroup
            self.text.tag_add(tag, f"1.0+{m.start()}c", f"1.0+{m.end()}c")

    def find(self, needle, start="insert"):
        self.text.tag_remove("found", "1.0", "end")
        if not needle:
            return False
        pos = self.text.search(needle, f"{start}+1c", nocase=True, stopindex="end") or \
            self.text.search(needle, "1.0", nocase=True, stopindex="end")
        if not pos:
            return False
        end = f"{pos}+{len(needle)}c"
        self.text.tag_add("found", pos, end)
        self.text.mark_set("insert", pos)
        self.text.see(pos)
        return True


class App(tk.Tk):
    def __init__(self, initial_file=None):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1150x780")
        self.minsize(800, 600)
        self.cfg = load_config()
        self.client = None
        self.engine_error = "no engine selected"
        self.bytecode = None
        self.place_path = None
        self.source_name = None
        self.busy = False
        self.cancel_flag = threading.Event()

        self.engine_path = tk.StringVar(value=self.cfg.get("engine", DEFAULT_ENGINE))
        self.mode = tk.StringVar(value=self.cfg.get("mode", MODES[0]))
        saved_opts = self.cfg.get("options", {})
        self.opt_vars = {name: tk.BooleanVar(value=saved_opts.get(name, default))
                         for name, default, _ in OPTIONS}
        self.status = tk.StringVar(value="Ready")
        self.find_var = tk.StringVar()

        self._style()
        self._build()
        self._bind_keys()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._load_engine)
        if initial_file:
            self.after(100, lambda: self._open_path(initial_file))

    # ---------- layout ----------
    def _style(self):
        self.configure(bg=THEME["panel"])
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=THEME["panel"], foreground=THEME["fg"],
                    fieldbackground=THEME["bg"], bordercolor=THEME["select"])
        s.configure("TButton", background=THEME["select"], padding=(10, 4))
        s.map("TButton", background=[("active", THEME["accent"]), ("disabled", THEME["panel"])],
              foreground=[("active", THEME["panel"]), ("disabled", THEME["muted"])])
        s.configure("Accent.TButton", background=THEME["accent"], foreground=THEME["panel"])
        s.configure("TCheckbutton", background=THEME["panel"], foreground=THEME["fg"])
        s.map("TCheckbutton", background=[("active", THEME["panel"])])
        s.configure("TRadiobutton", background=THEME["panel"], foreground=THEME["fg"])
        s.map("TRadiobutton", background=[("active", THEME["panel"])])
        s.configure("Muted.TLabel", foreground=THEME["muted"])
        s.configure("Head.TLabel", foreground=THEME["accent"], font=("TkDefaultFont", 10, "bold"))
        s.configure("TEntry", fieldbackground=THEME["bg"], foreground=THEME["fg"])

    def _build(self):
        # Top bar: engine path.
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Engine:").pack(side="left")
        ttk.Entry(top, textvariable=self.engine_path).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(top, text="Browse…", command=self._browse_engine).pack(side="left")
        ttk.Button(top, text="Load", command=self._load_engine).pack(side="left", padx=(6, 0))

        ttk.Label(self, textvariable=self.status, style="Muted.TLabel",
                  padding=(10, 4)).pack(fill="x", side="bottom")

        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=10)

        # Left: input + options.
        left = ttk.Frame(body, padding=(0, 0, 8, 0))
        body.add(left, weight=0)

        ttk.Label(left, text="Input", style="Head.TLabel").pack(anchor="w")
        row = ttk.Frame(left)
        row.pack(fill="x", pady=(4, 2))
        ttk.Button(row, text="Open file…", command=self._open_file).pack(side="left")
        ttk.Button(row, text="Use pasted", command=self._use_pasted).pack(side="left", padx=6)
        self.input_label = ttk.Label(left, text="No bytecode loaded", style="Muted.TLabel")
        self.input_label.pack(anchor="w", pady=(2, 4))
        ttk.Label(left, text="Paste base64 / hex bytecode:", style="Muted.TLabel").pack(anchor="w")
        self.paste = tk.Text(left, height=3, width=38, wrap="char", bg=THEME["bg"], fg=THEME["fg"],
                             insertbackground=THEME["fg"], bd=0, highlightthickness=1,
                             highlightbackground=THEME["select"], font=("TkFixedFont", 9))
        self.paste.pack(fill="x", pady=(2, 10))

        ttk.Label(left, text="Mode", style="Head.TLabel").pack(anchor="w")
        mrow = ttk.Frame(left)
        mrow.pack(fill="x", pady=(2, 8))
        for m in MODES:
            ttk.Radiobutton(mrow, text=m, value=m, variable=self.mode,
                            command=self._on_mode).pack(side="left", padx=(0, 10))
        self.run_btn = ttk.Button(left, text="Run  (F5)", style="Accent.TButton", command=self._run)
        self.run_btn.pack(fill="x", pady=(0, 10))

        ohead = ttk.Frame(left)
        ohead.pack(fill="x")
        ttk.Label(ohead, text="Decompile options", style="Head.TLabel").pack(side="left")
        ttk.Button(ohead, text="Defaults", command=self._reset_options).pack(side="right")
        self.opts_frame = ttk.Frame(left)
        self.opts_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.opt_widgets = []
        for name, _, desc in OPTIONS:
            cb = ttk.Checkbutton(self.opts_frame, text=name, variable=self.opt_vars[name])
            cb.pack(anchor="w")
            Tooltip(cb, desc)
            self.opt_widgets.append(cb)


        # Right: output.
        right = ttk.Frame(body)
        body.add(right, weight=1)
        bar = ttk.Frame(right)
        bar.pack(fill="x", pady=(0, 4))
        self.out_label = ttk.Label(bar, text="Output", style="Head.TLabel")
        self.out_label.pack(side="left")
        ttk.Button(bar, text="Save…", command=self._save).pack(side="right")
        ttk.Button(bar, text="Copy", command=self._copy).pack(side="right", padx=6)
        fe = ttk.Entry(bar, textvariable=self.find_var, width=22)
        fe.pack(side="right")
        fe.bind("<Return>", lambda e: self._find())
        self.find_entry = fe
        ttk.Label(bar, text="Find:", style="Muted.TLabel").pack(side="right", padx=(0, 4))
        self.view = CodeView(right)
        self.view.pack(fill="both", expand=True)

        self._on_mode()

    def _bind_keys(self):
        self.bind("<F5>", lambda e: self._run())
        self.bind("<Control-o>", lambda e: self._open_file())
        self.bind("<Control-s>", lambda e: self._save())
        self.bind("<Control-f>", lambda e: (self.find_entry.focus_set(), "break")[1])
        self.bind("<F3>", lambda e: self._find())

    # ---------- engine ----------
    def _browse_engine(self):
        path = filedialog.askopenfilename(
            title="Select LunaUX engine",
            filetypes=[("LunaUX engine", "*.pyd *.so"), ("All files", "*.*")],
        )
        if path:
            self.engine_path.set(path)
            self._load_engine()

    def _load_engine(self):
        path = self.engine_path.get().strip()
        try:
            self.client = LunaUXClient(path)
        except LunaError as e:
            self.client = None
            self.engine_error = str(e)
            self._set_status(f"Engine not loaded: {e}")
            return
        self.engine_error = None
        self.cfg["engine"] = path
        self._set_status(f"Engine loaded: {os.path.basename(path)}")

    # ---------- input ----------
    def _open_file(self):
        path = filedialog.askopenfilename(
            title="Open Luau bytecode or Roblox place",
            initialdir=self.cfg.get("last_dir") or os.getcwd(),
            filetypes=[("Bytecode or place", "*.luauc *.luac *.bin *.rbxlx *.rbxmx"),
                       ("Luau bytecode", "*.luauc *.luac *.bin"),
                       ("Roblox place / model (XML)", "*.rbxlx *.rbxmx"), ("All files", "*.*")],
        )
        if path:
            self._open_path(path)

    def _open_path(self, path):
        if os.path.splitext(path)[1].lower() in PLACE_EXTS:
            if not os.path.isfile(path):
                messagebox.showerror(APP_TITLE, f"File not found:\n{path}")
                return
            self.cfg["last_dir"] = os.path.dirname(os.path.abspath(path))
            self.bytecode = None
            self.place_path = path
            self.source_name = os.path.basename(path)
            size = os.path.getsize(path)
            self.input_label.configure(text=f"Place: {self.source_name}  ({size:,} bytes)")
            self._run()
            return
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            messagebox.showerror(APP_TITLE, f"Could not read file:\n{e}")
            return
        self.cfg["last_dir"] = os.path.dirname(os.path.abspath(path))
        self._set_input(data, os.path.basename(path))
        self._run()

    def _use_pasted(self):
        try:
            data = parse_bytecode_text(self.paste.get("1.0", "end"))
        except ValueError as e:
            messagebox.showerror(APP_TITLE, str(e))
            return
        self._set_input(data, "pasted bytecode")
        self._run()

    def _set_input(self, data, name):
        self.place_path = None
        self.bytecode = data
        self.source_name = name
        self.input_label.configure(text=f"{name}  ({len(data):,} bytes)")

    # ---------- actions ----------
    def _on_mode(self):
        state = "normal" if self.mode.get() == "Decompile" else "disabled"
        for w in self.opt_widgets:
            w.configure(state=state)

    def _reset_options(self):
        for name, default, _ in OPTIONS:
            self.opt_vars[name].set(default)

    def _run(self):
        if self.busy:
            return
        if self.client is None:
            py = "%d.%d" % sys.version_info[:2]
            hint = ("\n\nThe engine is built for Python 3.13 but this is Python "
                    f"{py}. Install Python 3.13 and run:  py -3.13 GUI.py") if py != "3.13" else ""
            messagebox.showerror(APP_TITLE, f"The engine is not loaded:\n{self.engine_error}{hint}\n\n"
                                 "Download luna.pyd (Windows) / luna.so (Linux) from "
                                 "lunaux-decompiler.dev/download, put it next to GUI.py "
                                 "or select it with Browse…, then click Load.")
            return
        if self.place_path:
            self._run_place()
            return
        if self.bytecode is None:
            if self.paste.get("1.0", "end").strip():
                self._use_pasted()
            else:
                self._set_status("Open a bytecode file or paste bytecode first")
            return
        mode = self.mode.get()
        options = {n: v.get() for n, v in self.opt_vars.items()}
        self.busy = True
        self.run_btn.configure(state="disabled")
        self._set_status(f"{mode} {self.source_name}…")
        threading.Thread(target=self._worker, args=(mode, self.bytecode, options), daemon=True).start()

    def _worker(self, mode, data, options):
        try:
            if mode == "Decompile":
                out = self.client.decompile(data, options)
            elif mode == "Disassemble":
                out = self.client.disassemble(data)
            else:
                out = self.client.cfg(data)
                try:
                    out = json.dumps(json.loads(out), indent=2)
                except ValueError:
                    pass
            err = None
        except LunaError as e:
            out, err = None, str(e)
        except Exception as e:  # engine crash surfaces as anything
            out, err = None, f"{type(e).__name__}: {e}"
        self.after(0, self._done, mode, out, err)

    def _done(self, mode, out, err):
        self.busy = False
        self.run_btn.configure(state="normal")
        if err is not None:
            self.view.set(f"-- {mode} failed\n-- {err}", highlight=True)
            self._set_status(f"{mode} failed: {err}")
            return
        self.view.set(out, highlight=(mode == "Decompile"))
        self.out_label.configure(text=f"Output — {mode}: {self.source_name}")
        lines = out.count("\n") + 1
        self._set_status(f"{mode} done: {lines:,} lines")

    # ---------- place export ----------
    def _run_place(self):
        dlg = ExportDialog(self, self.place_path, self.cfg)
        self.wait_window(dlg)
        if not dlg.result:
            return
        out_dir, write_place, skip_empty = dlg.result
        self.cfg.update(export_dir=out_dir, export_rbxlx=write_place, export_skip_empty=skip_empty)
        options = {n: v.get() for n, v in self.opt_vars.items()}
        self.busy = True
        self.cancel_flag.clear()
        self.run_btn.configure(text="Cancel export", command=self.cancel_flag.set)
        self._set_status(f"Reading {self.source_name}…")
        threading.Thread(target=self._place_worker, daemon=True,
                         args=(self.place_path, out_dir, options, write_place, skip_empty)).start()

    def _place_worker(self, path, out_dir, options, write_place, skip_empty):
        last = [0.0]

        def progress(done, total, rel):
            now = time.monotonic()
            if now - last[0] > 0.1 or done == total:
                last[0] = now
                self.after(0, self._set_status, f"Decompiling {done:,}/{total:,}: {rel}")

        try:
            report = export_place(path, out_dir, lambda bc: self.client.decompile(bc, options),
                                  write_place=write_place, skip_empty=skip_empty,
                                  progress=progress, cancel=self.cancel_flag.is_set)
            err = None
        except (PlaceError, OSError) as e:
            report, err = None, str(e)
        except Exception as e:
            report, err = None, f"{type(e).__name__}: {e}"
        self.after(0, self._place_done, report, err)

    def _place_done(self, report, err):
        self.busy = False
        self.run_btn.configure(text="Run  (F5)", command=self._run)
        self.out_label.configure(text=f"Output — Export: {self.source_name}")
        if err is not None:
            self.view.set(f"-- Export failed\n-- {err}")
            self._set_status(f"Export failed: {err}")
            return
        self.view.set(report.summary(), highlight=False)
        state = "cancelled" if report.cancelled else "done"
        self._set_status(f"Export {state}: {report.scripts:,} scripts, "
                         f"{len(report.failed):,} failed → {report.root}")
        if not report.cancelled and messagebox.askyesno(APP_TITLE, "Export finished.\n\nOpen the output folder?"):
            open_folder(report.root)

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.view.get())
        self._set_status("Output copied to clipboard")

    def _save(self):
        content = self.view.get()
        if not content:
            return
        ext = {"Decompile": ".luau", "Disassemble": ".txt", "CFG": ".json"}[self.mode.get()]
        base = os.path.splitext(self.source_name or "output")[0].replace(" ", "_")
        path = filedialog.asksaveasfilename(
            title="Save output", defaultextension=ext, initialfile=base + ext,
            initialdir=self.cfg.get("last_dir") or os.getcwd(),
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
        except OSError as e:
            messagebox.showerror(APP_TITLE, f"Could not save:\n{e}")
            return
        self._set_status(f"Saved {path}")

    def _find(self):
        if not self.view.find(self.find_var.get()):
            self._set_status(f"'{self.find_var.get()}' not found")

    def _set_status(self, text):
        self.status.set(text)

    def _on_close(self):
        self.cancel_flag.set()
        self.cfg["mode"] = self.mode.get()
        self.cfg["options"] = {n: v.get() for n, v in self.opt_vars.items()}
        save_config(self.cfg)
        self.destroy()


class ExportDialog(tk.Toplevel):
    """Ask where to export a place and how."""

    def __init__(self, master, place_path, cfg):
        super().__init__(master)
        self.title("Export place")
        self.configure(bg=THEME["panel"])
        self.resizable(False, False)
        self.transient(master)
        self.result = None
        default_dir = cfg.get("export_dir") or os.path.dirname(os.path.abspath(place_path))
        self.out_dir = tk.StringVar(value=default_dir)
        self.write_place = tk.BooleanVar(value=cfg.get("export_rbxlx", True))
        self.skip_empty = tk.BooleanVar(value=cfg.get("export_skip_empty", False))
        stem = os.path.splitext(os.path.basename(place_path))[0]

        f = ttk.Frame(self, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"Export {os.path.basename(place_path)}", style="Head.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="Output folder:").grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(f, textvariable=self.out_dir, width=52).grid(row=1, column=1, padx=6, pady=(10, 0))
        ttk.Button(f, text="Browse…", command=self._browse).grid(row=1, column=2, pady=(10, 0))
        ttk.Label(f, text=f"The folder tree is written to <output folder>/{stem}/", style="Muted.TLabel").grid(
            row=2, column=1, columnspan=2, sticky="w")
        ttk.Checkbutton(f, text=f"Also write {stem}.decompiled{os.path.splitext(place_path)[1]} "
                                "(the place with decompiled sources)",
                        variable=self.write_place).grid(row=3, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Checkbutton(f, text="Skip folders that contain no scripts",
                        variable=self.skip_empty).grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="Scripts are decompiled with the options checked in the main window.",
                  style="Muted.TLabel").grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))
        btns = ttk.Frame(f)
        btns.grid(row=6, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Export", style="Accent.TButton", command=self._ok).pack(side="right", padx=6)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        self.geometry(f"+{master.winfo_rootx() + 120}+{master.winfo_rooty() + 120}")
        self.grab_set()

    def _browse(self):
        path = filedialog.askdirectory(parent=self, initialdir=self.out_dir.get() or os.getcwd())
        if path:
            self.out_dir.set(path)

    def _ok(self):
        out = self.out_dir.get().strip()
        if not out:
            return
        self.result = (out, self.write_place.get(), self.skip_empty.get())
        self.destroy()


def open_folder(path):
    try:
        if os.name == "nt":
            os.startfile(path)  # noqa: S606 - opening a folder the user chose
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except OSError:
        pass


class Tooltip:
    def __init__(self, widget, text):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _):
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 2
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, bg=THEME["select"], fg=THEME["fg"],
                 padx=6, pady=3).pack()

    def _hide(self, _):
        if self.tip:
            self.tip.destroy()
            self.tip = None


def main():
    App(sys.argv[1] if len(sys.argv) > 1 else None).mainloop()


if __name__ == "__main__":
    main()
