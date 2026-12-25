"""`polyctl gain` reads every store it shows, and names the ones it cannot (GAIN)."""
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from types import SimpleNamespace

from polyctl import cli, lib as A
from tests.test_evidence import FakeGh


def _review(root, name, verdict, slice_id, digest="sha256:c1"):
    evidence = {"kind": "index-candidate", "candidate": {"digest": digest}, "slice": slice_id,
                "authorizable": True}
    A.record_review(root, name, f"VERDICT: {verdict}\n".encode(), evidence, verdict, reviewer="reviewer-1")


def _stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _turn(records, start, usage, *calls):
    records.append({"timestamp": _stamp(start), "payload": {"type": "turn_start"}})
    for name, args in calls:
        records.append({"timestamp": _stamp(start + 1),
                        "payload": {"type": "tool_call", "toolName": name, "args": args}})
    records.append({"payload": {"type": "usage_summary",
                                "promptTurnSummaries": [{"usage": usage, "unit": "credit"}]}})
    records.append({"payload": {"type": "turn_end"}})


def _landed(project):
    root = project["root"]
    _review(root, "r1.md", "APPROVED", "S1")
    size = {"paths": 1, "kinds": {kind: {"paths": 0, "added": 0, "deleted": 0}
                                  for kind in ("product", "tests", "fixtures", "generated", "deletion")}}
    size["kinds"]["product"] = {"paths": 1, "added": 120, "deleted": 30}
    A.record_verification(root, {"id": "V-1", "at": 1, "passed": True, "candidate": {"digest": "sha256:c1"},
                                 "candidate_size": size})
    A.record_authority(root, True, [], "sha256:t", "V-1", "C-1", review="r1.md",
                       candidate={"digest": "sha256:c1"}, scope={})
    subprocess.run([A.git_binary(), "-c", "core.hooksPath=", "commit", "--allow-empty", "-m",
                    "land\n\nPolyctl-Grant: C-1"], cwd=root, check=True, capture_output=True)
    path = os.path.join(root, ".polyctl", "board.md")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = text.replace("## queued\n", "## queued\n\n- [S2] waiting · needs: S1\n", 1)
    text = text.rstrip("\n") + "\n- [F1] fix what S1 landed · fixes: S1\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _evidence(root, tmp_path, monkeypatch, commit, now=None):
    gh = FakeGh(tmp_path, monkeypatch, root=root)
    gh.add_run("39026620122", commit=commit, platform="windows")
    A.record_platform_run(root, platform="windows", run="39026620122",
                          at=int(FIXED_NOW if now is None else now) - 60)


FIXED_NOW = datetime(2026, 6, 15, 12, 0).timestamp()


def _freeze_clock(monkeypatch, now=FIXED_NOW):
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: now, strftime=time.strftime,
                                                     localtime=time.localtime))


