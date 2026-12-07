import json
import sys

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
