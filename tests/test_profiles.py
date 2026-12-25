import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

from polyctl import cli, lib as A, tiers as T
from tests.standin import program


def _bare(root):
    json.dump({"project": "proj", "round_budget": 5}, open(os.path.join(root, ".polyctl", "config.json"), "w", encoding="utf-8"))


def test_profile_writes_role_blocks_and_keeps_existing(project):
    root = project["root"]
    _bare(root)
    args = SimpleNamespace(profile="claude-codex", implementer=None, model=None, effort=None, reviewer_model=None)
    assert cli._apply_profile(root, args) == ["implementer", "reviewer", "architect"]
    cfg = json.load(open(os.path.join(root, ".polyctl", "config.json"), encoding="utf-8"))
    assert cfg["implementer"]["adapter"] == "claude-code" and cfg["implementer"]["model"] == "claude-sonnet-5"
    assert "--model" in cfg["reviewer"]["argv"] and "gpt-6.3-astra" in cfg["reviewer"]["argv"]
    grant = cfg["architect"]["argv"][-1]
    assert cfg["architect"]["session"] == "auto" and "Bash(polyctl status:*)" in grant and "Bash(polyctl:*)" not in grant
    # second run: nothing overwritten
    cfg["implementer"]["model"] = "custom"
    json.dump(cfg, open(os.path.join(root, ".polyctl", "config.json"), "w", encoding="utf-8"))
    assert cli._apply_profile(root, args) == []
    assert json.load(open(os.path.join(root, ".polyctl", "config.json"), encoding="utf-8"))["implementer"]["model"] == "custom"


def test_the_codex_profiles_run_and_review_on_the_adapters_model(project):
    """FAB-5241: the command each Codex role starts with carries the adapter's model."""
    for profile, role in (("codex-agy", "implementer"), ("agy-codex", "reviewer"), ("claude-codex", "reviewer")):
        cfg, _ = cli._profile_config(project["root"], _init_args(profile=profile), {"project": "proj"})
        ident, argv = A.turn_command(cfg, role)
        assert ident == "codex" and argv[argv.index("--model") + 1] == "gpt-6.3-astra", (profile, argv)


def test_no_shipped_file_names_a_retired_model():
    """FAB-5241, FAB-4944: the package and the profiles page name only the Codex and Gemini models in use."""
    source = Path(A.__file__).resolve().parent
    page = Path(__file__).resolve().parents[1] / "docs" / "profiles.md"
    files = [path for path in source.rglob("*") if path.is_file() and path.suffix != ".pyc"] + [page]
    retired = (b"gpt-6-astra", b"gpt-6-luna", b"gemini-4-argon-high")
    assert source / "adapters" / "codex.json" in files
    assert [str(path) for path in files if any(name in path.read_bytes() for name in retired)] == []


def test_agy_profile_with_effort(project):
    root = project["root"]
    _bare(root)
    args = SimpleNamespace(profile="agy-codex", implementer=None, model=None, effort="high", reviewer_model=None)
    cli._apply_profile(root, args)
    cfg = json.load(open(os.path.join(root, ".polyctl", "config.json"), encoding="utf-8"))
    assert cfg["implementer"] == {
        "adapter": "antigravity",
        "session": "auto",
        "name": "agy",
        "model": "gemini-4-neon-high",
        "effort": "high",
    }


def test_every_profile_pairs_shipped_adapters_of_different_families_and_engines_and_passes_review_independence(
    project, tmp_path, monkeypatch
):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    shipped = A.package_adapters()
    assert A.default_profile() == "agy-codex"
    assert set(A.profiles()) == {"agy-codex", "codex-agy", "claude-codex"}
    assert "claude-kiro" not in A.profiles() and "claude-claude" not in A.profiles()

    expected = {
        "agy-codex": (
            ("antigravity", "agy", "gemini-4-neon-high", "google", "full"),
            ("codex", "gpt-6.3-astra", "openai", "partial"),
            ("claude-code", "full"),
        ),
        "codex-agy": (
            ("codex", "codex", "gpt-6.3-astra", "openai", "partial"),
            ("antigravity", "gemini-4-neon-high", "google", "full"),
            ("claude-code", "full"),
        ),
        "claude-codex": (
            ("claude-code", "claude", "claude-sonnet-5", "anthropic", "full"),
            ("codex", "gpt-6.3-astra", "openai", "partial"),
            ("claude-code", "full"),
        ),
    }

    for name, roles in A.profiles().items():
        for role in ("implementer", "reviewer", "architect"):
            assert roles[role] in shipped and roles[role] in A.shipped_adapter_ids()
            assert shipped[roles[role]]["verified"] in A.ADAPTER_VERIFIED

        impl_exp, rev_exp, arch_exp = expected[name]
        assert (roles["implementer"], roles["reviewer"], roles["architect"]) == (
            impl_exp[0], rev_exp[0], arch_exp[0]
        )
        assert shipped[roles["implementer"]]["verified"] == impl_exp[4]
        assert shipped[roles["reviewer"]]["verified"] == rev_exp[3]
        assert shipped[roles["architect"]]["verified"] == arch_exp[1]

        cfg, added = cli._profile_config(project["root"], _init_args(profile=name), {"project": "proj"})
        assert added == ["implementer", "reviewer", "architect"]
        assert cfg["implementer"] == {
            "adapter": impl_exp[0],
            "session": "auto",
            "name": impl_exp[1],
            "model": impl_exp[2],
        }
        assert shipped[impl_exp[0]]["family"] == impl_exp[3]
        assert cfg["reviewer"]["family"] == rev_exp[2]
        assert cfg["reviewer"]["id"] == f"{shipped[rev_exp[0]]['actor_name']}-reviewer-{rev_exp[1]}"
        assert any(rev_exp[1] in token for token in cfg["reviewer"]["argv"])
        if rev_exp[0] == "antigravity":
            fresh = tmp_path / f"fresh-{name}"
            fresh.mkdir()
            agent_argv, why = cli._reviewer_agent(str(fresh), cfg["reviewer"]["argv"])
            assert why is None and agent_argv[-1].startswith("--agent=polyctl-reviewer-")

        # Review-time independence check: different families and different engines, independent tier with no opt-in.
        assert roles["implementer"] != roles["reviewer"]
        assert shipped[roles["implementer"]]["family"] != cfg["reviewer"]["family"]
        assert cli._reviewer_ineligible(cfg, cfg["reviewer"]) is None
        assert cli._review_tier(cfg, cfg["reviewer"]) == (T.INDEPENDENT, None)
        assert cli._review_decision(cfg, cfg["reviewer"]) == (T.INDEPENDENT, None, None)


