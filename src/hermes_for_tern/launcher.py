"""Reversible launcher: native surfaces for interactive chat, original Hermes elsewhere."""

from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import tern_sdk

from . import __version__

MARKER = "# hermes-for-tern managed launcher"
# Python's `-m` looks for modules in the current folder first: a project's own json.py would run as ours.
# A flag rather than PYTHONSAFEPATH, which Hermes and its tools would inherit.
SAFE_PATH = "-P"
# Set by `omh` for its own TUI (omh/tui/launch.py, FALLBACK_SENTINEL_ENV), which starts `hermes --tui`
# in the terminal the person is in. Tern must not take that over: omh's TUI keeps its own look.
OMH_TUI_LAUNCH_ENV = "OMH_TUI_FALLBACK_SENTINEL"


def settings_path() -> Path:
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
        / "hermes-for-tern"
        / "launcher.json"
    )


def settings() -> dict:
    path = settings_path()
    config = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(config, dict):
        raise ValueError(
            "Launcher settings must be a JSON object. Restore launcher.json or reinstall the wrapper."
        )
    return config


def original_command(config: dict) -> str:
    if config.get("original"):
        path = Path(config["original"])
        if path.is_file():
            return str(path)
        raise RuntimeError(f"Original Hermes launcher is missing: {path}")
    found = shutil.which("hermes")
    if not found:
        raise RuntimeError("Install and configure Hermes Agent first; no hermes command was found.")
    path = Path(found)
    if path.is_file() and not path.is_symlink():
        try:
            if MARKER in path.read_text():
                raise RuntimeError("Managed launcher found without its settings. Restore its saved backup.")
        except UnicodeDecodeError:
            pass
    return found


def backend_command(original: str, config: dict) -> list[str]:
    if config.get("backend"):
        return list(config["backend"])
    # Hermes's managed launcher bootstraps the correct interpreter and dependencies.
    # Conventional virtualenv installations can use an explicit --backend command.
    return [sys.executable, SAFE_PATH, "-u", "-m", "hermes_for_tern.gateway_bridge", original]


def launcher_body(interpreter: str | None = None, flags: str = f"{SAFE_PATH} ") -> str:
    return (
        "#!/bin/sh\n"
        + MARKER
        + "\nexec "
        + shlex.quote(interpreter or sys.executable)
        + f' {flags}-m hermes_for_tern "$@"\n'
    )


def tool_command() -> str | None:
    """This program's own command when `uv tool install` set it up. Its folder stays the same across
    `uv tool upgrade`, even when the Python inside it changes."""
    prefix = Path(sys.prefix)
    command = prefix / "bin" / "hermes-for-tern"
    return str(command) if (prefix / "uv-receipt.toml").is_file() and command.is_file() else None


def tool_body(command: str, original: str) -> str:
    """`uv tool uninstall` knows nothing of this wrapper, so it starts plain Hermes once the tool is gone."""
    tool, hermes = shlex.quote(command), shlex.quote(original)
    return f'#!/bin/sh\n{MARKER}\n[ -x {tool} ] || exec {hermes} "$@"\nexec {tool} "$@"\n'


def temporary() -> bool:
    """`uvx` runs from uv's cache, which any cleanup may empty. A checkout's own .venv carries the same
    tag, so only the folders above the environment count."""
    return any((parent / "CACHEDIR.TAG").is_file() for parent in Path(sys.prefix).parents)


