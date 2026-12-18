"""A user-triggered OS directory chooser for the desktop loopback workbench."""
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock

_dialog = Lock()


def pick_folder():
    if not _dialog.acquire(blocking=False):
        raise ValueError("系统选择窗口已经打开，请先完成选择或取消。")
    try:
        # Tk owns its event loop in a separate process, never in an ASGI worker thread.
        result = subprocess.run([sys.executable, "-I", "-S", str(Path(__file__).resolve())],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise ValueError("系统窗口不可用，请直接粘贴文件夹的完整路径。")
        value = result.stdout.decode("utf-8")
        return str(Path(value)) if value else ""
    except subprocess.TimeoutExpired:
        raise ValueError("选择窗口已超时，原路径已保留。请重新选择。") from None
    except (OSError, UnicodeError):
        raise ValueError("未能打开系统窗口，请直接粘贴路径。") from None
    finally:
        _dialog.release()


if __name__ == "__main__":
    from tkinter import Tk, filedialog

    window = Tk()
    window.withdraw()
    try:
        window.attributes("-topmost", True)
        directory = filedialog.askdirectory(parent=window, title="选择要追踪的项目文件夹", mustexist=True)
        if directory:
            sys.stdout.buffer.write(os.fsdecode(directory).encode("utf-8"))
    finally:
        window.destroy()