def _init_args(**overrides):
    values = {
        "name": None,
        "profile": "agy-codex",
        "implementer": None,
        "model": None,
        "effort": None,
        "reviewer_model": None,
        "agent": "auto",
        "no_mcp": True,
        "rules": False,
        "watchdog": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _git_init(root):
    """A repository whose state a test snapshots: git's automatic maintenance, which a commit starts in the background,
    made and removed .git/objects/maintenance while the snapshot walked the tree, and the walk failed on macOS."""
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
        subprocess.run(["git", "config", key, value], cwd=root, check=True)


def _tree_state(root):
    """Byte/type/mode snapshot, including empty directories and Git state."""
    root = Path(root)
    state = {}
    entries = sorted(
        root.rglob("*"),
        key=lambda entry: os.fsencode(str(entry.relative_to(root))),
    )
    for entry in entries:
        rel = str(entry.relative_to(root))
        mode = entry.lstat().st_mode
        if entry.is_symlink():
            value = ("symlink", mode, os.readlink(entry))
        elif entry.is_dir():
            value = ("directory", mode, None)
        else:
            value = ("file", mode, entry.read_bytes())
        state[rel] = value
    return state


def test_init_plans_profile_and_failed_reviewer_probe_has_no_side_effects(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "fresh-init"
    root.mkdir()
    _git_init(root)
    (root / ".gitignore").write_text("owner-rule\n", encoding="utf-8")
    before = _tree_state(root)
    seen = []

    def failed_probe(cfg, timeout=cli.REVIEW_PROBE_TIMEOUT):
        seen.append(cfg)
        return {
            "configured": True,
            "ok": False,
            "route": "codex-reviewer",
            "binary": "/usr/local/bin/codex",
            "version": "1.0",
            "reason": "exited 17",
            "kind": "nonzero-exit",
        }

    monkeypatch.setattr(cli, "_reviewer_probe", failed_probe)

    assert cli.cmd_init(
        {"root": str(root)},
        _init_args(agent="kiro", no_mcp=False),
    ) == 1
    output = capsys.readouterr().out

    assert len(seen) == 1
    assert seen[0]["root"] == str(root)
    assert seen[0]["reviewer"]["argv"][0] == "codex"
    assert "/usr/local/bin/codex" in output
    assert "exited 17" in output
    assert _tree_state(root) == before
    assert (root / ".gitignore").read_text(encoding="utf-8") == "owner-rule\n"
    for relative in (
        ".polyctl",
        cli.PROJECT_MARKER,
        ".githooks",
        ".kiro",
        ".mcp.json",
        "agent-mail",
        "semantic-review",
    ):
        assert not (root / relative).exists()


def test_manual_doctor_probes_reviewer_but_scheduled_check_does_not(
    project, monkeypatch
):
    cfg = dict(
        project,
        reviewer={"id": "r1", "family": "x", "argv": ["reviewer", "{prompt}"]},
    )
    calls = []

    def failed_probe(probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT):
        calls.append(probe_cfg["root"])
        return {
            "configured": True,
            "ok": False,
            "route": "r1",
            "binary": None,
            "version": None,
            "reason": "not installed",
            "kind": "missing-binary",
        }

    monkeypatch.setattr(cli, "_reviewer_probe", failed_probe)
    monkeypatch.setattr(cli, "_doctor_check", lambda probe_cfg: 0)
    # Nothing installed, as on CI: with a `polyctl` on PATH the doctor runs every copy of the
    # architect's harness it finds with --version, on whichever machine runs this.
    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)

    assert cli.cmd_doctor(cfg, SimpleNamespace(check=True)) == 0
    assert calls == []
    assert cli.cmd_doctor(cfg, SimpleNamespace(check=False)) == 1
    assert calls == [project["root"]]



def test_init_rejects_oversized_planned_profile_before_probe_or_write(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "oversized-planned-profile"
    root.mkdir()
    _git_init(root)
    before = _tree_state(root)
    real_profile_config = cli._profile_config
    probed = []

    def oversized_profile(profile_root, args, base):
        planned, added = real_profile_config(profile_root, args, base)
        planned["reviewer"]["_why"] = "x" * 1_048_576
        return planned, added

    monkeypatch.setattr(cli, "_profile_config", oversized_profile)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: probed.append(cfg),
    )

    assert cli.cmd_init({"root": str(root)}, _init_args()) == 1
    output = capsys.readouterr().out

    assert "1,048,576-byte limit" in output
    assert probed == []
    assert _tree_state(root) == before
    assert not (root / cli.PROJECT_MARKER).exists()
    assert subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", cli.PROJECT_MARKER],
        cwd=root,
        capture_output=True,
    ).returncode == 1
    assert not (root / ".polyctl" / "board.md").exists()



