import hashlib
import json
import os
import shlex
import sys
import time
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, mcp, watchdog as W
from tests import conftest


@pytest.fixture
def pinned_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("POLYCTL_PROJECT_REGISTRY", raising=False)
    monkeypatch.delenv("POLYCTL_EVENTS", raising=False)
    monkeypatch.delenv("POLYCTL_SETTINGS", raising=False)
    monkeypatch.setattr(A, "HOME", str(home))
    monkeypatch.setattr(W, "STATE_DIR", str(home / ".polyctl"))
    return home


def _make_project(parent, name, *, marker=False):
    root = parent / name
    (root / ".polyctl").mkdir(parents=True)
    if marker:
        (root / ".polyctl-project").write_text("polyctl-project-v1\n", encoding="utf-8")
    return root


def _read_events_file(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _read_events(home):
    return _read_events_file(home / ".polyctl" / "events.jsonl")


def test_list_json_preserves_old_rows_and_leaves_file_bytes_untouched(tmp_path, pinned_home, capsys):
    roots = [str(_make_project(tmp_path, n)) for n in ("acme-api", "acme-web", "acme-worker")]
    raw = json.dumps(
        {
            "acme-api": {"root": os.path.realpath(roots[0]), "at": 100},
            "acme-web": {"root": os.path.realpath(roots[1]), "at": 200},
            "acme-worker": {"root": os.path.realpath(roots[2]), "at": 300},
        },
        indent=2,
    )
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True)
    reg.write_bytes(raw.encode("utf-8"))

    code = cli.main(["-g", "projects", "list", "--json"])
    out = capsys.readouterr().out

    assert code == 0
    parsed = json.loads(out)
    assert sorted(parsed) == ["acme-api", "acme-web", "acme-worker"]
    for row in parsed.values():
        assert set(row) == {"root", "at"}
    assert reg.read_bytes() == raw.encode("utf-8")
    assert not (pinned_home / ".polyctl" / "events.jsonl").exists()


def test_state_tier_manage_unmanage_update_one_row_and_emit_events(tmp_path, pinned_home, capsys):
    roots = {n: os.path.realpath(str(_make_project(tmp_path, n))) for n in ("acme-api", "acme-web", "acme-worker")}
    initial = {n: {"root": r, "at": 100 + i} for i, (n, r) in enumerate(roots.items())}
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps(initial, indent=1, sort_keys=True), encoding="utf-8")

    assert cli.main(["-g", "projects", "state", "acme-api", "archived"]) == 0
    assert cli.main(["-g", "projects", "tier", "acme-api", "2"]) == 0
    assert cli.main(["-g", "projects", "manage", "acme-api"]) == 0
    assert cli.main(["-g", "projects", "unmanage", "acme-api"]) == 0
    capsys.readouterr()

    after = json.loads(reg.read_text(encoding="utf-8"))
    assert after["acme-api"]["state"] == "archived"
    assert after["acme-api"]["tier"] == 2
    assert after["acme-api"]["managed"] is False
    for untouched in ("acme-web", "acme-worker"):
        assert after[untouched] == initial[untouched]
        assert json.dumps({untouched: after[untouched]}, indent=1, sort_keys=True) == json.dumps(
            {untouched: initial[untouched]}, indent=1, sort_keys=True
        )

    events = _read_events(pinned_home)
    assert len(events) == 4
    assert all(ev["kind"] == "registry-set" and ev["key"] == "acme-api" and ev["by"] for ev in events)
    assert events[0]["old"] == initial["acme-api"]
    assert events[0]["new"]["state"] == "archived"
    assert "undo" in events[0] and events[0]["undo"]

    assert cli.main(["-g", "projects", "state", "missing-key", "done"]) == 1


def test_adopt_registers_only_projects_inside_named_tree(tmp_path, pinned_home, capsys):
    tree = tmp_path / "workspace"
    api = _make_project(tree, "acme-api", marker=True)
    web = _make_project(tree / "nested", "acme-web", marker=True)
    outside = _make_project(tmp_path / "elsewhere", "acme-other", marker=True)
    os.symlink(str(outside), str(tree / "linked-outside"))

    assert cli.main(["-g", "projects", "adopt", str(tree)]) == 0
    capsys.readouterr()

    reg = A.project_registry()
    assert sorted(reg) == ["acme-api", "acme-web"]
    assert reg["acme-api"]["root"] == os.path.realpath(str(api))
    assert reg["acme-web"]["root"] == os.path.realpath(str(web))
    events = _read_events(pinned_home)
    assert len(events) == 2 and all(ev["kind"] == "registry-set" for ev in events)

    assert cli.main(["-g", "projects", "adopt", str(tree)]) == 0
    assert len(_read_events(pinned_home)) == 2


