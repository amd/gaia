# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Interactive Windows pointer demo. Only the preview surface changes cursors."""

import ctypes
import time
import tkinter as tk

from gaia.computer.providers.windows.input_guard import last_input
from gaia.computer.providers.windows.pointer import TargetPointer


def main():
    user = ctypes.windll.user32
    user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    root.title("GAIA  ·  Pointer preview")
    scale = user.GetDpiForSystem() / 96
    width, height = round(516 * scale), round(316 * scale)
    root.resizable(False, False)
    root.configure(bg="#181714")
    surface = tk.Canvas(
        root,
        width=width,
        height=height,
        highlightthickness=0,
        bg="#181714",
        cursor="arrow",
    )
    surface.pack()

    def label(y, text, size, color, font="Segoe UI"):
        return surface.create_text(
            width // 2,
            round(y * scale),
            text=text,
            fill=color,
            font=(font, -round(size * scale)),
        )

    label(32, "G A I A     /     D E S K T O P", 11, "#E5B567", "Segoe UI Semibold")
    state = label(69, "You have control", 24, "#FFF9EC", "Segoe UI Semibold")
    label(
        101,
        "Rest your pointer here for 1.5 seconds. Move or type to take over.",
        14,
        "#D4D0C8",
    )
    for i in range(3):
        x, y = (123 + i * 135) * scale, 192 * scale
        for radius, color in ((39, "#38342C"), (24, "#60543F"), (6, "#F8D286")):
            r = radius * scale
            surface.create_oval(
                x - r,
                y - r,
                x + r,
                y + r,
                fill=color if radius == 6 else "",
                outline=color,
                width=scale,
            )
    label(282, "Preview only   ·   No app actions   ·   Esc to close", 12, "#C4BAA9")
    pointer = TargetPointer()
    end = time.monotonic() + 300
    active = None

    def tick():
        nonlocal active
        now = time.monotonic()
        if now >= end:
            root.destroy()
            return
        x, y = root.winfo_pointerxy()
        marker, idle = last_input()
        inside = root.winfo_containing(x, y) is surface
        if active is not None and (marker != active or not inside):
            surface.configure(cursor="arrow")
            surface.itemconfigure(state, text="You have control", fill="#FFF9EC")
            active = None
        elif active is None and inside and idle >= 1.5:
            active = marker
            pointer.show(x, y, marker, duration=end - now)
            surface.configure(cursor="none")
            surface.itemconfigure(state, text="GAIA has control", fill="#F8D286")
        root.after(16, tick)

    root.bind("<Escape>", lambda _: root.destroy())
    root.after(100, tick)
    root.after(200, lambda: root.attributes("-topmost", False))
    root.attributes("-topmost", True)
    try:
        root.mainloop()
    finally:
        pointer.close()


if __name__ == "__main__":
    main()
