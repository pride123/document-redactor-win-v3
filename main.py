import ctypes
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox


def main():
    if os.name == "nt":
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        from redactor.ui import App

        app = App()
    except Exception:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Обезличивание документов",
            "Не удалось запустить приложение. Распакуйте весь ZIP в одну папку и запустите DocRedactor.exe.",
            parent=root,
        )
        root.destroy()
        return 1
    if len(sys.argv) > 1:
        app.after(0, app.import_paths, tuple(map(Path, sys.argv[1:])))
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
