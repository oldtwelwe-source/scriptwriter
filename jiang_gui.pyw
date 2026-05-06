"""
Prof. Jiang Script Writer — GUI launcher
Double-click this file (or the .bat shortcut) to open a window,
paste the competitor's script, press "Написать сценарий".
"""

import os
import sys
import threading
import subprocess
import queue
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

HERE = Path(__file__).resolve().parent


# Layout-independent Ctrl+{C,V,X,A,Z,Y} — fixes broken hotkeys on non-Latin
# keyboard layouts (Russian, etc.) where Ctrl+V doesn't trigger <<Paste>>.
_KEYCODE_ACTIONS = {
    67: "<<Copy>>",       # C
    86: "<<Paste>>",      # V
    88: "<<Cut>>",        # X
    65: "select_all",     # A
    90: "<<Undo>>",       # Z
    89: "<<Redo>>",       # Y
}


def _bind_layout_independent_hotkeys(widget):
    def on_ctrl_key(event):
        action = _KEYCODE_ACTIONS.get(event.keycode)
        if not action:
            return
        if action == "select_all":
            try:
                widget.tag_add("sel", "1.0", "end-1c")  # Text / ScrolledText
            except (tk.TclError, AttributeError):
                try:
                    widget.select_range(0, "end")  # Entry
                except tk.TclError:
                    pass
            return "break"
        try:
            widget.event_generate(action)
        except tk.TclError:
            pass
        return "break"
    widget.bind("<Control-KeyPress>", on_ctrl_key)
GENERATOR = HERE / "generate_jiang.py"
OUTPUT_ROOT = Path(r"D:\MyChannelsIRL\jiang")