def _make_project(tmp_path, name):
    root = tmp_path / name
    root.mkdir()
    git = A.git_binary()
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    (root / ".polyctl-project").write_bytes(b"polyctl-project-v1\n")
    subprocess.run([git, "add", ".polyctl-project"], cwd=root, check=True)
    subprocess.run([git, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "core.hooksPath=",
                    "commit", "-q", "-m", "init"], cwd=root, check=True)
    (root / ".polyctl").mkdir()
    (root / ".polyctl" / "ledger").mkdir()
    cfg = {"project": name, "mailbox": "agent-mail", "reviews": "semantic-review",
           "implementer": {"adapter": "kiro", "session": "s1", "name": "kiro"},
           "architect": {"name": "fable", "argv": ["claude", "-p", "{prompt}"]}}
    (root / ".polyctl" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (root / ".polyctl" / "board.md").write_text(
        "# Board\n\n## running\n\n## blocked\n\n## queued\n\n## inbox\n\n## verified\n\n## done\n",
        encoding="utf-8")
    (root / "agent-mail").mkdir()
    (root / "semantic-review").mkdir()
    return dict(cfg, root=str(root))


def _transcript(tmp_path, monkeypatch, now):
    records = []
    _turn(records, now - 3600, 4.0, ("fs_read", {"path": "src/a.py"}))
    _turn(records, now - 60, 2.0, ("fs_write", {"path": "src/a.py", "text": "x = 1"}))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    monkeypatch.setattr(A, "session_paths", lambda cfg: (str(transcript), None))


def _args(**overrides):
    values = dict(all=False, since=None, days=14, slices=False, json=False, sources=False, quota=False)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_gain_reads_slices_spend_reviews_and_evidence_from_their_stores(project, tmp_path, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    root = project["root"]
    first = subprocess.run([A.git_binary(), "rev-parse", "HEAD"], cwd=root, check=True,
                           capture_output=True, text=True).stdout.strip()
    _evidence(root, tmp_path, monkeypatch, first)
    _landed(project)
    _transcript(tmp_path, monkeypatch, FIXED_NOW)

    assert cli.cmd_gain(project, _args(slices=True, sources=True)) == 0

    out = capsys.readouterr().out
    assert "polyctl gain" in out and "1 landed" in out
    assert "APPROVED" in out and "150 product lines" in out
    assert "6 credit in 2 turns" in out and "2 tool calls" in out
    assert "windows green" in out and "1 commit(s) behind HEAD" in out
    assert "queued 1" in out and "done 1" in out
    # The file is named as the platform writes its paths: os.path.join, as cli_gain builds it (WINDOWS-TESTS-10).
    assert os.path.join(".polyctl", "ledger", "platform-runs.jsonl") in out and "transcript:" in out
    assert "06-15" in out


def test_gain_json_is_one_document_of_the_same_numbers(project, tmp_path, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    _landed(project)
    _evidence(project["root"], tmp_path, monkeypatch,
              subprocess.run([A.git_binary(), "rev-parse", "HEAD"], cwd=project["root"],
                             check=True, capture_output=True, text=True).stdout.strip())
    _transcript(tmp_path, monkeypatch, FIXED_NOW)

    assert cli.cmd_gain(project, _args(json=True)) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["project"] == "proj"
    assert payload["slices"]["slices"] == 1 and payload["slices"]["defects_pct"] == 100
    assert payload["reviews"]["approved"] == 1 and payload["reviews"]["reviewers"] == 1
    assert payload["spend"]["total"] == 6 and payload["spend"]["turns"] == 2
    assert payload["board"]["queued"] == 1
    assert payload["evidence"][0]["platform"] == "windows"
    assert payload["daily"][-1]["date"] == "2026-06-15"
    assert payload["daily"][-1]["spend"] == 6.0
    assert not any(isinstance(value, str) and "\x1b[" in value for value in json.dumps(payload).split('"'))


def test_gain_names_an_adapter_that_declares_no_account_rather_than_guessing(project, monkeypatch, capsys):
    monkeypatch.setattr(A, "implementer_adapter_id", lambda cfg: "kiro")
    monkeypatch.setattr(A, "usage_api", lambda adapter_id: {})
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))

    assert cli.cmd_gain(project, _args(quota=True)) == 0

    out = capsys.readouterr().out
    assert "kiro: its adapter declares no account lookup polyctl can run" in out
    assert "% used" not in out


def test_gain_says_what_is_absent_instead_of_showing_zero(project, monkeypatch, capsys):
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))
    assert cli.cmd_gain(project, _args()) == 0

    out = capsys.readouterr().out
    assert "no landed slice in this window" in out
    assert "no review recorded in this window" in out
    assert "no implementer turn in this window" in out
    assert "no platform run recorded" in out


def test_gain_validates_the_evidence_chain_and_shows_whether_a_run_still_vouches(
    project, tmp_path, monkeypatch, capsys
):
    """LANE-EVIDENCE, from the review: `polyctl gain` read platform-runs.jsonl as raw lines, so a stale or unplaced run
    still printed as green and a chained row edited after recording still printed as green while `polyctl evidence show`
    and `polyctl doctor --check` refused the broken chain."""
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))
    root = project["root"]
    first = subprocess.run([A.git_binary(), "rev-parse", "HEAD"], cwd=root, check=True,
                           capture_output=True, text=True).stdout.strip()
    gh = FakeGh(tmp_path, monkeypatch, root=root)
    gh.add_run("1", commit=first, platform="windows")
    gh.add_run("2", commit=first, platform="windows")
    A.record_platform_run(root, platform="windows", run="1", at=100)
    A.record_platform_run(root, platform="windows", run="2", at=100)
    subprocess.run([A.git_binary(), "-c", "core.hooksPath=", "commit", "--allow-empty", "-m", "move"],
                   cwd=root, check=True, capture_output=True)
    strict = dict(project, evidence={"max_commits_behind": 0})

    assert cli.cmd_gain(strict, _args()) == 0
    out = capsys.readouterr().out
    assert "windows stale" in out and "windows green" not in out

    ledger = os.path.join(root, A.PLATFORM_RUNS_FILE)
    with open(ledger, encoding="utf-8") as fh:
        text = fh.read()
    with open(ledger, "w", encoding="utf-8") as fh:
        fh.write(text.replace('"suite":"full"', '"suite":"tampered"', 1))

    assert cli.cmd_gain(project, _args()) == 0
    out = capsys.readouterr().out
    assert "cannot read .polyctl/ledger/platform-runs.jsonl" in out and "broken hash chain" in out
    assert "windows green" not in out


