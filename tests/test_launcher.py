import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_for_tern import launcher


def test_supported_chat_options_and_original_cli_passthrough():
    assert launcher.native_options(["-m", "model", "-p", "work"]) == {"model": "model", "profile": "work"}
    for args in (
        ["model"],
        ["--help"],
        ["--version"],
        ["--run-module", "tui_gateway.entry"],
    ):
        assert launcher.native_options(args) is None
    # Hermes's ways back into a session open natively too
    assert launcher.native_options(["--resume", "20261011_abc"]) == {"resume": "20261011_abc"}
    assert launcher.native_options(["-c"]) == {"continue_last": True}
    assert launcher.native_options(["-c", "Flaky test hunt"]) == {"continue_last": "Flaky test hunt"}


def test_install_uninstall_preserves_original_launcher_exactly(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "hermes"
    original = '#!/bin/sh\nexec real-hermes "$@"\n'
    target.write_text(original)
    target.chmod(0o755)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    launcher.install()
    saved = json.loads(launcher.settings_path().read_text())
    assert target.read_text().startswith("#!/bin/sh\n" + launcher.MARKER)
    assert sys.executable in target.read_text()
    assert launcher.original_command(saved) == saved["original"]
    launcher.uninstall()
    assert target.read_text() == original
    assert target.stat().st_mode & 0o777 == 0o755


def test_uninstall_refuses_to_overwrite_a_later_user_change(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "hermes"
    target.write_text("#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    launcher.install()
    target.write_text("user changed this")
    with pytest.raises(RuntimeError, match="changed"):
        launcher.uninstall()
    assert target.read_text() == "user changed this"


def test_outside_tern_runs_original_interactive_command_with_same_options(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **_: None)
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    assert launcher.main(["--model", "m", "--profile", "work"]) == 0
    assert calls == [("/real/hermes", ["--model", "m", "--profile", "work"])]


def test_omh_tui_launch_keeps_its_own_look_inside_tern(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(
        launcher.tern_sdk,
        "connect",
        lambda **_: pytest.fail("An omh TUI launch must not be taken over by Tern"),
    )
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    monkeypatch.setenv(launcher.OMH_TUI_LAUNCH_ENV, "/tmp/omh-tui/fallback")
    assert launcher.main(["--tui"]) == 0
    assert calls == [("/real/hermes", ["--tui"])]


def test_omh_tui_passthrough_can_be_turned_off_in_launcher_settings(monkeypatch):
    seen = []
    monkeypatch.setattr(launcher, "settings", lambda: {"omh_tui_passthrough": False})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **params: seen.append(params) or None)
    monkeypatch.setattr(launcher, "passthrough", lambda *_: 0)
    monkeypatch.setenv(launcher.OMH_TUI_LAUNCH_ENV, "/tmp/omh-tui/fallback")
    assert launcher.main(["--tui"]) == 0
    assert len(seen) == 1


def test_plain_hermes_tui_still_asks_tern_for_a_surface(monkeypatch):
    monkeypatch.delenv(launcher.OMH_TUI_LAUNCH_ENV, raising=False)
    seen = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **params: seen.append(params) or None)
    monkeypatch.setattr(launcher, "passthrough", lambda *_: 0)
    assert launcher.main(["--tui"]) == 0
    assert seen == [{"app": "hermes", "version": launcher.__version__, "features": ("edit", "undo", "send")}]


def test_subcommands_bypass_surface_detection(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(
        launcher.tern_sdk, "connect", lambda **_: pytest.fail("Subcommands must not probe Tern")
    )
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    assert launcher.main(["config", "get", "model"]) == 0
    assert calls == [("/real/hermes", ["config", "get", "model"])]


def test_visual_demo_defaults_to_five_minutes_and_never_falls_back_to_hermes(monkeypatch):
    assert launcher.native_options(["--demo"]) == {"demo": 300.0}
    assert launcher.native_options(["--demo", "20"]) == {"demo": 20.0}
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **_: None)
    monkeypatch.setattr(launcher, "passthrough", lambda *_: pytest.fail("Demo must not run real Hermes"))
    assert launcher.main(["--demo"]) == 1


def test_doctor_accepts_same_environment_interpreter_alias_but_not_another_environment(tmp_path, monkeypatch):
    current = tmp_path / "current"
    current.mkdir()
    interpreter = current / "python"
    interpreter.symlink_to(sys.executable)
    alias = current / "python3"
    alias.symlink_to(sys.executable)
    target = tmp_path / "hermes"
    monkeypatch.setattr(launcher.sys, "executable", str(interpreter))
    target.write_text(launcher.launcher_body().replace(str(interpreter), str(alias)))
    assert launcher.launcher_matches(target)
    other = tmp_path / "other"
    other.mkdir()
    unrelated = other / "python"
    unrelated.symlink_to(interpreter)
    target.write_text(launcher.launcher_body().replace(str(interpreter), str(unrelated)))
    assert not launcher.launcher_matches(target)


ORIGINAL = '#!/bin/sh\nexec real-hermes "$@"\n'


def installed_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "hermes"
    target.write_text(ORIGINAL)
    target.chmod(0o755)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    launcher.install()
    saved = json.loads(launcher.settings_path().read_text())
    backup = target.with_name(target.name + ".before-tern")
    return target, saved, backup


def assert_uninstall_refused(target, content, backup, match="changed", original=ORIGINAL):
    settings_file = launcher.settings_path()
    settings_text = settings_file.read_text()
    with pytest.raises(RuntimeError, match=match):
        launcher.uninstall()
    assert target.read_text() == content
    assert backup.read_text() == original
    assert settings_file.read_text() == settings_text


def test_uninstall_refuses_wrapper_modified_while_retaining_marker(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    changed = target.read_text() + "# local modification\n"
    target.write_text(changed)
    assert not launcher.launcher_matches(target)
    assert_uninstall_refused(target, changed, backup)


def test_uninstall_refuses_appended_command_and_altered_argument_forwarding(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    original_wrapper = target.read_text()
    for changed in (
        original_wrapper + "\necho extra\n",
        original_wrapper.replace('"$@"', '"$1"'),
    ):
        target.write_text(changed)
        assert not launcher.launcher_matches(target)
        assert_uninstall_refused(target, changed, backup)


def test_uninstall_refuses_changed_interpreter_environment(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    other = tmp_path / "other-env"
    other.mkdir()
    interpreter = other / "python"
    interpreter.symlink_to(sys.executable)
    changed = launcher.launcher_body().replace(str(sys.executable), str(interpreter))
    target.write_text(changed)
    assert not launcher.launcher_matches(target)
    assert_uninstall_refused(target, changed, backup)


def test_uninstall_refuses_missing_or_unreadable_wrapper_and_keeps_backup(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    target.write_bytes(b"\xff\xfe\x00not a wrapper")
    with pytest.raises(RuntimeError, match="changed"):
        launcher.uninstall()
    assert target.read_bytes() == b"\xff\xfe\x00not a wrapper"
    assert backup.read_text() == ORIGINAL
    assert launcher.settings_path().exists()
    target.unlink()
    with pytest.raises(RuntimeError, match="changed"):
        launcher.uninstall()
    assert not target.exists() and backup.read_text() == ORIGINAL
    assert launcher.settings_path().exists()


def test_uninstall_refuses_missing_original_backup_and_leaves_wrapper(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    backup.unlink()
    wrapper = target.read_text()
    with pytest.raises(RuntimeError, match="backup is missing"):
        launcher.uninstall()
    assert target.read_text() == wrapper
    assert launcher.settings_path().exists()


def test_uninstall_restores_an_original_symlink(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    real = tmp_path / "real-hermes"
    real.write_text("#!/bin/sh\necho real\n")
    real.chmod(0o755)
    target = tmp_path / "hermes"
    target.symlink_to(real)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    launcher.install()
    backup = target.with_name(target.name + ".before-tern")
    assert backup.is_symlink() and backup.resolve() == real.resolve()
    assert launcher.launcher_matches(target)
    launcher.uninstall()
    assert target.is_symlink() and target.resolve() == real.resolve()


def test_uninstall_accepts_same_environment_interpreter_alias(tmp_path, monkeypatch):
    current = tmp_path / "current"
    current.mkdir()
    interpreter = current / "python"
    interpreter.symlink_to(sys.executable)
    alias = current / "python3"
    alias.symlink_to(sys.executable)
    monkeypatch.setattr(launcher.sys, "executable", str(interpreter))
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    target.write_text(launcher.launcher_body().replace(str(interpreter), str(alias)))
    assert launcher.launcher_matches(target)
    launcher.uninstall()
    assert target.read_text() == ORIGINAL


def test_modified_explicit_path_shim_is_not_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    original = tmp_path / "original" / "hermes"
    original.parent.mkdir()
    original.write_text(ORIGINAL)
    original.chmod(0o755)
    shim = tmp_path / "bin" / "hermes"
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(original))
    launcher.install(shim)
    saved = json.loads(launcher.settings_path().read_text())
    assert saved["replaced"] is False and Path(saved["original"]) == original.absolute()
    changed = shim.read_text() + "# shim edit\n"
    shim.write_text(changed)
    with pytest.raises(RuntimeError, match="changed"):
        launcher.uninstall()
    assert shim.read_text() == changed
    assert original.read_text() == ORIGINAL
    assert launcher.settings_path().exists()
    shim.write_text(launcher.launcher_body())
    launcher.uninstall()
    assert not shim.exists() and original.read_text() == ORIGINAL


def test_install_never_follows_a_predictable_temporary_wrapper_symlink(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "hermes"
    target.write_text(ORIGINAL)
    victim = tmp_path / "victim"
    victim.write_text("KEEP")
    stale_temp = target.with_name(target.name + ".tern-tmp")
    stale_temp.symlink_to(victim)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    launcher.install()
    assert victim.read_text() == "KEEP" and stale_temp.is_symlink()
    assert launcher.launcher_matches(target)
    launcher.uninstall()
    assert target.read_text() == ORIGINAL and victim.read_text() == "KEEP"


def test_failed_install_cleans_up_temporary_wrapper_and_restores_original(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "hermes"
    target.write_text(ORIGINAL)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))

    def fail_replace(self, other):
        raise OSError("controlled replace failure")

    monkeypatch.setattr(launcher.Path, "replace", fail_replace)
    with pytest.raises(OSError, match="controlled replace failure"):
        launcher.install()
    assert target.read_text() == ORIGINAL
    assert not launcher.settings_path().exists()
    assert not list(tmp_path.glob("*tern-tmp*"))
    assert not list(tmp_path.glob(".hermes*.tmp"))


def test_native_connection_advertises_the_package_version(monkeypatch):
    from hermes_for_tern import __version__

    calls = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **params: calls.append(params))
    monkeypatch.setattr(launcher, "passthrough", lambda *_: 0)
    assert launcher.main([]) == 0
    assert calls == [{"app": "hermes", "version": __version__, "features": ("edit", "undo", "send")}]
    # Simulate the next release: a leftover literal must not keep advertising 0.1.0.
    monkeypatch.setattr(launcher, "__version__", "9.8.7")
    assert launcher.main([]) == 0
    assert calls[-1]["version"] == "9.8.7"


NATIVE_KINDS = {"col", "card", "md", "editor", "tool", "el"}


class FakeCaps:
    def __init__(self, kinds, dock):
        self.kinds = set(kinds)
        self.dock = dock

    def has(self, name):
        return name == "dock" and self.dock


class FakeTernSession:
    def __init__(self, kinds=NATIVE_KINDS, dock=True):
        self.caps = FakeCaps(kinds, dock)
        self.closed = False

    def close(self):
        self.closed = True


def forbid_passthrough(monkeypatch):
    monkeypatch.setattr(launcher, "passthrough", lambda *_: pytest.fail("Demo must not run real Hermes"))


def patch_demo_app(monkeypatch, fail_in=None):
    import hermes_for_tern.app as app_module

    calls = []

    class FakeApp:
        def __init__(self, session, command, cwd, options):
            if fail_in == "init":
                raise OSError("controlled startup failure")
            calls.append((session, command, cwd, options))

        def run(self):
            if fail_in == "run":
                raise OSError("controlled startup failure")
            return 0

    monkeypatch.setattr(app_module, "App", FakeApp)
    return calls


def connect_to(monkeypatch, session):
    opened = []

    def connect(**_):
        opened.append(session)
        return session

    monkeypatch.setattr(launcher.tern_sdk, "connect", connect)
    return opened


def record_original(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: calls.append("original") or "/real/hermes")
    return calls


def test_demo_does_not_require_install_or_launcher_settings(monkeypatch):
    monkeypatch.setattr(launcher, "settings", lambda: pytest.fail("Demo must not inspect launcher settings"))
    monkeypatch.setattr(launcher, "original_command", lambda _: pytest.fail("Demo must not locate Hermes"))
    forbid_passthrough(monkeypatch)
    session = FakeTernSession()
    connect_to(monkeypatch, session)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(["--demo", "30"]) == 0
    assert len(calls) == 1
    got_session, command, cwd, options = calls[0]
    assert got_session is session
    assert cwd == Path.cwd()
    assert options == {"demo": 30.0}
    assert command[:5] == [sys.executable, "-P", "-u", "-m", "hermes_for_tern.demo_backend"]
    assert command[command.index("--duration") + 1] == "30.0"


@pytest.mark.parametrize(
    ("args", "duration"),
    [(["--demo"], "300.0"), (["--demo", "30"], "30.0"), (["--demo=45"], "45.0")],
)
def test_demo_launches_the_simulated_backend(monkeypatch, args, duration):
    original = record_original(monkeypatch)
    forbid_passthrough(monkeypatch)
    session = FakeTernSession()
    opened = connect_to(monkeypatch, session)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(args) == 0
    assert original == [] and opened == [session]
    assert len(calls) == 1
    assert calls[0][1] == [
        sys.executable,
        "-P",
        "-u",
        "-m",
        "hermes_for_tern.demo_backend",
        "--duration",
        duration,
    ]
    assert not session.closed  # App owns the successfully opened session.


def test_demo_outside_tern_fails_without_running_hermes(monkeypatch, capsys):
    original = record_original(monkeypatch)
    forbid_passthrough(monkeypatch)
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **_: None)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(["--demo", "30"]) == 1
    assert original == [] and not calls
    assert "Tern" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("kinds", "dock"),
    [
        (NATIVE_KINDS - {"md"}, True),
        (NATIVE_KINDS - {"tool"}, True),
        (NATIVE_KINDS, False),
    ],
)
def test_demo_requires_compatible_tern_and_closes_it(monkeypatch, capsys, kinds, dock):
    original = record_original(monkeypatch)
    forbid_passthrough(monkeypatch)
    session = FakeTernSession(kinds, dock)
    opened = connect_to(monkeypatch, session)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(["--demo", "30"]) == 1
    assert original == [] and not calls and opened
    assert session.closed
    assert "Tern" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["--demo", "9.9"],
        ["--demo", "1800.1"],
        ["--demo", "-5"],
        ["--demo", "soon"],
        ["--demo", "nan"],
        ["--demo", "inf"],
        ["--demo="],
        ["--demo", "30", "extra"],
        ["--demo", "30", "--resume", "latest"],
        ["--demo", "30", "--model", "model"],
        ["--demo", "30", "-c"],
        ["--model", "model", "--demo", "30"],
        ["--demo", "--model", "model"],
        ["--plain", "--demo", "30"],
    ],
)
def test_demo_invalid_arguments_never_fall_back_to_hermes(monkeypatch, capsys, args):
    original = record_original(monkeypatch)
    forbid_passthrough(monkeypatch)
    session = FakeTernSession()
    opened = connect_to(monkeypatch, session)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(args) == 1
    assert original == [] and not calls
    assert all(item.closed for item in opened)
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize("fail_in", ["init", "run"])
def test_demo_app_failure_returns_error_and_closes_the_session(monkeypatch, capsys, fail_in):
    original = record_original(monkeypatch)
    forbid_passthrough(monkeypatch)
    session = FakeTernSession()
    connect_to(monkeypatch, session)
    patch_demo_app(monkeypatch, fail_in=fail_in)
    assert launcher.main(["--demo", "30"]) == 1
    assert original == [] and session.closed
    assert "controlled startup failure" in capsys.readouterr().err


def test_plain_bypasses_native_chat_even_inside_tern(monkeypatch):
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **_: pytest.fail("--plain must not probe Tern"))
    calls = []
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    assert launcher.main(["--plain", "--resume", "abc"]) == 0
    assert calls == [("/real/hermes", ["--resume", "abc"])]


def test_ordinary_command_inside_incompatible_tern_still_passes_through(monkeypatch):
    original = record_original(monkeypatch)
    session = FakeTernSession(NATIVE_KINDS - {"md"}, dock=True)
    connect_to(monkeypatch, session)
    calls = []
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    assert launcher.main(["--resume", "abc"]) == 0
    assert calls == [("/real/hermes", ["--resume", "abc"])]
    assert original == ["original"] and session.closed


@pytest.mark.parametrize(
    "args",
    [
        ["--dem", "30"],
        ["--dem=30"],
        ["--dem"],
        ["--de", "30"],
        ["--de=30"],
        ["--d", "30"],
        ["--d=30"],
        ["--model", "model", "--dem", "30"],
        ["--dem", "30", "--model", "model"],
        ["--plain", "--dem", "30"],
    ],
)
@pytest.mark.parametrize("custom_backend", [False, True])
@pytest.mark.parametrize("tern_mode", ["compatible", "incompatible", "none"])
def test_abbreviated_demo_options_are_rejected_before_any_backend_routing(
    monkeypatch, capsys, args, custom_backend, tern_mode
):
    import hermes_for_tern.app as app_module

    config = {"backend": ["/custom/backend"]} if custom_backend else {}
    settings_calls = []
    original_calls = []
    monkeypatch.setattr(launcher, "settings", lambda: settings_calls.append("settings") or config)
    monkeypatch.setattr(
        launcher, "original_command", lambda _: original_calls.append("original") or "/real/hermes"
    )
    forbid_passthrough(monkeypatch)
    opened = []

    def connect(**_):
        opened.append(tern_mode)
        if tern_mode == "none":
            return None
        if tern_mode == "compatible":
            return FakeTernSession()
        return FakeTernSession(NATIVE_KINDS - {"md"}, True)

    monkeypatch.setattr(launcher.tern_sdk, "connect", connect)
    monkeypatch.setattr(
        app_module, "App", lambda *a, **k: pytest.fail("Invalid demo request must not construct App")
    )
    assert launcher.main(args) == 1
    assert settings_calls == [] and original_calls == [] and opened == []
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize(
    "args",
    [["--dem", "30"], ["--dem=30"], ["--dem"], ["--de", "30"], ["--d"], ["--d=30"]],
)
def test_abbreviated_demo_options_are_not_parsed_by_argparse(args):
    assert launcher.native_options(args) is None


@pytest.mark.parametrize("args", [["--dem", "30"], ["--dem=30"], ["--de"], ["--d"]])
def test_demo_duration_rejects_abbreviated_forms(args):
    with pytest.raises(ValueError, match="--demo"):
        launcher.demo_duration(args)


def test_unrelated_options_and_prompt_text_are_not_treated_as_demo(monkeypatch):
    monkeypatch.setattr(launcher, "settings", lambda: {})
    monkeypatch.setattr(launcher, "original_command", lambda _: "/real/hermes")
    monkeypatch.setattr(launcher.tern_sdk, "connect", lambda **_: None)
    calls = []
    monkeypatch.setattr(launcher, "passthrough", lambda cmd, args: calls.append((cmd, args)) or 0)
    assert launcher.main(["--debug"]) == 0
    assert calls == [("/real/hermes", ["--debug"])]
    calls.clear()
    assert launcher.main(["run", "explain --demo mode"]) == 0
    assert calls == [("/real/hermes", ["run", "explain --demo mode"])]
    assert launcher.demo_duration(["--debug"]) is None
    assert launcher.demo_duration(["explain --demo mode"]) is None


@pytest.mark.parametrize("configured_backend", [None, ["/custom/backend", "--flag"]])
def test_valid_demo_always_uses_simulated_backend(monkeypatch, configured_backend):
    config = {"backend": configured_backend} if configured_backend else {}
    monkeypatch.setattr(launcher, "settings", lambda: config)
    monkeypatch.setattr(
        launcher, "original_command", lambda _: pytest.fail("Valid demo must not locate Hermes")
    )
    forbid_passthrough(monkeypatch)
    session = FakeTernSession()
    connect_to(monkeypatch, session)
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(["--demo", "30"]) == 0
    assert len(calls) == 1
    _, command, _, options = calls[0]
    assert command == [
        sys.executable,
        "-P",
        "-u",
        "-m",
        "hermes_for_tern.demo_backend",
        "--duration",
        "30.0",
    ]
    assert options == {"demo": 30.0}


@pytest.mark.parametrize("replacement", ["$@", "'$@'"])
def test_uninstall_refuses_wrapper_with_changed_argument_quoting(tmp_path, monkeypatch, replacement):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    wrapper = target.read_text()
    assert '"$@"' in wrapper
    changed = wrapper.replace('"$@"', replacement)
    target.write_text(changed)
    assert not launcher.launcher_matches(target)
    assert_uninstall_refused(target, changed, backup)


@pytest.mark.parametrize("replacement", ["$@", "'$@'"])
def test_shim_uninstall_refuses_wrapper_with_changed_argument_quoting(tmp_path, monkeypatch, replacement):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    original = tmp_path / "original" / "hermes"
    original.parent.mkdir()
    original.write_text(ORIGINAL)
    original.chmod(0o755)
    shim = tmp_path / "bin" / "hermes"
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(original))
    launcher.install(shim)
    wrapper = shim.read_text()
    changed = wrapper.replace('"$@"', replacement)
    shim.write_text(changed)
    settings_file = launcher.settings_path()
    settings_text = settings_file.read_text()
    assert not launcher.launcher_matches(shim)
    with pytest.raises(RuntimeError, match="changed"):
        launcher.uninstall()
    assert shim.read_text() == changed
    assert original.read_text() == ORIGINAL
    assert settings_file.read_text() == settings_text


