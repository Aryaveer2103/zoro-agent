"""The console-handler guard for the speech engines (D38). Imports nothing but the standard library.

An Intel Fortran runtime that loads with the engines installs a console handler that aborts the
process on Ctrl+C or Ctrl+Break ("forrtl: error (200)"), so the shell's own clean shutdown would
never run. The runtime reads this variable when its DLL loads, so every entry point that can
import an engine calls the function before its first third-party import."""

import os


def disable_console_ctrl_handler() -> None:
    os.environ["FOR_DISABLE_CONSOLE_CTRL_HANDLER"] = "1"
