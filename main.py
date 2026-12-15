"""Entry point for the public offline preview."""

from __future__ import annotations

import argparse
import faulthandler
import sys
import traceback
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="LINE 檔案自動備份離線預覽")
    parser.add_argument("--demo", action="store_true", help="開啟離線示範（預設模式）")
    parser.add_argument("--data-dir", help="覆寫示範設定與紀錄的上層資料夾")
    parser.add_argument("--self-test", action="store_true", help="執行預覽版的離線測試")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.exit(2, "請使用 Python 3.10 以上版本。\n")

    if args.self_test:
        import unittest

        test_dir = Path(__file__).resolve().parent / "tests"
        suite = unittest.defaultTestLoader.discover(str(test_dir))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)

    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        parser.exit(1, "請安裝包含 Tcl/Tk 的 Python，再開啟預覽版。\n")

    from linebackup.background_gui import BackupApp
    from linebackup.config import data_directory
    from linebackup.locking import InstanceLock

    base = Path(args.data_dir).expanduser().resolve() if args.data_dir else data_directory()
    data = base / "demo"
    data.mkdir(parents=True, exist_ok=True)
    try:
        lock = InstanceLock(data / ".instance.lock")
    except RuntimeError as exc:
        window = tk.Tk()
        window.withdraw()
        try:
            messagebox.showinfo("程式已開啟", str(exc))
        finally:
            window.destroy()
        return

    try:
        with (data / "崩潰診斷.log").open("a", encoding="utf-8") as faults:
            faulthandler.enable(file=faults, all_threads=True)
            try:
                window = BackupApp(data, demo=True)
                window.mainloop()
            except BaseException:
                traceback.print_exc(file=faults)
                raise
            finally:
                faulthandler.disable()
    finally:
        lock.close()


if __name__ == "__main__":
    main()
