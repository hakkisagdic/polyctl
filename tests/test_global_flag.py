"""Top-level `-g`/`--global` flag and closed-list scope guard (GLOBAL-FLAG-1)."""
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, settings as S

GOLDEN_COMMANDS = (
    "a2a",
    "a2a-mcp",
    "adapters",
    "agent-hook",
    "agents",
    "alarms",
    "answer",
    "archon",
    "ask",
    "backup",
    "billing",
    "board",
    "catchup",
    "ci",
    "collect-review",
    "commit",
    "commit-check",
    "commit-ok",
    "completion",
    "compliance",
    "config",
    "content",
    "cost",
    "credits",
    "decide",
    "decisions",
    "demo",
    "digest",
    "doctor",
    "email",
    "events",
    "evidence",
    "export",
    "fanout",
    "features",
    "fleet",
    "gain",
    "handoff",
    "harness",
    "hold",
    "hooks",
    "hunt",
    "init",
    "lane",
    "lock",
    "mail",
    "mcp",
    "merge-check",
    "mode",
    "next",
    "note",
    "notices",
    "ntfy",
    "person-review",
    "pings",
    "policy",
    "pr",
    "projects",
    "proposals",
    "propose",
    "prove",
    "prune",
    "push",
    "recall",
    "records",
    "remove",
    "restore",
    "review",
    "reviewer",
    "reviews",
    "role",
    "room",
    "run",
    "security-scan",
    "since",
    "skill",
    "slice",
    "slices",
    "source",
    "spec",
    "split-check",
    "start",
    "stats",
    "status",
    "surfaces",
    "tail",
    "telegram",
    "uninstall",
    "update",
    "verify",
    "waive",
    "watch",
    "watchdog",
    "worktrees",
    "writers",
)

CONFIG_COMMANDS = frozenset({"config"})
NOOP_COMMANDS = frozenset({"events", "fleet", "room", "recall", "digest"})
# `-g projects` is the machine project registry (20261129-polyctl-global-registry).
REGISTRY_COMMANDS = frozenset({"projects"})
REFUSED_COMMANDS = frozenset({
    "a2a",
    "a2a-mcp",
    "adapters",
    "agent-hook",
    "agents",
    "alarms",
    "answer",
    "archon",
    "ask",
    "backup",
    "billing",
    "board",
    "catchup",
    "ci",
    "collect-review",
    "commit",
    "commit-check",
    "commit-ok",
    "completion",
    "compliance",
    "content",
    "cost",
    "credits",
    "decide",
    "decisions",
    "demo",
    "doctor",
    "email",
    "evidence",
    "export",
    "fanout",
    "features",
    "gain",
    "handoff",
    "harness",
    "hold",
    "hooks",
    "hunt",
    "init",
    "lane",
    "lock",
    "mail",
    "mcp",
    "merge-check",
    "mode",
    "next",
    "note",
    "notices",
    "ntfy",
    "person-review",
    "pings",
    "policy",
    "pr",
    "proposals",
    "propose",
    "prove",
    "prune",
    "push",
    "records",
    "remove",
    "restore",
    "review",
    "reviewer",
    "reviews",
    "role",
    "run",
    "security-scan",
    "since",
    "skill",
    "slice",
    "slices",
    "source",
    "spec",
    "split-check",
    "start",
    "stats",
    "status",
    "surfaces",
    "tail",
    "telegram",
    "uninstall",
    "update",
    "verify",
    "waive",
    "watch",
    "watchdog",
    "worktrees",
    "writers",
})


def _subcommands():
    parser = cli.build_parser()
    return next(action.choices for action in parser._actions if isinstance(action.choices, dict))


def test_command_list_and_top_level_global_option_parsing():
    commands = _subcommands()
    assert tuple(sorted(commands)) == GOLDEN_COMMANDS
    assert cli.GLOBAL_CONFIG_COMMANDS == CONFIG_COMMANDS
    assert cli.GLOBAL_NOOP_COMMANDS == NOOP_COMMANDS
    assert cli.GLOBAL_REGISTRY_COMMANDS == REGISTRY_COMMANDS

    parser = cli.build_parser()
    assert parser.parse_args(["status"]).global_mode is False
    assert parser.parse_args(["-g", "config", "list"]).global_mode is True
    assert parser.parse_args(["--global", "config", "list"]).global_mode is True
    both_orders_a = parser.parse_args(["-g", "-C", ".", "events"])
    both_orders_b = parser.parse_args(["-C", ".", "--global", "events"])
    assert (both_orders_a.global_mode, both_orders_a.root, both_orders_a.cmd) == (True, ".", "events")
    assert (both_orders_b.global_mode, both_orders_b.root, both_orders_b.cmd) == (True, ".", "events")


