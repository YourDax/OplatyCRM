"""Compatibility launcher for versions that only download the Oplati.exe asset."""
import json
import os
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import ttk

import updater


def original_executable(replacement, bridge):
    try:
        filename, identity = json.loads(replacement or "null")
        original = Path(filename)
        if original.is_absolute() and original != bridge and updater.file_identity(original) == identity:
            return original
    except (OSError, ValueError, TypeError):
        pass
    return None


def legacy_parent(bridge):
    """Find the calling EXE when an early updater did not include REPLACE_ENV."""
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(ProcessEntry)
    ]
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return None
    parents = {}
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        exists = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while exists:
            parents[entry.pid] = entry.parent
            exists = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)

    pid = os.getpid()
    # PyInstaller's one-file bootloader can be the immediate parent.
    for _ in range(2):
        pid = parents.get(pid)
        if not pid:
            break
        process = kernel.OpenProcess(0x1000, False, pid)
        if not process:
            break
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if not kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length)):
                break
            executable = Path(path.value)
            if executable != bridge:
                return executable
        finally:
            kernel.CloseHandle(process)
    return None


def main():
    legacy_root = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Oplati" / "updates"
    portable_root = legacy_root / "portable"
    launcher = Path(sys.executable)
    launch = os.environ.pop(updater.LAUNCH_ENV, None)
    replacement = os.environ.pop(updater.REPLACE_ENV, None)
    original = original_executable(replacement, launcher)
    if not replacement and launch and Path(launch).parent == legacy_root and launcher.is_relative_to(legacy_root):
        original = legacy_parent(launcher)
        if original:
            try:
                replacement = json.dumps([str(original), updater.file_identity(original)])
            except OSError:
                original = None
    if original is None:
        replacement = None
    install = replacement if original and not original.is_relative_to(legacy_root) else None

    window = tk.Tk()
    window.withdraw()
    window.title("Обновление «Оплати»")
    window.resizable(False, False)
    body = ttk.Frame(window, padding=20)
    body.grid(sticky="nsew")
    status = tk.StringVar(value="Проверяю обновления…")
    ttk.Label(body, textvariable=status, width=52, wraplength=410).grid(sticky="w")
    buttons = ttk.Frame(body, padding=(0, 12, 0, 0))
    buttons.grid(sticky="w")
    control = updater.UpdateControl()
    skip = ttk.Button(buttons, text="Открыть текущую версию")
    retry = ttk.Button(buttons, text="Повторить")
    close = ttk.Button(buttons, text="Закрыть", command=window.destroy)
    if original:
        skip.pack(side="left")
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    if launch and not updater.confirm_start(Path(launch)):
        window.destroy()
        return 1
    window.deiconify()

    def run():
        nonlocal control
        control = updater.UpdateControl()
        messages = SimpleQueue()
        retry.pack_forget()
        close.pack_forget()
        skip.state(["!disabled"])
        pool = ThreadPoolExecutor(max_workers=2)
        upgrade = pool.submit(
            updater.select_version, portable_root, sys.argv[1:], messages.put,
            launcher if not launch and not launcher.is_relative_to(legacy_root) else None,
            control=control, bridge=True, replacement=install,
        )
        fallback = None

        def reopen_original():
            nonlocal fallback
            if fallback is None and original_executable(replacement, launcher):
                skip.state(["disabled"])
                status.set("Открываю текущую версию…")
                fallback = pool.submit(updater.start_executable, original, legacy_root, sys.argv[1:])

        def skip_update():
            if control.skip():
                reopen_original()

        def poll():
            try:
                while True:
                    message = messages.get_nowait()
                    if fallback is None:
                        status.set(message)
                        if message.startswith("Запускаю"):
                            skip.state(["disabled"])
            except Empty:
                pass
            if fallback and fallback.done() and fallback.result():
                pool.shutdown(wait=False)
                window.destroy()
                return
            if upgrade.done():
                try:
                    started = upgrade.result()
                except OSError:
                    started = False
                if started:
                    pool.shutdown(wait=False)
                    window.destroy()
                    return
                reopen_original()
                if fallback is None or fallback.done():
                    pool.shutdown(wait=False)
                    status.set("Не удалось открыть «Оплати». Проверьте подключение и повторите загрузку.")
                    skip.state(["disabled"])
                    retry.pack(side="left")
                    close.pack(side="left", padx=8)
                    return
            window.after(100, poll)

        skip.configure(command=skip_update)
        status.set("Проверяю обновления…")
        window.after(100, poll)

    retry.configure(command=run)
    run()
    window.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