def launcher_matches(path: Path, config: dict | None = None) -> bool:
    """Accept same-environment interpreter aliases, while requiring the exact wrapper shell text."""
    try:
        content = path.read_text()
        tool, original = tool_command(), (config or {}).get("original")
        if tool and original and content == tool_body(tool, original):
            return True
        lines = content.splitlines()
        if len(lines) != 3 or lines[:2] != ["#!/bin/sh", MARKER]:
            return False
        command = shlex.split(lines[2])
        # Wrappers installed by 0.1.4 and earlier have no flag.
        flags = f"{SAFE_PATH} " if SAFE_PATH in command else ""
        if command[:1] != ["exec"] or command[2:] != [*flags.split(), "-m", "hermes_for_tern", "$@"]:
            return False
        interpreter = command[1]
        if Path(interpreter).absolute().parent != Path(sys.executable).absolute().parent:
            return False
        if not Path(interpreter).samefile(sys.executable):
            return False
        # Rebuild from the validated interpreter spelling and compare verbatim: shlex.split
        # cannot distinguish "$@", unquoted $@ and the literal '$@'.
        return content == launcher_body(interpreter, flags)
    except (OSError, ValueError):
        return False


def install(target: Path | None = None, backend: list[str] | None = None) -> None:
    config = settings()
    if config:
        raise RuntimeError("A launcher is already installed. Run `hermes --uninstall`, then install again.")
    if temporary():
        raise RuntimeError(
            "This is a temporary copy that uv may delete. Use `uv tool install` first, as the README shows."
        )
    original = Path(shutil.which("hermes") or "")
    if not original.is_file():
        raise RuntimeError("Install Hermes Agent first.")
    target = (target or original).absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.with_name(target.name + ".before-tern")
    if backup.exists() or backup.is_symlink():
        raise RuntimeError(f"Refusing to overwrite an existing backup: {backup}")
    # Only replace the discovered launcher itself, or create a new explicitly selected PATH shim.
    if target.exists() and target != original.absolute():
        raise RuntimeError(f"Refusing to replace an unrelated file: {target}")
    replacing = target == original.absolute()
    fallback = str(backup if replacing else original.absolute())
    tool = tool_command()
    body = tool_body(tool, fallback) if tool else launcher_body()
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if replacing:
        target.rename(backup)  # preserves an original symlink rather than copying its target
    temp: Path | None = None
    try:
        path.write_text(
            json.dumps(
                {"target": str(target), "original": fallback, "replaced": replacing, "backend": backend},
                indent=2,
            )
            + "\n"
        )
        # Exclusive unpredictable name: never follow a predictable leftover temp path.
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        temp = Path(name)
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
        temp.chmod(0o755)
        temp.replace(target)
    except Exception:
        if temp is not None:
            temp.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        if replacing and backup.exists():
            backup.rename(target)
        raise
    print(f"Installed: {target}\nOriginal Hermes: {fallback}\nRun hermes inside Tern.")


def uninstall() -> None:
    config = settings()
    if not config:
        raise RuntimeError("No managed launcher is installed.")
    target = Path(config["target"])
    if not launcher_matches(target, config):
        raise RuntimeError(
            "The launcher has changed since installation, or another copy of this program installed it; "
            "refusing to overwrite it. `hermes --uninstall` uses the copy that installed it."
        )
    original = Path(config["original"])
    if config["replaced"] and not original.exists():
        raise RuntimeError("Original launcher backup is missing; leaving the managed launcher in place.")
    if config["replaced"]:
        original.replace(target)
    else:
        target.unlink()
    settings_path().unlink()
    print("Restored the original hermes command.")


def passthrough(command: str, args: list[str]) -> int:
    os.execv(command, [command, *args])
    return 0


def _abbreviates_demo(arg: str) -> bool:
    if not arg.startswith("--"):
        return False
    name = arg.split("=", 1)[0]
    return len(name) > 2 and name != "--demo" and "--demo".startswith(name)