def test_every_parser_subcommand_is_classified_for_global_flag():
    all_commands = set(_subcommands())
    assert CONFIG_COMMANDS.isdisjoint(NOOP_COMMANDS)
    assert CONFIG_COMMANDS.isdisjoint(REFUSED_COMMANDS)
    assert NOOP_COMMANDS.isdisjoint(REFUSED_COMMANDS)
    assert REGISTRY_COMMANDS.isdisjoint(CONFIG_COMMANDS | NOOP_COMMANDS | REFUSED_COMMANDS)
    assert (CONFIG_COMMANDS | NOOP_COMMANDS | REGISTRY_COMMANDS | REFUSED_COMMANDS) == all_commands

    for cmd in sorted(all_commands):
        msg = cli._global_flag_refusal("polyctl", SimpleNamespace(global_mode=True, cmd=cmd))
        if cmd in CONFIG_COMMANDS | NOOP_COMMANDS | REGISTRY_COMMANDS:
            assert msg is None, cmd
        else:
            assert msg is not None and len(msg.splitlines()) == 1, cmd
            assert "per project and per person" in msg, cmd

    future = cli._global_flag_refusal("polyctl", SimpleNamespace(global_mode=True, cmd="future-command"))
    assert future is not None and "per project and per person" in future


@pytest.mark.parametrize("flag", ["-g", "--global"])
@pytest.mark.parametrize("key, value", [("quota.block_percent", "85"), ("round_budget", "4")])
def test_global_config_matches_machine_bytes_and_output_in_hermetic_home(
    project, tmp_path, monkeypatch, capsys, flag, key, value
):
    home = tmp_path / "hermetic-home"
    home.mkdir()
    monkeypatch.setattr(A, "HOME", str(home))
    monkeypatch.delenv("POLYCTL_SETTINGS", raising=False)
    S._MACHINE_TEXT.clear()

    settings_path = Path(S.machine_path())
    assert settings_path == home / ".polyctl" / "settings.json"
    project_cfg_path = Path(project["root"]) / ".polyctl" / "config.json"
    project_cfg_before = project_cfg_path.read_bytes()

    code_g = cli.main(["-C", project["root"], flag, "config", "set", key, value])
    out_g = capsys.readouterr()
    assert code_g == 0 and out_g.err == ""
    bytes_g = settings_path.read_bytes()
    assert project_cfg_path.read_bytes() == project_cfg_before

    assert cli.main(["-C", project["root"], "config", "get", key, "--machine"]) == 0
    get_machine = capsys.readouterr()
    assert cli.main(["-C", project["root"], flag, "config", "get", key]) == 0
    get_global = capsys.readouterr()
    assert get_global.out.strip() == get_machine.out.strip() == value

    assert cli.main(["-C", project["root"], flag, "config", "list"]) == 0
    list_global = capsys.readouterr()
    assert cli.main(["-C", project["root"], "config", "list", "--machine"]) == 0
    list_machine = capsys.readouterr()
    assert list_global.out == list_machine.out and list_global.err == list_machine.err == ""

    settings_path.unlink()
    S._MACHINE_TEXT.clear()
    code_m = cli.main(["-C", project["root"], "config", "set", key, value, "--machine"])
    out_m = capsys.readouterr()
    assert code_m == 0 and out_m.err == ""
    bytes_m = settings_path.read_bytes()

    assert out_g.out == out_m.out
    assert bytes_g == bytes_m

    assert cli.main(["-C", project["root"], flag, "config", "unset", key]) == 0
    unset_g = capsys.readouterr()
    unset_bytes_g = settings_path.read_bytes()

    settings_path.write_bytes(bytes_m)
    S._MACHINE_TEXT.clear()
    assert cli.main(["-C", project["root"], "config", "unset", key, "--machine"]) == 0
    unset_m = capsys.readouterr()
    unset_bytes_m = settings_path.read_bytes()

    assert unset_g.out == unset_m.out and unset_g.err == unset_m.err == ""
    assert unset_bytes_g == unset_bytes_m