def test_gain_all_totals_across_two_projects_in_text_and_json(project, tmp_path, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    second = _make_project(tmp_path, "proj2")
    _landed(project)
    _landed(second)

    r1 = []
    _turn(r1, FIXED_NOW - 3600, 4.0, ("fs_read", {"path": "src/a.py"}))
    _turn(r1, FIXED_NOW - 60, 2.0, ("fs_write", {"path": "src/a.py", "text": "x = 1"}))
    t1 = tmp_path / "t1.jsonl"
    t1.write_text("".join(json.dumps(record) + "\n" for record in r1), encoding="utf-8")

    r2 = []
    _turn(r2, FIXED_NOW - 120, 10.0, ("fs_read", {"path": "src/b.py"}))
    t2 = tmp_path / "t2.jsonl"
    t2.write_text("".join(json.dumps(record) + "\n" for record in r2), encoding="utf-8")

    paths = {os.path.realpath(project["root"]): str(t1), os.path.realpath(second["root"]): str(t2)}
    monkeypatch.setattr(A, "session_paths", lambda cfg: (paths.get(os.path.realpath(cfg["root"])), None))
    monkeypatch.setattr(A, "recall_roots",
                        lambda root=None: [("proj", project["root"]), ("proj2", second["root"])])

    assert cli.cmd_gain(project, _args(all=True)) == 0
    out = capsys.readouterr().out
    assert "polyctl gain · proj" in out
    assert "polyctl gain · proj2" in out
    assert any("total" in line and "2 slice(s) · 16 spent in 3 turn(s)" in line for line in out.splitlines())

    assert cli.cmd_gain(project, _args(all=True, json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["project"] for row in payload["projects"]] == ["proj", "proj2"]
    assert payload["total"] == {"slices": 2, "spend": 16, "turns": 3}


def test_gain_all_total_row_is_bold_on_a_terminal_and_plain_under_no_color_and_in_json(
        project, tmp_path, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    second = _make_project(tmp_path, "proj2")
    _landed(project)
    _landed(second)
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))
    monkeypatch.setattr(A, "recall_roots",
                        lambda root=None: [("proj", project["root"]), ("proj2", second["root"])])
    monkeypatch.setattr(A, "terminal", lambda stream=None: True)
    monkeypatch.delenv("NO_COLOR", raising=False)

    def total_row(out):
        [row] = [line for line in out.splitlines() if "2 slice(s) · " in line]
        return row

    assert cli.cmd_gain(project, _args(all=True)) == 0
    assert total_row(capsys.readouterr().out).startswith("\x1b[1mtotal\x1b[0m ")
    assert cli.cmd_gain(project, _args(all=True, json=True)) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\\u001b" not in out and json.loads(out)["total"]["slices"] == 2

    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.cmd_gain(project, _args(all=True)) == 0
    out = capsys.readouterr().out
    assert total_row(out).startswith("total ") and "\x1b" not in out


def test_gain_all_reports_unreadable_second_project_without_aborting_first(project, tmp_path, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    _landed(project)
    _transcript(tmp_path, monkeypatch, FIXED_NOW)
    monkeypatch.setattr(A, "recall_roots",
                        lambda root=None: [("proj", project["root"]), ("broken", str(tmp_path / "broken"))])

    def _bad_load_config(root, record=True):
        raise RuntimeError("corrupt config")

    monkeypatch.setattr(A, "load_config", _bad_load_config)

    assert cli.cmd_gain(project, _args(all=True)) == 0
    out = capsys.readouterr().out
    assert "polyctl gain · proj" in out and "1 landed" in out
    assert "polyctl gain · broken" in out
    assert "cannot read this project: RuntimeError: corrupt config" in out
    assert any("total" in line and "1 slice(s) · 6 spent in 2 turn(s)" in line for line in out.splitlines())

    assert cli.cmd_gain(project, _args(all=True, json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["projects"][0]["slices"]["slices"] == 1
    assert payload["projects"][1]["error"] == "RuntimeError: corrupt config"
    assert payload["total"] == {"slices": 1, "spend": 6, "turns": 2}


def test_gain_reports_store_read_errors_for_slices_reviews_and_spend(project, monkeypatch, capsys):
    _freeze_clock(monkeypatch)
    monkeypatch.setattr(A, "slice_outcomes", lambda *a, **kw: (_ for _ in ()).throw(OSError("slices unreadable")))
    monkeypatch.setattr(A, "review_ledger_path", lambda *a, **kw: (_ for _ in ()).throw(ValueError("reviews broken")))
    monkeypatch.setattr(A, "turn_costs", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("transcript timed out")))

    assert cli.cmd_gain(project, _args()) == 0
    out = capsys.readouterr().out
    assert "cannot read the ledgers: OSError: slices unreadable" in out
    assert "cannot read the review ledger: ValueError: reviews broken" in out
    assert "cannot read the transcript: TimeoutError: transcript timed out" in out

    assert cli.cmd_gain(project, _args(json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["slices"] is None and payload["slices_error"] == "OSError: slices unreadable"
    assert payload["reviews"] is None and payload["reviews_error"] == "ValueError: reviews broken"
    assert payload["spend"] is None and payload["spend_error"] == "TimeoutError: transcript timed out"


def test_gain_formatting_helpers_handle_none_large_counts_and_zero_total():
    assert cli._gain_number(None) == "—"
    assert cli._gain_number(0) == "0"
    assert cli._gain_number(1_204) == "1,204"
    assert cli._gain_number(10_000) == "10k"
    assert cli._gain_number(42_000) == "42k"
    assert cli._gain_number(1_000_000) == "1.00M"
    assert cli._gain_number(1_820_000) == "1.82M"
    assert cli._gain_hours(None) == "—"
    assert cli._gain_hours(2.5) == "2.5h"
    assert cli._gain_share(5, 0) == 0
    assert cli._gain_share(1, 4) == 25