def test_init_real_failed_probe_contains_version_discovery_side_effects(
    tmp_path, monkeypatch, capsys,
):
    root = tmp_path / "real-probe-init"
    root.mkdir()
    _git_init(root)
    tracked = root / "tracked.txt"
    tracked.write_text("committed\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True)
    subprocess.run(
        [
            "git", "-c", "user.name=Fixture", "-c",
            "user.email=fixture@example.invalid", "commit", "-q", "-m", "base",
        ],
        cwd=root,
        check=True,
    )
    tracked.write_text("unstaged owner change\n", encoding="utf-8")

    # A program on Windows too (WINDOWS-LANE-PARITY).
    binary = program(
        tmp_path, "ao59-side-effect-reviewer",
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "Path('reviewer-local-write').write_text('x', encoding='utf-8')\n"
        "subprocess.run(['git', 'add', '--', 'tracked.txt'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "if '--version' in sys.argv:\n"
        "    print('fixture reviewer 9.8.7')\n"
        "    raise SystemExit(0)\n"
        "print('fixture probe refused', file=sys.stderr)\n"
        "raise SystemExit(17)\n",
    )

    def planned_profile(_root, _args, base):
        planned = dict(base)
        planned["reviewer"] = {
            "id": "fixture-reviewer",
            "family": "fixture",
            "argv": [binary, "{prompt}"],
        }
        return planned, ["reviewer"]

    monkeypatch.setattr(cli, "_profile_config", planned_profile)
    monkeypatch.setenv("GIT_DIR", str(root / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(root))
    monkeypatch.setenv("GIT_INDEX_FILE", str(root / ".git" / "index"))
    before = _tree_state(root)

    assert cli.cmd_init({"root": str(root)}, _init_args()) == 1
    output = capsys.readouterr().out

    assert binary in output
    assert "exited 17" in output
    assert _tree_state(root) == before
    assert tracked.read_text(encoding="utf-8") == "unstaged owner change\n"
    assert not (root / "reviewer-local-write").exists()
    assert not (root / ".polyctl").exists()
    assert not (root / cli.PROJECT_MARKER).exists()



def test_init_revalidates_marker_and_config_after_successful_probe(
    tmp_path, monkeypatch, capsys,
):
    for changed in ("marker", "config"):
        root = tmp_path / ("probe-race-" + changed)
        root.mkdir()
        _git_init(root)

        def successful_probe(_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT):
            if changed == "marker":
                (root / cli.PROJECT_MARKER).write_bytes(
                    cli.PROJECT_MARKER_BYTES
                )
            else:
                config = root / ".polyctl" / "config.json"
                config.parent.mkdir()
                config.write_text('{"project":"other"}\n', encoding="utf-8")
            return {
                "configured": True,
                "ok": True,
                "route": "fixture-reviewer",
                "binary": "/fixture/reviewer",
                "version": "1.0.0",
                "reason": "exact nonce echoed",
                "kind": "success",
            }

        monkeypatch.setattr(cli, "_reviewer_probe", successful_probe)

        assert cli.cmd_init({"root": str(root)}, _init_args()) == 1
        output = capsys.readouterr().out

        expected = (
            ".polyctl-project changed while reviewer probe ran"
            if changed == "marker"
            else ".polyctl/config.json appeared while reviewer probe ran"
        )
        assert expected in output
        assert not (root / ".polyctl" / "board.md").exists()
        assert not (root / ".polyctl" / "backlog.md").exists()
        assert not (root / ".polyctl" / "authority.md").exists()
        assert not (root / ".githooks").exists()
        assert not (root / ".gitignore").exists()
        if changed == "marker":
            assert (root / cli.PROJECT_MARKER).read_bytes() == (
                cli.PROJECT_MARKER_BYTES
            )
            assert not (root / ".polyctl").exists()
        else:
            assert not (root / cli.PROJECT_MARKER).exists()
            assert (root / ".polyctl" / "config.json").read_text(
                encoding="utf-8"
            ) == '{"project":"other"}\n'