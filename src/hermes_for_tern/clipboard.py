"""Put text on the clipboard with the system's own tool: Tern has no call for it."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

LIMIT = 2.0  # seconds before a stuck tool is given up on


def commands() -> list[list[str]]:
    if sys.platform == "darwin":
        wanted = [(True, ["pbcopy"])]
    else:
        wanted = [
            (bool(os.environ.get("WAYLAND_DISPLAY")), ["wl-copy"]),
            (bool(os.environ.get("DISPLAY")), ["xclip", "-selection", "clipboard"]),
        ]
    return [command for usable, command in wanted if usable and shutil.which(command[0])]


def copy_text(text: str) -> bool:
    """False when nothing could take it. Over SSH the tools would fill the remote machine's clipboard."""
    if any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT")):
        return False
    # pbcopy reads its input in the locale's encoding.
    env = {**os.environ, "LC_ALL": "en_US.UTF-8"} if sys.platform == "darwin" else None
    for command in commands():
        try:
            done = subprocess.run(
                command,
                input=text.encode("utf-8", "replace"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=LIMIT,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0:
            return True
    return False