def test_forget_removes_row_and_logs_reversible_event(tmp_path, pinned_home, capsys):
    api = _make_project(tmp_path, "acme-api")
    web = _make_project(tmp_path, "acme-web")
    assert cli.main(["-g", "projects", "add", str(api)]) == 0
    assert cli.main(["-g", "projects", "add", str(web)]) == 0
    assert cli.main(["-g", "projects", "state", "acme-api", "archived"]) == 0
    assert cli.main(["-g", "projects", "tier", "acme-api", "3"]) == 0
    assert cli.main(["-g", "projects", "manage", "acme-api"]) == 0
    assert cli.main(["-g", "projects", "forget", "acme-api"]) == 0
    capsys.readouterr()

    reg = A.project_registry()
    assert list(reg) == ["acme-web"]
    ev = _read_events(pinned_home)[-1]
    assert ev["kind"] == "registry-set" and ev["key"] == "acme-api" and ev["new"] is None
    assert ev["old"]["root"] == os.path.realpath(str(api))
    assert ev["old"]["state"] == "archived" and ev["old"]["tier"] == 3 and ev["old"]["managed"] is True
    assert "add" in ev["undo"] and os.path.realpath(str(api)) in ev["undo"]


def test_hermetic_home_reads_nothing_outside_pinned_home(tmp_path, pinned_home, monkeypatch, capsys):
    outside = _make_project(tmp_path, "outside", marker=True)
    (outside / ".polyctl" / "config.json").write_text('{"project": "outside"}\n', encoding="utf-8")
    monkeypatch.chdir(outside)

    box = pinned_home / "box"
    proj = _make_project(box, "acme-api", marker=True)
    tree = box / "adopt-tree"
    _make_project(tree, "acme-web", marker=True)

    touched = []
    active = [True]

    def hook(event, args):
        if active[0] and event in ("open", "os.listdir", "os.scandir") and args:
            p = args[0]
            if isinstance(p, (str, bytes, os.PathLike)):
                touched.append(os.path.realpath(os.fsdecode(p)))

    sys.addaudithook(hook)
    try:
        for argv in (
            ["-g", "projects", "list"],
            ["-g", "projects", "list", "--json"],
            ["-g", "projects", "add", str(proj)],
            ["-g", "projects", "state", "acme-api", "archived"],
            ["-g", "projects", "tier", "acme-api", "1"],
            ["-g", "projects", "manage", "acme-api"],
            ["-g", "projects", "unmanage", "acme-api"],
            ["-g", "projects", "set", "acme-api", "mode", '"full"'],
            ["-g", "projects", "unset", "acme-api", "mode"],
            ["-g", "projects", "adopt", str(tree)],
            ["-g", "projects", "forget", "acme-api"],
        ):
            assert cli.main(argv) == 0
    finally:
        active[0] = False
    capsys.readouterr()

    out_real = os.path.realpath(str(outside))
    real_home = os.path.realpath(conftest.REAL_HOME)
    real_polyctl = os.path.realpath(os.path.join(conftest.REAL_HOME, ".polyctl"))
    home_real = os.path.realpath(str(pinned_home))
    assert not any(p == out_real or p.startswith(out_real + os.sep) for p in touched)
    assert not any(p == real_home for p in touched)
    for target in ("projects.json", "events.jsonl", "settings.json"):
        assert os.path.join(real_polyctl, target) not in touched
    store_paths = [p for p in touched if p.endswith(("projects.json", "events.jsonl", "projects.json.lock", "events.jsonl.lock"))]
    assert store_paths and all(p.startswith(home_real + os.sep) for p in store_paths)


