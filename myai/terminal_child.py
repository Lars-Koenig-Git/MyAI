"""Started by ``myai.terminal`` as its own small program: makes the terminal on its input the controlling one of a new
session, then becomes the shell. Not in the server process, where running Python between fork and exec is unsafe."""

import fcntl
import os
import signal
import sys
import termios

if __name__ == '__main__':
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    # Ignored signals are inherited: SIGPIPE and SIGXFSZ from Python, the others when MyAI was started in the background
    # (nohup, „&“). Programs would then outlive the closed terminal, and Ctrl+C would do nothing.
    for usual in (signal.SIGPIPE, signal.SIGXFSZ, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        signal.signal(usual, signal.SIG_DFL)
    shell = sys.argv[1]
    os.execv(shell, ['-' + os.path.basename(shell)])  # the leading dash asks for a login shell