def test_global_config_works_outside_project_and_preserves_project_and_recorded_guards(
    project, tmp_path, monkeypatch, capsys
):
    home = tmp_path / "hermetic-home"
    home.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(A, "HOME", str(home))
    monkeypatch.delenv("POLYCTL_SETTINGS", raising=False)
    S._MACHINE_TEXT.clear()
    monkeypatch.chdir(empty)

    assert cli.main(["-g", "config", "list"]) == 0
    listed = capsys.readouterr()
    assert listed.err == "" and "round_budget" in listed.out

    assert cli.main(["-C", project["root"], "-g", "config", "set", "review.same_family", "labeled",
                     "--by", "alice (owner)"]) == 2
    refused_g = capsys.readouterr()
    assert cli.main(["-C", project["root"], "config", "set", "review.same_family", "labeled",
                     "--by", "alice (owner)", "--machine"]) == 2
    refused_m = capsys.readouterr()
    assert refused_g.out == refused_m.out and refused_g.err == refused_m.err == ""

    assert cli.main(["-C", project["root"], "config", "set", "round_budget", "3"]) == 0
    capsys.readouterr()
    assert json.loads((Path(project["root"]) / ".polyctl" / "config.json").read_text(encoding="utf-8"))["round_budget"] == 3


@pytest.mark.parametrize("flag", ["-g", "--global"])
@pytest.mark.parametrize("argv", [
    ["verify"],
    ["commit", "-m", "acme-api"],
    ["commit-ok"],
    ["review"],
    ["slice"],
    ["merge-check", "main"],
    ["push"],
    ["waive", "review"],
    ["harness", "seen"],
    ["init"],
    ["status"],
    ["doctor"],
    ["board"],
    ["mode"],
    ["features"],
    ["harness", "probe"],
    ["archon", "doctor"],
])
def test_non_global_commands_refuse_global_flag_with_one_line(project, capsys, flag, argv):
    code = cli.main(["-C", project["root"], flag, *argv])
    out = capsys.readouterr()

    assert code == 2
    assert out.out == ""
    lines = out.err.strip().splitlines()
    assert len(lines) == 1
    assert "per project and per person" in lines[0]
    assert "Traceback" not in out.err


def test_global_flag_refusal_names_pctl_when_invoked_as_pctl(project, capsys):
    code = cli.main(["-C", project["root"], "-g", "verify"], prog="pctl")
    out = capsys.readouterr()

    assert code == 2 and out.out == ""
    lines = out.err.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("pctl verify:")


@pytest.mark.parametrize("argv", [
    ["events"],
    ["fleet"],
    ["fleet", "--json"],
    ["room", "search", "acme-api"],
    ["recall", "acme-api"],
    ["digest"],
])
def test_global_noop_commands_behave_identically_with_global_flag(project, monkeypatch, capsys, argv):
    monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)
    baseline_code = cli.main(["-C", project["root"], *argv])
    baseline_out = capsys.readouterr()

    for flag in ("-g", "--global"):
        code = cli.main(["-C", project["root"], flag, *argv])
        out = capsys.readouterr()
        assert code == baseline_code
        assert out.out == baseline_out.out
        assert out.err == baseline_out.err == ""


def test_global_projects_refuses_root_while_noop_commands_keep_it(project, capsys):
    # Integration of the flag and registry items: -C stays valid with -g on no-op views,
    # but the registry needs no project, so `-g projects` with -C is an error.
    with pytest.raises(SystemExit) as exc:
        cli.main(["-C", project["root"], "-g", "projects", "list"])
    assert exc.value.code == 2
    assert "-C/--root" in capsys.readouterr().err
    assert cli.main(["-C", project["root"], "-g", "events"]) == cli.main(["-C", project["root"], "events"])


@pytest.mark.parametrize("argv, cmd", [
    (["-g", "projects", "list"], "projects"),
    (["-C", "acme-api", "-g", "projects"], "projects"),
    (["--root", "acme-api", "--global", "events"], "events"),
    (["-g", "--", "projects"], "projects"),
    (["-g"], None),
])
def test_first_command_skips_top_level_options(argv, cmd):
    assert cli._first_command(argv) == cmd