def test_plain_projects_keeps_output_and_points_to_global_and_class_sweep(tmp_path, pinned_home, monkeypatch, capsys):
    monkeypatch.setattr(A, "all_workspaces", lambda: [])
    old_proj = _make_project(tmp_path, "acme-old", marker=True)
    new_proj = _make_project(tmp_path, "acme-new", marker=True)
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(
        json.dumps(
            {
                "acme-old": {"root": os.path.realpath(str(old_proj)), "at": 100},
                "acme-new": {
                    "root": os.path.realpath(str(new_proj)),
                    "at": 200,
                    "state": "active",
                    "tier": 1,
                    "managed": True,
                    "install": "managed",
                    "mode": "full",
                    "seen": 250,
                },
            },
            indent=1,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    assert cli.main(["projects"]) == 0
    out = capsys.readouterr().out
    assert "No local agent sessions found." in out
    assert "-g projects" in out
    assert cli.main(["projects", "list"]) == 2
    capsys.readouterr()

    assert A.project_key(str(old_proj)) == "acme-old"
    assert A.registered_key(str(new_proj)) == "acme-new"
    assert A.project_key_collisions() == {}
    assert A.mistaken_worktree_projects(str(new_proj)) == []
    assert A.next_project_key(str(old_proj)) == "acme-old"
    assert len(A.recall_roots()) == 2
    assert set(mcp.registered_projects()) == {"acme-old", "acme-new"}
    assert isinstance(W.load_state(str(new_proj)), dict)
    assert cli.main(["-g", "projects", "list", "--json"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"acme-old", "acme-new"}


@pytest.mark.parametrize("content", [b"{bad", b"", b"[]"])
@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_list_reports_unreadable_registry_and_exits_2(pinned_home, capsys, content, extra):
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True)
    reg.write_bytes(content)

    code = cli.main(["-g", "projects", "list", *extra])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert str(reg) in captured.err
    assert "projects list" in captured.err
    assert reg.read_bytes() == content


def test_list_without_registry_file_still_says_no_projects(pinned_home, capsys):
    assert cli.main(["-g", "projects", "list"]) == 0
    assert "No registered projects." in capsys.readouterr().out


def test_adopt_stops_when_dir_limit_exceeded_without_writing_registry(tmp_path, pinned_home, monkeypatch, capsys):
    monkeypatch.setattr(A, "ADOPT_MAX_DIRS", 50)
    tree = tmp_path / "wide"
    for i in range(60):
        (tree / f"d{i:02d}").mkdir(parents=True)

    reg = pinned_home / ".polyctl" / "projects.json"
    events_path = pinned_home / ".polyctl" / "events.jsonl"

    start = time.monotonic()
    code = cli.main(["-g", "projects", "adopt", str(tree)])
    elapsed = time.monotonic() - start
    captured = capsys.readouterr()

    assert code == 2
    assert "narrower path" in captured.err
    assert "50" in captured.err
    assert elapsed < 5.0
    assert not reg.exists()
    assert not events_path.exists()

    existing_proj = _make_project(tmp_path, "existing-proj", marker=True)
    reg.parent.mkdir(parents=True, exist_ok=True)
    existing_bytes = json.dumps(
        {"existing-proj": {"root": os.path.realpath(str(existing_proj)), "at": 100}},
        indent=2,
    ).encode("utf-8")
    reg.write_bytes(existing_bytes)

    (tree / "d00" / ".polyctl-project").write_text("polyctl-project-v1\n", encoding="utf-8")

    code = cli.main(["-g", "projects", "adopt", str(tree)])
    captured = capsys.readouterr()

    assert code == 2
    assert "narrower path" in captured.err
    assert reg.read_bytes() == existing_bytes
    assert _read_events(pinned_home) == []


def test_adopt_respects_max_depth_and_finds_root_marker(tmp_path, pinned_home, monkeypatch, capsys):
    at_root = _make_project(tmp_path, "at-root", marker=True)
    assert cli.main(["-g", "projects", "adopt", str(at_root)]) == 0
    capsys.readouterr()
    reg = A.project_registry()
    assert "at-root" in reg
    assert reg["at-root"]["root"] == os.path.realpath(str(at_root))

    tree_ok = tmp_path / "ok"
    proj3 = _make_project(tree_ok / "a" / "b", "proj-d3", marker=True)
    assert cli.main(["-g", "projects", "adopt", str(tree_ok)]) == 0
    capsys.readouterr()
    reg = A.project_registry()
    assert "proj-d3" in reg
    assert reg["proj-d3"]["root"] == os.path.realpath(str(proj3))

    tree_deep = tmp_path / "deep"
    _make_project(tree_deep / "d1" / "d2" / "d3" / "d4" / "d5" / "d6" / "d7", "proj-d8", marker=True)
    assert cli.main(["-g", "projects", "adopt", str(tree_deep)]) == 0
    out = capsys.readouterr().out
    assert "adopted 0 project(s)" in out
    assert "proj-d8" not in A.project_registry()

    monkeypatch.setattr(A, "ADOPT_MAX_DEPTH", 2)
    tree_bound = tmp_path / "bound"
    proj2 = _make_project(tree_bound / "l1", "proj-d2", marker=True)
    _make_project(tree_bound / "l1" / "l2", "proj-d3-over", marker=True)

    start = time.monotonic()
    code = cli.main(["-g", "projects", "adopt", str(tree_bound)])
    elapsed = time.monotonic() - start
    capsys.readouterr()

    assert code == 0
    assert elapsed < 5.0
    reg = A.project_registry()
    assert "proj-d2" in reg
    assert reg["proj-d2"]["root"] == os.path.realpath(str(proj2))
    assert "proj-d3-over" not in reg


def test_adopt_docs_mention_depth_and_dir_limits():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("commands.md", "commands.tr.md"):
        with open(os.path.join(root, "docs", name), encoding="utf-8") as fh:
            lines = [line for line in fh if "projects adopt" in line]
        assert len(lines) == 1
        assert "6" in lines[0]
        assert "20000" in lines[0]


def _split_undo_chain(undo):
    tokens = shlex.split(undo)
    parts, current = [], []
    for tok in tokens:
        if tok == "&&":
            parts.append(current)
            current = []
        else:
            current.append(tok)
    if current:
        parts.append(current)
    return parts


def test_state_and_optional_field_undo_unset_restores_original_bytes(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    proj = _make_project(tmp_path, "k")
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    initial = {"k": {"root": os.path.realpath(str(proj)), "at": 100}}
    reg.write_text(json.dumps(initial, indent=1, sort_keys=True), encoding="utf-8")
    before_bytes = reg.read_bytes()

    assert cli.main(["-g", "projects", "state", "k", "archived"]) == 0
    capsys.readouterr()
    ev = _read_events_file(events_file)[-1]
    assert ev["undo"] == "polyctl -g projects unset k state"

    assert cli.main(shlex.split(ev["undo"])[1:]) == 0
    capsys.readouterr()
    assert reg.read_bytes() == before_bytes

    unset_ev = _read_events_file(events_file)[-1]
    assert unset_ev["undo"] == "polyctl -g projects set k state '\"archived\"'"
    assert cli.main(shlex.split(unset_ev["undo"])[1:]) == 0
    capsys.readouterr()
    assert A.project_registry()["k"]["state"] == "archived"

    assert cli.main(["-g", "projects", "state", "k", "done"]) == 0
    capsys.readouterr()
    overwrite_ev = _read_events_file(events_file)[-1]
    assert overwrite_ev["undo"] == "polyctl -g projects set k state '\"archived\"'"
    assert cli.main(shlex.split(overwrite_ev["undo"])[1:]) == 0
    capsys.readouterr()
    assert A.project_registry()["k"]["state"] == "archived"

    assert cli.main(["-g", "projects", "manage", "k"]) == 0
    capsys.readouterr()
    assert _read_events_file(events_file)[-1]["undo"] == "polyctl -g projects unset k managed"

    for field, raw_val, parsed_val in (
        ("install", '"managed"', "managed"),
        ("mode", '"full"', "full"),
        ("seen", "250", 250),
    ):
        assert cli.main(["-g", "projects", "set", "k", field, raw_val]) == 0
        capsys.readouterr()
        set_ev = _read_events_file(events_file)[-1]
        assert set_ev["undo"] == f"polyctl -g projects unset k {field}"
        assert A.project_registry()["k"][field] == parsed_val
        assert cli.main(shlex.split(set_ev["undo"])[1:]) == 0
        capsys.readouterr()
        assert field not in A.project_registry()["k"]


def test_forget_undo_chain_restores_all_optional_fields(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    proj = _make_project(tmp_path, "k")
    assert cli.main(["-g", "projects", "add", str(proj)]) == 0
    assert cli.main(["-g", "projects", "state", "k", "archived"]) == 0
    assert cli.main(["-g", "projects", "tier", "k", "3"]) == 0
    assert cli.main(["-g", "projects", "manage", "k"]) == 0
    assert cli.main(["-g", "projects", "set", "k", "install", '"managed"']) == 0
    assert cli.main(["-g", "projects", "set", "k", "mode", '"full"']) == 0
    assert cli.main(["-g", "projects", "set", "k", "seen", '"2026-12-06T12:00:00Z"']) == 0
    capsys.readouterr()

    before = dict(A.project_registry()["k"])
    assert cli.main(["-g", "projects", "forget", "k"]) == 0
    capsys.readouterr()
    assert "k" not in A.project_registry()

    ev = _read_events_file(events_file)[-1]
    assert ev["new"] is None
    commands = _split_undo_chain(ev["undo"])
    assert commands[0][:4] == ["polyctl", "-g", "projects", "add"]
    set_fields = [cmd[5] for cmd in commands[1:]]
    assert set_fields == ["state", "tier", "managed", "install", "mode", "seen"]
    assert "root" not in set_fields and "at" not in set_fields

    for cmd in commands:
        assert cmd[:3] == ["polyctl", "-g", "projects"]
        assert cli.main(cmd[1:]) == 0
    capsys.readouterr()

    restored = A.project_registry()["k"]
    assert {f: v for f, v in restored.items() if f != "at"} == {f: v for f, v in before.items() if f != "at"}


def test_all_registry_event_undos_are_valid_projects_commands(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    p1 = _make_project(tmp_path, "proj one")
    tree = tmp_path / "adopt-tree"
    _make_project(tree, "proj-two", marker=True)

    for argv in (
        ["-g", "projects", "add", str(p1)],
        ["-g", "projects", "state", "proj one", "active"],
        ["-g", "projects", "state", "proj one", "done"],
        ["-g", "projects", "tier", "proj one", "1"],
        ["-g", "projects", "tier", "proj one", "4"],
        ["-g", "projects", "manage", "proj one"],
        ["-g", "projects", "unmanage", "proj one"],
        ["-g", "projects", "set", "proj one", "install", '"standalone"'],
        ["-g", "projects", "set", "proj one", "install", '"managed"'],
        ["-g", "projects", "set", "proj one", "mode", '"lite"'],
        ["-g", "projects", "set", "proj one", "seen", "1234"],
        ["-g", "projects", "unset", "proj one", "install"],
        ["-g", "projects", "unset", "proj one", "mode"],
        ["-g", "projects", "unset", "proj one", "seen"],
        ["-g", "projects", "adopt", str(tree)],
        ["-g", "projects", "forget", "proj one"],
    ):
        assert cli.main(argv) == 0
    capsys.readouterr()

    parser = cli.build_parser()
    events = _read_events_file(events_file)
    assert len(events) == 16
    for ev in events:
        undo = ev["undo"]
        assert " on " not in undo
        assert not undo.startswith("restore ")
        tokens = shlex.split(undo)
        assert tokens[:3] == ["polyctl", "-g", "projects"]
        for cmd in _split_undo_chain(undo):
            assert cmd[:3] == ["polyctl", "-g", "projects"]
            parser.parse_args(cmd[1:])


def test_unwritable_events_returns_1_and_keeps_registry_change(tmp_path, pinned_home, monkeypatch, capsys):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    unwritable = blocker / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(unwritable))

    p_add = _make_project(tmp_path, "proj-add")
    tree = tmp_path / "adopt-tree"
    p_adopt = _make_project(tree, "proj-adopt", marker=True)

    start = time.monotonic()

    code = cli.main(["-g", "projects", "add", str(p_add)])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert "the registry changed" in err
    assert str(unwritable) in err
    assert A.project_registry()["proj-add"]["root"] == os.path.realpath(str(p_add))

    code = cli.main(["-g", "projects", "state", "proj-add", "archived"])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert A.project_registry()["proj-add"]["state"] == "archived"

    code = cli.main(["-g", "projects", "set", "proj-add", "mode", '"full"'])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert A.project_registry()["proj-add"]["mode"] == "full"

    code = cli.main(["-g", "projects", "unset", "proj-add", "mode"])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert "mode" not in A.project_registry()["proj-add"]

    code = cli.main(["-g", "projects", "forget", "proj-add"])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert "proj-add" not in A.project_registry()

    code = cli.main(["-g", "projects", "adopt", str(tree)])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert A.project_registry()["proj-adopt"]["root"] == os.path.realpath(str(p_adopt))

    assert time.monotonic() - start < 3.0

    events_dir = tmp_path / "events_dir"
    events_dir.mkdir()
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_dir))
    code = cli.main(["-g", "projects", "state", "proj-adopt", "done"])
    err = capsys.readouterr().err
    assert code == 1
    assert "registry-set event was not written" in err
    assert A.project_registry()["proj-adopt"]["state"] == "done"

    writable = tmp_path / "writable-events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(writable))
    p_ok = _make_project(tmp_path, "proj-ok")
    tree_ok = tmp_path / "adopt-ok"
    _make_project(tree_ok, "proj-ok-adopt", marker=True)
    for argv in (
        ["-g", "projects", "add", str(p_ok)],
        ["-g", "projects", "state", "proj-ok", "active"],
        ["-g", "projects", "set", "proj-ok", "mode", '"lite"'],
        ["-g", "projects", "unset", "proj-ok", "mode"],
        ["-g", "projects", "forget", "proj-ok"],
        ["-g", "projects", "adopt", str(tree_ok)],
    ):
        assert cli.main(argv) == 0
    capsys.readouterr()
    assert len(_read_events_file(writable)) == 6


def test_set_and_unset_validation_and_error_codes(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    proj = _make_project(tmp_path, "k")
    assert cli.main(["-g", "projects", "add", str(proj)]) == 0
    capsys.readouterr()

    assert cli.main(["-g", "projects", "set", "k", "state", "bogus"]) == 2
    capsys.readouterr()
    assert cli.main(["-g", "projects", "set", "k", "state", '"bogus"']) == 2
    capsys.readouterr()
    assert cli.main(["-g", "projects", "set", "yok", "state", '"active"']) == 1
    capsys.readouterr()

    code = cli.main(["-g", "projects", "unset", "k", "seen"])
    err = capsys.readouterr().err
    assert code == 1
    assert "field not set" in err

    assert cli.main(["-g", "projects", "unset", "yok", "seen"]) == 1
    capsys.readouterr()
    assert cli.main(["projects", "set", "k", "state", '"active"']) == 2
    capsys.readouterr()
    assert cli.main(["projects", "unset", "k", "state"]) == 2
    capsys.readouterr()


def test_set_unset_and_event_exit_1_documented():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("commands.md", "commands.tr.md"):
        with open(os.path.join(root, "docs", name), encoding="utf-8") as fh:
            lines = [line for line in fh if "projects adopt" in line]
        assert len(lines) == 1
        line = lines[0]
        assert "projects set" in line
        assert "projects unset" in line
        assert "`1`" in line


@pytest.mark.parametrize("order", ["suffixed-first", "base-first"])
def test_forget_undo_restores_same_basename_rows_under_recorded_keys(tmp_path, pinned_home, monkeypatch, capsys, order):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    a = _make_project(tmp_path / "a", "api")
    b = _make_project(tmp_path / "b", "api")
    assert cli.main(["-g", "projects", "add", str(a)]) == 0
    assert cli.main(["-g", "projects", "add", str(b)]) == 0
    capsys.readouterr()

    keys = list(A.project_registry())
    assert "api" in keys
    suffixed = next(k for k in keys if k != "api")
    assert suffixed.startswith("api-")

    assert cli.main(["-g", "projects", "state", suffixed, "archived"]) == 0
    assert cli.main(["-g", "projects", "set", suffixed, "seen", "1234"]) == 0
    assert cli.main(["-g", "projects", "tier", "api", "3"]) == 0
    assert cli.main(["-g", "projects", "manage", "api"]) == 0
    assert cli.main(["-g", "projects", "set", "api", "mode", '"full"']) == 0
    capsys.readouterr()

    before = (pinned_home / ".polyctl" / "projects.json").read_bytes()

    assert cli.main(["-g", "projects", "forget", suffixed]) == 0
    suffixed_undo = _read_events_file(events_file)[-1]["undo"]
    assert cli.main(["-g", "projects", "forget", "api"]) == 0
    base_undo = _read_events_file(events_file)[-1]["undo"]
    capsys.readouterr()
    assert A.project_registry() == {}

    chains = {"suffixed-first": [suffixed_undo, base_undo], "base-first": [base_undo, suffixed_undo]}[order]
    for undo in chains:
        for cmd in _split_undo_chain(undo):
            assert cli.main(cmd[1:]) == 0
    capsys.readouterr()

    assert (pinned_home / ".polyctl" / "projects.json").read_bytes() == before


def test_add_with_key_refuses_conflicts_and_writes_nothing(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    p = _make_project(tmp_path, "p")
    q = _make_project(tmp_path, "q")
    assert cli.main(["-g", "projects", "add", str(p)]) == 0
    capsys.readouterr()

    reg = pinned_home / ".polyctl" / "projects.json"
    before = reg.read_bytes()
    events_before = len(_read_events_file(events_file))

    for argv in (
        ["-g", "projects", "add", str(q), "--key", "p"],
        ["-g", "projects", "add", str(q), "--key", "P"],
        ["-g", "projects", "add", str(p), "--key", "other"],
        ["-g", "projects", "add", str(q), "--key", "a/b"],
    ):
        assert cli.main(argv) == 2
        captured = capsys.readouterr()
        assert captured.err.startswith("polyctl projects add:")
        assert reg.read_bytes() == before
        assert len(_read_events_file(events_file)) == events_before

    assert cli.main(["-g", "projects", "add", str(p), "--key", "p"]) == 0
    out = capsys.readouterr().out
    assert "already registered: p" in out
    assert len(_read_events_file(events_file)) == events_before

    assert cli.main(["-g", "projects", "add", str(q), "--key", "q2", "--at", "100"]) == 0
    capsys.readouterr()
    assert A.project_registry()["q2"] == {"root": os.path.realpath(str(q)), "at": 100}
    assert _read_events_file(events_file)[-1]["undo"] == "polyctl -g projects forget q2"


@pytest.mark.parametrize("key", ["-dash", "-h", "--x"])
def test_forget_undo_without_at_and_with_dash_key(tmp_path, pinned_home, monkeypatch, capsys, key):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    proj = _make_project(tmp_path, key)
    real_root = os.path.realpath(str(proj))
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(
        json.dumps(
            {
                key: {
                    "root": real_root,
                    "state": "archived",
                    "tier": 2,
                    "managed": True,
                    "mode": "full",
                }
            },
            indent=1,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    old = A.registry_forget(key)
    assert old["root"] == real_root
    assert key not in A.project_registry()

    undo = _read_events_file(events_file)[-1]["undo"]
    commands = _split_undo_chain(undo)
    assert len(commands) == 5
    first = commands[0]
    assert f"--key={key}" in first
    assert not any(tok == "--at" or tok.startswith("--at=") for tok in first)
    for cmd in commands[1:]:
        assert cmd[:4] == ["polyctl", "-g", "projects", "set"]
        assert cmd[4:6] == ["--", key]

    assert cli.main(first[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    add_undo = _read_events_file(events_file)[-1]["undo"]

    for cmd in commands[1:]:
        assert cli.main(cmd[1:]) == 0
        assert "usage:" not in capsys.readouterr().out

    row = A.project_registry()[key]
    assert row["root"] == real_root
    assert isinstance(row["at"], int) and not isinstance(row["at"], bool)
    assert row["state"] == "archived"
    assert row["tier"] == 2
    assert row["managed"] is True
    assert row["mode"] == "full"

    A.registry_set_field(key, "install", "managed")
    unset_undo = _read_events_file(events_file)[-1]["undo"]
    unset_cmd = shlex.split(unset_undo)
    assert unset_cmd[4:6] == ["--", key]
    assert cli.main(unset_cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert "install" not in A.project_registry()[key]

    A.registry_set_field(key, "state", "done")
    set_undo = _read_events_file(events_file)[-1]["undo"]
    set_cmd = shlex.split(set_undo)
    assert set_cmd[4:6] == ["--", key]
    assert cli.main(set_cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert A.project_registry()[key]["state"] == "archived"

    A.registry_unset_field(key, "mode")
    restore_mode_undo = _read_events_file(events_file)[-1]["undo"]
    restore_mode_cmd = shlex.split(restore_mode_undo)
    assert restore_mode_cmd[4:6] == ["--", key]
    assert cli.main(restore_mode_cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert A.project_registry()[key]["mode"] == "full"

    add_undo_cmd = shlex.split(add_undo)
    assert add_undo_cmd[4:6] == ["--", key]
    assert cli.main(add_undo_cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert key not in A.project_registry()


def test_adopt_undo_handles_dash_keys_and_keeps_normal_keys_unchanged(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))

    tree = tmp_path / "adopt-tree"
    for name in ("-dash", "-h", "--x", "normal"):
        _make_project(tree, name, marker=True)

    added = A.registry_adopt(tree)
    assert {k for k, _ in added} == {"-dash", "-h", "--x", "normal"}

    events = _read_events_file(events_file)
    by_key = {ev["key"]: ev for ev in events}
    assert by_key["normal"]["undo"] == "polyctl -g projects forget normal"
    for k in ("-dash", "-h", "--x"):
        assert by_key[k]["undo"] == f"polyctl -g projects forget -- {k}"

    for ev in events:
        assert cli.main(shlex.split(ev["undo"])[1:]) == 0
        assert "usage:" not in capsys.readouterr().out
    assert A.project_registry() == {}


def test_key_of_two_dashes_is_refused_and_its_directory_gets_a_suffix(tmp_path, pinned_home, capsys):
    proj = _make_project(tmp_path, "--")
    real = os.path.realpath(str(proj))

    with pytest.raises(ValueError, match="invalid project key '--'"):
        A.registry_add(str(proj), key="--")
    assert cli.main(["-g", "projects", "add", str(proj), "--key=--"]) == 2
    assert "invalid project key '--'" in capsys.readouterr().err
    assert A.project_registry() == {}

    key, _, added = A.registry_add(str(proj))
    assert added is True
    assert key == f"---{hashlib.sha256(real.encode('utf-8')).hexdigest()[:8]}"
    assert A.project_registry()[key]["root"] == real

    assert cli.main(["-g", "projects", "forget", "--", key]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert A.project_registry() == {}


def test_a_directory_named_two_dashes_gets_a_suffix_on_first_use_and_its_forget_can_be_undone(
        tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))
    proj = _make_project(tmp_path, "--")
    real = os.path.realpath(str(proj))
    expected = f"---{hashlib.sha256(real.encode('utf-8')).hexdigest()[:8]}"

    assert A.next_project_key(str(proj)) == expected
    assert A.project_registry() == {}
    assert A.project_key(str(proj)) == expected
    before = A.project_registry()
    assert before[expected]["root"] == real

    assert cli.main(["-g", "projects", "forget", "--", expected]) == 0
    assert A.project_registry() == {}
    for cmd in _split_undo_chain(_read_events_file(events_file)[-1]["undo"]):
        assert cli.main(cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert A.project_registry() == before


def test_a_key_of_two_dashes_an_older_release_recorded_is_kept_until_a_person_forgets_it(
        tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))
    proj = _make_project(tmp_path, "--")
    real = os.path.realpath(str(proj))
    (proj / ".polyctl" / A.PROJECT_KEY_FILE).write_text(json.dumps({"key": "--", "root": real}), encoding="utf-8")
    row = {"root": real, "at": 100, "state": "archived", "tier": 2}
    reg = pinned_home / ".polyctl" / "projects.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps({"--": row}), encoding="utf-8")
    expected = f"---{hashlib.sha256(real.encode('utf-8')).hexdigest()[:8]}"

    assert A.project_key(str(proj)) == A.next_project_key(str(proj)) == "--"      # its files are under this name

    assert cli.main(["-g", "projects", "forget", "--", "--"]) == 0
    assert A.project_registry() == {}
    for cmd in _split_undo_chain(_read_events_file(events_file)[-1]["undo"]):
        assert cli.main(cmd[1:]) == 0
    assert "usage:" not in capsys.readouterr().out
    assert A.project_registry() == {expected: row}
    assert A.project_key(str(proj)) == expected


@pytest.mark.skipif(os.name == "nt", reason="Windows separates folders with a backslash")
def test_the_undo_of_a_key_that_is_still_refused_lets_add_choose_it(tmp_path, pinned_home, monkeypatch, capsys):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("POLYCTL_EVENTS", str(events_file))
    proj = _make_project(tmp_path, "a\\b")
    key = A.project_key(str(proj))
    A.registry_set_field(key, "tier", 3)
    before = A.project_registry()

    A.registry_forget(key)
    undo = _split_undo_chain(_read_events_file(events_file)[-1]["undo"])
    assert not any(token.startswith("--key") for token in undo[0])
    for cmd in undo:
        assert cli.main(cmd[1:]) == 0
    capsys.readouterr()
    assert A.project_registry() == before


def test_select_project_key_honors_and_filters_recorded_key(tmp_path):
    proj = _make_project(tmp_path, "api")
    real = os.path.realpath(str(proj))
    key_file = proj / ".polyctl" / A.PROJECT_KEY_FILE

    key_file.write_text(json.dumps({"key": "Custom-Api", "root": real}), encoding="utf-8")
    assert A._select_project_key(real, "api", set()) == "Custom-Api"
    assert A._select_project_key(real, "api", {"custom-api"}) == "api"
    assert A._select_project_key(real, "api", {"CUSTOM-API"}) == "api"

    key_file.write_text(json.dumps({"key": "Custom-Api", "root": str(tmp_path / "other")}), encoding="utf-8")
    assert A._select_project_key(real, "api", set()) == "api"

    for raw in ("{bad", "[]"):
        key_file.write_text(raw, encoding="utf-8")
        assert A._select_project_key(real, "api", set()) == "api"

    key_file.unlink()
    key_file.mkdir()
    assert A._select_project_key(real, "api", set()) == "api"
    key_file.rmdir()

    for bad_key in ("", ".", "..", "a/b", "a\\b", "a\nb", "a\rb", "a\x00b", "x" * 201, 123):
        key_file.write_text(json.dumps({"key": bad_key, "root": real}), encoding="utf-8")
        assert A._select_project_key(real, "api", set()) == "api"


def test_select_project_key_base_and_require_usable_base(tmp_path):
    proj = _make_project(tmp_path, "api")
    real = os.path.realpath(str(proj))
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()

    assert A._select_project_key(real, "api", set()) == "api"
    assert A._select_project_key(real, "..", set()) == ".."
    for bad_base in ("..", "a/b", "", "x" * 201):
        assert A._select_project_key(real, bad_base, set(), require_usable_base=True) == f"{bad_base}-{digest[:8]}"


def test_select_project_key_case_insensitive_prefix_ladder_and_suffix(tmp_path):
    proj = _make_project(tmp_path, "Api")
    real = os.path.realpath(str(proj))
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()

    held = {"API"}
    assert A._select_project_key(real, "Api", held) == f"Api-{digest[:8]}"

    held.add(f"API-{digest[:8].upper()}")
    assert A._select_project_key(real, "Api", held) == f"Api-{digest[:12]}"

    held.add(f"Api-{digest[:12]}")
    assert A._select_project_key(real, "Api", held) == f"Api-{digest[:16]}"

    held.add(f"API-{digest[:16].upper()}")
    assert A._select_project_key(real, "Api", held) == f"Api-{digest[:64]}"

    held.add(f"api-{digest}")
    assert A._select_project_key(real, "Api", held) == f"Api-{digest}-2"

    held.add(f"API-{digest.upper()}-2")
    assert A._select_project_key(real, "Api", held) == f"Api-{digest}-3"


def test_project_key_and_next_project_key_agree_on_basename_collision(tmp_path, pinned_home, monkeypatch):
    real_select = A._select_project_key
    calls = []

    def spy(real, base, held, *, require_usable_base=False):
        calls.append((real, base, require_usable_base))
        return real_select(real, base, held, require_usable_base=require_usable_base)

    monkeypatch.setattr(A, "_select_project_key", spy)

    first = _make_project(tmp_path / "work", "api")
    first_real = os.path.realpath(str(first))
    second = _make_project(tmp_path / "personal", "api")
    assert A.project_key(str(first)) == "api"
    assert calls == [(first_real, "api", True)]
    assert json.loads((first / ".polyctl" / A.PROJECT_KEY_FILE).read_text(encoding="utf-8")) == {
        "key": "api",
        "root": first_real,
    }

    calls.clear()
    second_real = os.path.realpath(str(second))
    predicted = A.next_project_key(str(second))
    assert calls == [(second_real, "api", True)]
    assert not (second / ".polyctl" / A.PROJECT_KEY_FILE).exists()
    assert second_real not in {row.get("root") for row in A.project_registry().values()}
    assert A._choose_registry_key(A.project_registry(), second_real) == predicted
    assert calls[-1] == (second_real, "api", True)

    actual = A.project_key(str(second))
    digest = hashlib.sha256(second_real.encode("utf-8")).hexdigest()
    assert actual == predicted == f"api-{digest[:8]}"
    assert calls[-1] == (second_real, "api", True)
    assert json.loads((second / ".polyctl" / A.PROJECT_KEY_FILE).read_text(encoding="utf-8")) == {
        "key": actual,
        "root": second_real,
    }

    calls.clear()
    third = _make_project(tmp_path / "extra", "api")
    third_real = os.path.realpath(str(third))
    (third / ".polyctl" / A.PROJECT_KEY_FILE).write_text(
        json.dumps({"key": "api-custom", "root": third_real}),
        encoding="utf-8",
    )
    assert A.next_project_key(str(third)) == "api-custom"
    assert third_real not in {row.get("root") for row in A.project_registry().values()}
    assert A._choose_registry_key(A.project_registry(), third_real) == "api-custom"
    assert A.project_key(str(third)) == "api-custom"
    assert calls == [
        (third_real, "api", True),
        (third_real, "api", True),
        (third_real, "api", True),
    ]