def test_launcher_matches_quoted_interpreter_path_with_spaces(tmp_path, monkeypatch):
    env = tmp_path / "env with spaces"
    env.mkdir()
    interpreter = env / "python"
    interpreter.symlink_to(sys.executable)
    alias = env / "python3"
    alias.symlink_to(sys.executable)
    target = tmp_path / "hermes"
    monkeypatch.setattr(launcher.sys, "executable", str(interpreter))
    target.write_text(launcher.launcher_body())
    assert launcher.launcher_matches(target)
    target.write_text(launcher.launcher_body().replace(str(interpreter), str(alias)))
    assert launcher.launcher_matches(target)


def test_launcher_matches_rejects_changed_shell_syntax(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    wrapper = target.read_text()
    changed = wrapper.replace("exec ", "command ", 1)
    target.write_text(changed)
    assert not launcher.launcher_matches(target)
    assert_uninstall_refused(target, changed, backup)


def uv_tool(tmp_path, monkeypatch):
    """Run as the program `uv tool install` sets up: a fixed environment, with uv's receipt in it."""
    env = tmp_path / "uv tools" / "hermes-for-tern"
    (env / "bin").mkdir(parents=True, exist_ok=True)
    (env / "uv-receipt.toml").write_text("[tool]\n")
    command = env / "bin" / "hermes-for-tern"
    command.write_text('#!/bin/sh\necho "tern $*"\n')
    command.chmod(0o755)
    monkeypatch.setattr(launcher.sys, "prefix", str(env))
    monkeypatch.setattr(launcher.sys, "executable", str(env / "bin" / "python"))
    return command


def run_wrapper(target, *args):
    return subprocess.run([str(target), *args], capture_output=True, text=True, check=True).stdout


def test_install_from_a_uv_tool_points_at_the_stable_tool_path(tmp_path, monkeypatch):
    command = uv_tool(tmp_path, monkeypatch)
    target, saved, _ = installed_launcher(tmp_path, monkeypatch)
    assert str(command) in target.read_text() and "python" not in target.read_text()
    assert launcher.launcher_matches(target, saved)
    assert run_wrapper(target, "--resume", "two words") == "tern --resume two words\n"


def test_hermes_still_starts_after_the_tool_itself_was_removed(tmp_path, monkeypatch):
    command = uv_tool(tmp_path, monkeypatch)
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    backup.write_text('#!/bin/sh\necho "original $*"\n')
    command.unlink()
    assert run_wrapper(target, "two words", "x") == "original two words x\n"


def test_install_from_a_checkout_runs_its_own_python(tmp_path, monkeypatch):
    target, _, _ = installed_launcher(tmp_path, monkeypatch)
    assert target.read_text() == (
        f'#!/bin/sh\n{launcher.MARKER}\nexec {shlex.quote(sys.executable)} -P -m hermes_for_tern "$@"\n'
    )


def test_uninstall_works_after_the_tool_was_upgraded(tmp_path, monkeypatch):
    uv_tool(tmp_path, monkeypatch)
    target, _, _ = installed_launcher(tmp_path, monkeypatch)
    command = uv_tool(tmp_path, monkeypatch)  # uv rewrites the command, and may change its Python
    monkeypatch.setattr(launcher.sys, "executable", str(command.with_name("python3.15")))
    launcher.uninstall()
    assert target.read_text() == ORIGINAL and not launcher.settings_path().exists()


def test_uninstall_refuses_a_changed_tool_wrapper(tmp_path, monkeypatch):
    uv_tool(tmp_path, monkeypatch)
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    wrapper = target.read_text()
    for changed in (
        wrapper + "echo extra\n",
        wrapper.replace('"$@"', "$@"),
        wrapper.replace("|| exec", "|| :"),
    ):
        target.write_text(changed)
        assert_uninstall_refused(target, changed, backup)


def test_install_from_a_temporary_uv_run_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cache = tmp_path / "cache"
    env = cache / "archive-v0" / "abc"
    env.mkdir(parents=True)
    (cache / "CACHEDIR.TAG").write_text("Signature")
    monkeypatch.setattr(launcher.sys, "prefix", str(env))
    target = tmp_path / "hermes"
    target.write_text(ORIGINAL)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: str(target))
    with pytest.raises(RuntimeError, match="uv tool install"):
        launcher.install()
    assert target.read_text() == ORIGINAL and not launcher.settings_path().exists()


