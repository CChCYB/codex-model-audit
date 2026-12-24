import sys
import tkinter as tk


def window(root, a, b):
    import tkinter as tk

    w = tk.Toplevel(root)
    w.withdraw()
    w.title("Codex · 重路由提醒 · " + sys.argv[1])
    w.configure(background="white")
    w.resizable(False, False)
    w.attributes("-topmost", True)
    tk.Label(
        w,
        text="检测到模型重路由",
        font=("Microsoft YaHei UI", 13, "bold"),
        fg="#8A4405",
        bg="white",
        anchor="w",
    ).pack(anchor="w", padx=22, pady=(18, 6))
    detail = (a + "  →  " + b) if a and b else "Codex 已报告模型重路由。"
    tk.Label(
        w,
        text=detail,
        font=("Microsoft YaHei UI", 10),
        fg="#203040",
        bg="white",
        wraplength=405,
        justify="left",
    ).pack(anchor="w", padx=22, pady=6)
    tk.Button(
        w,
        text="知道了",
        command=root.quit,
        relief="flat",
        padx=12,
        pady=4,
        bg="#e7edf1",
        fg="#203040",
    ).pack(side="right", padx=22, pady=(8, 17))
    w.update_idletasks()
    w.geometry(
        "+%d+%d"
        % (
            max(0, w.winfo_screenwidth() - w.winfo_reqwidth() - 42),
            max(0, w.winfo_screenheight() - w.winfo_reqheight() - 108),
        )
    )
    w.deiconify()
    w.lift()
    w.protocol("WM_DELETE_WINDOW", root.quit)


if __name__ == "__main__":
    root = tk.Tk()
    root.withdraw()
    window(root, *[x if x != "-" else None for x in sys.argv[2:4]])
    root.mainloop()
    root.destroy()