class App:
    def __init__(self, root):
        self.root = root
        root.title("Prof. Jiang — Script Writer")
        root.geometry("900x680")
        root.configure(bg="#1e1e1e")

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        top = tk.Frame(root, bg="#1e1e1e")
        top.pack(fill="x", padx=12, pady=(12, 6))

        tk.Label(
            top,
            text="Вставь сценарий конкурента и нажми кнопку.",
            fg="#e0e0e0", bg="#1e1e1e", font=("Segoe UI", 11),
        ).pack(side="left")

        self.only_rewrite_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            top, text="Только rewrite (1 вызов, дешевле)",
            variable=self.only_rewrite_var,
        ).pack(side="right")

        # Competitor title row
        title_row = tk.Frame(root, bg="#1e1e1e")
        title_row.pack(fill="x", padx=12, pady=(0, 4))
        tk.Label(
            title_row, text="Название конкурента:",
            fg="#a0a0a0", bg="#1e1e1e", font=("Segoe UI", 9),
        ).pack(side="left")
        self.source_title_var = tk.StringVar()
        title_entry = tk.Entry(
            title_row, textvariable=self.source_title_var,
            bg="#2a2a2a", fg="#e0e0e0", insertbackground="#e0e0e0",
            relief="flat", font=("Segoe UI", 10), width=70,
        )
        title_entry.pack(side="left", padx=(8, 0), fill="x", expand=True)
        _bind_layout_independent_hotkeys(title_entry)

        # Input area
        self.input_text = scrolledtext.ScrolledText(
            root, wrap="word", font=("Consolas", 10),
            bg="#252525", fg="#e0e0e0", insertbackground="#e0e0e0",
            height=18, relief="flat", borderwidth=0,
            undo=True,
        )
        self.input_text.pack(fill="both", expand=True, padx=12, pady=6)
        _bind_layout_independent_hotkeys(self.input_text)

        # Right-click context menu (Paste/Copy/Cut/Select All)
        self._ctx_menu = tk.Menu(self.input_text, tearoff=0)
        self._ctx_menu.add_command(label="Вставить", command=lambda: self.input_text.event_generate("<<Paste>>"))
        self._ctx_menu.add_command(label="Копировать", command=lambda: self.input_text.event_generate("<<Copy>>"))
        self._ctx_menu.add_command(label="Вырезать", command=lambda: self.input_text.event_generate("<<Cut>>"))
        self._ctx_menu.add_separator()
        self._ctx_menu.add_command(label="Выделить всё", command=lambda: self.input_text.tag_add("sel", "1.0", "end-1c"))
        self.input_text.bind("<Button-3>", lambda e: self._ctx_menu.tk_popup(e.x_root, e.y_root))

        # Buttons
        btns = tk.Frame(root, bg="#1e1e1e")
        btns.pack(fill="x", padx=12, pady=6)

        self.run_btn = tk.Button(
            btns, text="Написать сценарий",
            command=self.on_run,
            bg="#0e7c3a", fg="white", font=("Segoe UI", 11, "bold"),
            activebackground="#0f8f42", activeforeground="white",
            relief="flat", padx=16, pady=8, cursor="hand2",
        )
        self.run_btn.pack(side="left")

        tk.Button(
            btns, text="Очистить", command=lambda: self.input_text.delete("1.0", "end"),
            bg="#3a3a3a", fg="#e0e0e0", relief="flat", padx=12, pady=8,
            activebackground="#4a4a4a", activeforeground="#e0e0e0",
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        self.open_folder_btn = tk.Button(
            btns, text="Открыть папку результата",
            command=self.open_last_folder, state="disabled",
            bg="#3a3a3a", fg="#e0e0e0", relief="flat", padx=12, pady=8,
            activebackground="#4a4a4a", activeforeground="#e0e0e0",
            cursor="hand2",
        )
        self.open_folder_btn.pack(side="right")

        # Log
        tk.Label(
            root, text="Лог:", fg="#a0a0a0", bg="#1e1e1e", font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", padx=12, pady=(8, 0))
        self.log = scrolledtext.ScrolledText(
            root, wrap="word", font=("Consolas", 9),
            bg="#141414", fg="#b0e0b0", height=10, relief="flat", borderwidth=0,
        )
        self.log.pack(fill="both", expand=False, padx=12, pady=(2, 12))
        self.log.configure(state="disabled")

        self.last_folder = None
        self.msg_q = queue.Queue()
        self.root.after(100, self._drain_queue)

    # ------- log -------
    def _log_write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _drain_queue(self):
        try:
            while True:
                kind, payload = self.msg_q.get_nowait()
                if kind == "log":
                    self._log_write(payload)
                elif kind == "done":
                    ok, folder = payload
                    self.run_btn.configure(state="normal", text="Написать сценарий")
                    if ok and folder:
                        self.last_folder = folder
                        self.open_folder_btn.configure(state="normal")
                        messagebox.showinfo("Готово", f"Сценарий сохранён в:\n{folder}")
                    elif not ok:
                        messagebox.showerror("Ошибка", "Генерация не удалась. Смотри лог.")
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)

    # ------- run -------
    def on_run(self):
        source = self.input_text.get("1.0", "end").strip()
        if len(source.split()) < 200:
            messagebox.showwarning("Мало текста", "Вставь сценарий побольше (минимум ~200 слов).")
            return
        if not GENERATOR.exists():
            messagebox.showerror("Ошибка", f"Не найден скрипт:\n{GENERATOR}")
            return
        if not os.environ.get("KIE_API_KEY"):
            messagebox.showerror("Ошибка", "Переменная окружения KIE_API_KEY не задана.")
            return

        self.run_btn.configure(state="disabled", text="Генерирую...")
        self._log_write("\n=== start ===\n")

        prev_folders = self._list_folders()
        thread = threading.Thread(
            target=self._run_worker,
            args=(source, self.only_rewrite_var.get(), self.source_title_var.get().strip(), prev_folders),
            daemon=True,
        )
        thread.start()

    def _list_folders(self):
        if not OUTPUT_ROOT.exists():
            return set()
        return {p.name for p in OUTPUT_ROOT.iterdir() if p.is_dir() and p.name.isdigit()}

    def _run_worker(self, source, only_rewrite, source_title, prev_folders):
        cmd = [sys.executable, str(GENERATOR), "--source-text", source]
        if only_rewrite:
            cmd.append("--only-rewrite")
        if source_title:
            cmd += ["--source-title", source_title]
        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            creation = 0
            if os.name == "nt":
                creation = 0x08000000  # CREATE_NO_WINDOW
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                env=env, creationflags=creation,
            )
            for line in proc.stdout:
                self.msg_q.put(("log", line))
            rc = proc.wait()
        except Exception as e:
            self.msg_q.put(("log", f"\nEXCEPTION: {e}\n"))
            self.msg_q.put(("done", (False, None)))
            return

        new_folders = self._list_folders() - prev_folders
        folder = None
        if new_folders:
            folder = OUTPUT_ROOT / max(new_folders, key=lambda n: int(n))
        self.msg_q.put(("done", (rc == 0, folder)))

    def open_last_folder(self):
        if self.last_folder and self.last_folder.exists():
            os.startfile(str(self.last_folder))


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