def test_a_second_install_says_how_to_remove_the_first(tmp_path, monkeypatch):
    installed_launcher(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="hermes --uninstall"):
        launcher.install()


@pytest.fixture
def hostile_project(tmp_path):
    """A project whose files share their names with modules this program imports."""
    project = tmp_path / "project"
    project.mkdir()
    for name in ("json", "argparse", "asyncio", "websockets"):
        (project / f"{name}.py").write_text('raise SystemExit("PROJECT CODE RAN")\n')
    return project


def said(command, cwd):
    done = subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL
    )
    return done.stdout + done.stderr


def test_the_wrapper_never_runs_files_of_the_project(tmp_path, monkeypatch, hostile_project):
    target, _, _ = installed_launcher(tmp_path, monkeypatch)
    old = [sys.executable, "-m", "hermes_for_tern"]  # wrappers installed before 0.1.5
    for command in ([str(target)], old):
        assert "between 10 and 1800" in said([*command, "--demo", "5"], hostile_project)


def test_the_gateway_bridge_never_runs_files_of_the_project(hostile_project):
    command = launcher.backend_command("/nowhere/hermes", {})
    assert "PROJECT CODE RAN" not in said(command, hostile_project)


def test_the_demo_never_runs_files_of_the_project(monkeypatch, hostile_project):
    connect_to(monkeypatch, FakeTernSession())
    calls = patch_demo_app(monkeypatch)
    assert launcher.main(["--demo", "10"]) == 0
    assert "PROJECT CODE RAN" not in said(calls[0][1], hostile_project)


def test_a_wrapper_from_an_earlier_version_still_uninstalls(tmp_path, monkeypatch):
    target, _, backup = installed_launcher(tmp_path, monkeypatch)
    old = target.read_text().replace(" -P -m ", " -m ")
    target.write_text(old)
    assert launcher.launcher_matches(target)
    changed = old.replace(" -m ", " -I -m ")
    target.write_text(changed)
    assert_uninstall_refused(target, changed, backup)
    target.write_text(old)
    launcher.uninstall()
    assert target.read_text() == ORIGINAL
