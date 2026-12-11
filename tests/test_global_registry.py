import json
import os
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


def _read_events(home):
    path = home / ".polyctl" / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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
