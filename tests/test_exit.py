"""The program must start, run and shut down cleanly."""
import os
import signal
import subprocess
import sys
import time

import pytest


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such signals")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_clean_exit(sig):
    p = subprocess.Popen([sys.executable, "-X", "faulthandler", "-m", "ft710panel", "--demo"], stderr=subprocess.PIPE,
                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    time.sleep(2.5)
    assert p.poll() is None
    p.send_signal(sig)
    err = p.communicate(timeout=8)[1].decode()
    assert (p.returncode, err) == (0, "")


def test_closing_the_window_ends_the_program():
    code = ("import sys; from PySide6.QtCore import QTimer; from ft710panel import __main__ as m, panel\n"
            "show = panel.Panel.showEvent\n"
            "def ev(self, e):\n    show(self, e); QTimer.singleShot(1500, self.close)\n"
            "panel.Panel.showEvent = ev; sys.argv = ['x', '--demo']; m.main()")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=15,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert (p.returncode, p.stderr) == (0, b"")