def demo_duration(args: list[str]) -> float | None:
    """Parse an explicit --demo request and reject abbreviations that could reach Hermes."""
    index = None
    for i, arg in enumerate(args):
        if arg == "--demo" or arg.startswith("--demo="):
            index = i
            break
        if _abbreviates_demo(arg):
            raise ValueError("The visual demo only accepts --demo, optionally followed by its duration.")
    if index is None:
        return None
    if index != 0 or len(args) > 2:
        raise ValueError("The visual demo only accepts --demo, optionally followed by its duration.")
    option = args[0]
    if option == "--demo":
        raw = "300" if len(args) == 1 else args[1]
    elif len(args) == 1:
        raw = option.split("=", 1)[1]
    else:
        raise ValueError("The visual demo only accepts --demo, optionally followed by its duration.")
    try:
        duration = float(raw)
    except ValueError:
        raise ValueError("Demo duration must be a number of seconds between 10 and 1800.") from None
    if not math.isfinite(duration) or not 10 <= duration <= 1800:
        raise ValueError("Demo duration must be between 10 and 1800 seconds.")
    return duration


def run_demo(duration: float) -> int:
    session = tern_sdk.connect(app="hermes", version=__version__, features=("edit", "undo", "send"))
    if session is None:
        raise RuntimeError("The visual demo needs Tern. Run hermes --demo inside Tern.")
    required = {"col", "card", "md", "editor", "tool", "el"}
    if not required.issubset(session.caps.kinds) or not session.caps.has("dock"):
        session.close()
        raise RuntimeError(
            "The visual demo needs a compatible Tern pane with columns, cards, Markdown, editor, tool rows and a dock."
        )
    from .app import App

    command = [
        sys.executable,
        SAFE_PATH,
        "-u",
        "-m",
        "hermes_for_tern.demo_backend",
        "--duration",
        str(duration),
    ]
    try:
        return App(session, command, Path.cwd(), {"demo": duration}).run()
    except BaseException:
        session.close()
        raise


def native_options(args: list[str]) -> dict | None:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--model", "-m")
    parser.add_argument("--provider")
    parser.add_argument("--profile", "-p")
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--demo", nargs="?", const=300.0, type=float)
    # Hermes's own ways back into a session: `--resume <id|title|latest>`, and `-c [title]`.
    parser.add_argument("--resume", "-r")
    parser.add_argument("--continue", "-c", dest="continue_last", nargs="?", const=True)
    try:
        parsed, unknown = parser.parse_known_args(args)
    except SystemExit:
        return None
    if unknown:
        return None
    return {key: value for key, value in vars(parsed).items() if value is not None and key != "tui"}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] == "--install":
            parser = argparse.ArgumentParser(description="Install a reversible hermes launcher")
            parser.add_argument("--install", action="store_true")
            parser.add_argument("--target", type=Path)
            parser.add_argument("--backend", help="Explicit backend command for conventional Hermes installs")
            parsed = parser.parse_args(args)
            install(parsed.target, shlex.split(parsed.backend) if parsed.backend else None)
            return 0
        if args == ["--uninstall"]:
            uninstall()
            return 0
        if args == ["--doctor"]:
            from .diagnostics import diagnose

            lines = diagnose(Path.cwd())
            print("\n".join(lines))
            return 1 if any(line.startswith("FAIL") for line in lines) else 0
        duration = demo_duration(args)
        if duration is not None:
            return run_demo(duration)
        config = settings()
        original = original_command(config)
        if args and args[0] == "--plain":
            return passthrough(original, args[1:])
        if OMH_TUI_LAUNCH_ENV in os.environ and config.get("omh_tui_passthrough", True):
            return passthrough(original, args)
        options = native_options(args)
        if options is not None and "demo" in options:
            # Defense in depth: demo mode must only ever come from the validated route above.
            raise ValueError("Demo requests must be routed before selecting a backend.")
        if options is None:
            return passthrough(original, args)
        session = tern_sdk.connect(app="hermes", version=__version__, features=("edit", "undo", "send"))
        if session is None:
            return passthrough(original, args)
        required = {"col", "card", "md", "editor", "tool", "el"}
        if not required.issubset(session.caps.kinds) or not session.caps.has("dock"):
            session.close()
            return passthrough(original, args)
        from .app import App

        command = backend_command(original, config)
        return App(session, command, Path.cwd(), options).run()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Hermes for Tern: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
