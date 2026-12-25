"""A reviewer is held to who wrote the staged candidate, never to the implementer role (FAB-4945).

polyctl decided "another model family" by comparing the reviewer with the configured implementer. With Qwen in that role
and DeepSeek as the reviewer, DeepSeek reviewed the branch DeepSeek had written, and the record said another family
had read it. Whoever hands a candidate over now states who wrote it; the statement is recorded for exactly those
bytes with who made it, every stated family is held to, and with none stated no review is called independent: a
warning for one release, a refusal after it.
"""
import json
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, matrix as M, settings as S, tiers as T, watchdog
from tests.test_capability_matrix import _strict_config
from tests.test_catchup_ready import _catchup, _marking
from tests.test_review_chain import _args, _fake, _repo_with_change
from tests.test_review_submit import _args as _submit_args
from tests.test_review_tiers import APPROVED, _artefact, _commit_ok, _plain, _rows, _running, _same_family, _write

KEY = "review.unstated_author"
SHIPPED = S.SETTINGS[KEY].default


@pytest.fixture(autouse=True)
def _nobody_in_particular_and_only_warned(monkeypatch):
    """No agent's environment, and the default this release ships, whatever a later one does: each test of the other
    position says so."""
    monkeypatch.setitem(S.SETTINGS, KEY, S.SETTINGS[KEY]._replace(default="warn"))
    for name in ("POLYCTL_ROLE", *A.AGENT_HARNESS_ENV):
        monkeypatch.delenv(name, raising=False)


def _reviewers(project, tmp_path, *families, role="qwen"):
    """The implementer role in one family and a chain of reviewers in others, each leaving a mark when it runs."""
    marks = [tmp_path / f"ran-{family}" for family in families]
    first, *rest = [{"id": f"r-{family}", "family": family, "argv": _marking(mark, *APPROVED)}
                    for family, mark in zip(families, marks)]
    cfg = _write(project["root"], dict(project, implementer={"adapter": "qwen", "session": "s-17", "family": role},
                                       reviewer=dict(first, fallbacks=rest)))
    return cfg, marks


def _review(cfg, *authors, **given):
    args = _args(authors=list(authors) or None, **given)
    return cli.cmd_review(cfg, args), args


def _a_person_at_a_terminal(monkeypatch):
    monkeypatch.setattr(A, "_login_and_terminal", lambda: ("ada", True))


def _says_refuse(monkeypatch):
    """The next release: the one constant changed, and nothing else."""
    monkeypatch.setitem(S.SETTINGS, KEY, S.SETTINGS[KEY]._replace(default="refuse"))


# ---- K1, K3: held to every stated author ---------------------------------------------------------------------

def test_the_authors_family_does_not_review_it_whatever_the_role_says_and_the_next_reviewer_does(
        project, tmp_path, monkeypatch, capsys):
    _repo_with_change(project["root"])
    cfg, (deepseek, openai) = _reviewers(project, tmp_path, "deepseek", "openai")

    assert _review(cfg, "deepseek,model=v4,tool=opencode")[0] == 0

    out = _plain(capsys)
    assert not deepseek.exists() and openai.exists()
    assert "reviewer r-deepseek not run: it declares the author's model family (deepseek)" in out
    (row,) = _rows(project["root"])
    assert (row["reviewer"], row["tier"]) == ("r-openai", T.INDEPENDENT)
    assert row["authorship"]["authors"] == [{"family": "deepseek", "model": "v4", "tool": "opencode"}]
    body = _artefact(cfg, row)
    assert "- tier: another model family" in body and "the primary reviewer may not review this author's work" in body
    assert re.search(r"^- author: deepseek,model=v4,tool=opencode - stated, not proven, by login ", body, re.M)

    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "author deepseek,model=v4,tool=opencode (stated, not proven)" in out and "warning" not in out


def test_the_roles_family_may_review_what_a_person_says_another_family_wrote(project, tmp_path, monkeypatch, capsys):
    _repo_with_change(project["root"])
    cfg, (qwen,) = _reviewers(project, tmp_path, "qwen")
    assert _review(cfg)[0] == 2                                        # with no author stated the role is the guess
    assert _review(cfg, "anthropic")[0] == 2 and not qwen.exists()     # and an agent's word does not take it away
    _a_person_at_a_terminal(monkeypatch)
    assert _review(cfg, "anthropic")[0] == 0 and qwen.exists()
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0


def test_a_candidate_of_two_families_is_reviewed_by_neither(project, tmp_path, capsys):
    _repo_with_change(project["root"])
    cfg, (deepseek, qwen, openai) = _reviewers(project, tmp_path, "deepseek", "qwen", "openai")

    assert _review(cfg, "deepseek", "qwen")[0] == 0

    assert not deepseek.exists() and not qwen.exists() and openai.exists()
    assert A.authorship_families(_rows(project["root"])[-1]["authorship"]) == ["deepseek", "qwen"]


@pytest.mark.parametrize("action", [None, "submit"])
def test_with_no_reviewer_left_nothing_starts_and_each_reason_is_named(project, tmp_path, monkeypatch, capsys, action):
    root = project["root"]
    _repo_with_change(root)
    cfg, marks = _reviewers(project, tmp_path, "deepseek", "qwen")
    monkeypatch.setattr(cli, "_spawn_review_run", lambda *args: pytest.fail("a run was started"))

    assert cli.cmd_review(cfg, _submit_args(action=action, authors=["deepseek", "qwen"])) == 2

    out = _plain(capsys)
    assert "r-deepseek: it declares the author's model family (deepseek)" in out
    assert "r-qwen: it declares the author's model family (qwen)" in out and "polyctl person-review" in out
    assert not any(mark.exists() for mark in marks) and _rows(root) == [] and cli._review_states(root) == []
    # What was stated is held to all the same: leaving --author out the second time lets nobody of those families in.
    assert _review(cfg)[0] == 2 and not any(mark.exists() for mark in marks)


def test_a_reviewer_that_declares_no_family_is_not_shown_to_be_another(project, tmp_path, capsys):
    _repo_with_change(project["root"])
    cfg = dict(project, reviewer={"id": "r1", "argv": _marking(tmp_path / "ran", *APPROVED)})
    assert _review(cfg, "openai")[0] == 2
    assert "declares no model family" in _plain(capsys) and not (tmp_path / "ran").exists()


# ---- K2: nobody stated an author ------------------------------------------------------------------------------

def test_an_unstated_author_is_never_another_model_family_and_only_warned_about_for_one_release(
        project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    _running(root, "[S1] a slice")
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")

    assert _review(cfg)[0] == 0 and openai.exists()

    out = _plain(capsys)
    assert T.LABELS[T.INDEPENDENT] not in out + _artefact(cfg, _rows(root)[0])
    warned = "author not established: nobody stated which model family wrote slice S1, written in session s-17"
    assert warned in out and "a later version of polyctl refuses it" in out and "polyctl review --author <family>" in out
    (row,) = _rows(root)
    body = _artefact(cfg, row)
    assert row["tier"] == T.UNESTABLISHED and row["authorship"]["state"] == A.AUTHOR_NOT_ESTABLISHED
    assert "- tier: author not established" in body
    assert "- author: not established; the implementer role names qwen, which is a guess" in body

    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "GRANTED" in out and warned in out and "tier author not established" in out
    assert A.latest_authority_decision(root)["authorship"]["state"] == A.AUTHOR_NOT_ESTABLISHED
    assert SHIPPED == S.UNSTATED_AUTHOR_DEFAULT == "warn"                # the next release changes this one word


def test_the_next_release_refuses_an_unstated_author_by_the_one_default(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    assert _review(cfg)[0] == 0                                         # reviewed while it only warned
    openai.unlink()
    _says_refuse(monkeypatch)

    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 1 and "author not established" in out and "polyctl review --author <family>" in out
    assert "GRANTED" not in out and A.latest_authority_decision(root)["granted"] is False
    spawned = []
    monkeypatch.setattr(cli, "_spawn_review_run", lambda _, rid: spawned.append(rid))
    assert _review(cfg)[0] == 2 and cli.cmd_review(cfg, _submit_args(action="submit")) == 2
    assert not openai.exists() and spawned == []                        # no reviewer's time is spent on it

    assert _review(cfg, "google")[0] == 0 and openai.exists()
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0


# ---- a review is held to every reviewer that answered part of it ------------------------------------------------

def _answered_in_sections(project, tmp_path, monkeypatch, first, second, **config):
    """A review of two sections: the primary answers the first and then is gone, and its fallback answers the second."""
    root = project["root"]
    _repo_with_change(root)
    monkeypatch.setattr(cli, "review_sections", lambda *a: ([{"name": "first", "question": "a?"},
                                                             {"name": "second", "question": "b?"}], None))
    once = tmp_path / "answered-once"
    script = (f"import os; gone = os.path.exists({str(once)!r}); open({str(once)!r}, 'w').write('x'); "
              "gone and os._exit(17); " + "; ".join(f"print({line!r})" for line in APPROVED))
    primary = {"id": f"r-{first['family']}", "argv": [sys.executable, "-c", script, "{prompt}"], **first}
    fallback = {"id": f"r-{second['family']}-2", "argv": _marking(tmp_path / "second", *APPROVED), **second}
    return _write(root, dict(project, implementer={"adapter": "qwen", "session": "s-17", "family": "qwen"},
                             reviewer=dict(primary, fallbacks=[fallback]), **config))


def test_an_authors_family_that_answered_one_section_never_passes_for_another_family(
        project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    cfg = _answered_in_sections(project, tmp_path, monkeypatch, {"family": "deepseek"}, {"family": "openai"})
    assert _review(cfg)[0] == 0                                         # nobody said who wrote it
    (row,) = _rows(root)
    assert row["reviewer"] == "r-openai-2" and row["tier"] == T.UNESTABLISHED
    assert [each["route"] for each in A.review_evidence(_artefact(cfg, row))["sections"]] == ["r-deepseek", "r-openai-2"]
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "deepseek"}])

    code, out = _commit_ok(cfg, monkeypatch, capsys)

    assert code == 1 and "GRANTED" not in out
    assert "r-deepseek answered part of it, and it declares the author's model family (deepseek)" in out

    # Another family written into the configuration since is no other reviewer.
    renamed = json.loads(json.dumps(cfg))
    renamed["reviewer"]["family"] = "google"
    code, out = _commit_ok(renamed, monkeypatch, capsys)
    assert code == 1 and "r-deepseek declared the author's model family (deepseek) when it reviewed" in out

    assert _review(cfg)[0] == 0                                         # held to the statement, the fallback asks it all
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "author deepseek" in out


def test_a_review_stands_in_the_weakest_tier_of_those_that_answered_it(project, tmp_path, monkeypatch, capsys):
    A.record_opt_in(project["root"], "review.same_family", "labeled", "A. Person")
    cfg = _answered_in_sections(project, tmp_path, monkeypatch, {"family": "deepseek", "model": "b"}, {"family": "openai"},
                                review={"same_family": "labeled"})
    assert _review(cfg, "deepseek,model=a")[0] == 0
    (row,) = _rows(project["root"])
    assert row["reviewer"] == "r-openai-2" and row["tier"] == T.SAME_FAMILY
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and T.SAME_FAMILY_LABEL in out


def test_a_matrix_review_answered_in_part_by_the_authors_family_grants_nothing(project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _strict_config(project)
    monkeypatch.setattr(cli, "review_sections", lambda *a: ([{"name": "first", "question": "a?"},
                                                             {"name": "second", "question": "b?"}], None))
    chain, asked = cli._invoke_reviewer_chain, []

    def first_is_gone_after_one(root, routes, *args, **kw):
        asked.append(1)
        found = chain(root, routes if len(asked) == 1 else routes[1:], *args, **kw)
        return found if len(asked) == 1 else dict(found, used_position=1, chain=routes,
                                                  labels={1: found["labels"][0]})

    monkeypatch.setattr(cli, "_invoke_reviewer_chain", first_is_gone_after_one)
    assert _review(cfg)[0] == 0
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "review-family"}])
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 1 and "binding.primary answered part of it, and may not review this candidate: same model family as " \
                         "the author" in out


def test_a_reviewer_configured_with_no_id_is_known_again_by_its_program(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _write(root, dict(project, implementer={"adapter": "kiro", "family": "qwen"},
                            reviewer={"family": "openai", "argv": _marking(tmp_path / "ran", *APPROVED)}))
    assert _review(cfg, "google")[0] == 0 and _commit_ok(cfg, monkeypatch, capsys)[0] == 0
    # Two of one program are told apart by nothing, so neither is taken for the one that answered.
    cfg["reviewer"]["fallbacks"] = [dict(cfg["reviewer"], family="google")]
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 1 and "declares no model family" in out


# ---- a statement polyctl's own record contradicts ----------------------------------------------------------------

@pytest.mark.parametrize("implementer, reviewer", [
    ({"model": "coder"}, {"model": "Coder"}),                                       # the same model
    ({"adapter": "qwen"}, {"argv": ["qwen", "-p", "{prompt}"]}),                    # one program, and no model named
    ({"adapter": "qwen", "model": "coder"}, {"argv": ["qwen", "-p", "{prompt}"]}),
    ({"actor": "q1"}, {"actor": "q1"}),
])
def test_no_agents_statement_lets_the_implementer_review_and_a_persons_does(
        project, monkeypatch, capsys, implementer, reviewer):
    root = project["root"]
    _repo_with_change(root)
    route = dict({"id": "r-qwen", "family": "qwen", "argv": _fake("\n".join(APPROVED))}, **reviewer)
    cfg = _write(root, dict(project, implementer=dict({"adapter": "kiro", "session": "s-17", "family": "qwen"}, **implementer),
                            reviewer=route))
    monkeypatch.setattr(cli, "_invoke_reviewer_chain", lambda root, chain, *a, **kw: {
        "used": chain[0], "used_position": 0, "failures": {}, "labels": {0: "r-qwen"}, "chain": chain,
        "attempt": {"ok": True, "out": "\n".join(APPROVED), "binary": "stand-in"}})

    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    assert _review(cfg, "openai")[0] == 2 and _rows(root) == []
    out = _plain(capsys)
    assert ("it is the configured implementer, the same actor, and" if "actor" in reviewer
            else "it declares the implementer's model family (qwen), and") + " no person stated that another wrote" in out
    monkeypatch.delenv("POLYCTL_ROLE")
    assert _review(cfg, "openai")[0] == 2                               # no terminal: not shown to be a person's either

    _a_person_at_a_terminal(monkeypatch)
    assert _review(cfg, "openai")[0] == 0
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "contradiction the author stated, openai, does not include qwen" in out


# ---- a false statement never opens what silence keeps closed ---------------------------------------------------

@pytest.mark.parametrize("implementer, reviewer", [
    ({"family": "anthropic", "model": "opus"}, {"family": "anthropic", "model": "claude-opus-5-5"}),          # an alias
    ({"family": "deepseek", "model": "deepseek/deepseek-v4"}, {"family": "deepseek", "model": "deepseek-v4"}),  # its provider
    ({"family": "qwen", "model": "coder"}, {"family": "qwen"}),                      # a wrapper that names no model
    ({"family": "qwen"}, {"family": "qwen"}),
    ({"model": "coder"}, {"family": "qwen", "model": "coder"}),                      # the role names no family
    ({"model": "opus"}, {"family": "anthropic", "model": "claude-opus-5-5"}),
    ({"adapter": "claude-code", "model": "opus"}, {"family": "anthropic", "model": "claude-opus-5-5"}),        # its adapter does
    ({"family": "gemini"}, {"family": "google"}),                                    # one family under two names
])
def test_an_agents_statement_lets_in_nobody_that_the_implementer_role_keeps_out(
        project, tmp_path, monkeypatch, capsys, implementer, reviewer):
    root, ran = project["root"], tmp_path / "ran"
    _repo_with_change(root)
    cfg = _write(root, dict(project, implementer=dict({"adapter": "kiro", "session": "s-17"}, **implementer),
                            reviewer=dict({"id": "r1", "argv": _marking(ran, *APPROVED)}, **reviewer)))
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")

    assert _review(cfg, "openai")[0] == 2 and not ran.exists() and _rows(root) == []

    out = _plain(capsys)
    assert "polyctl review --author in their own terminal" in out and "another model family" not in out.split("Ways forward")[0]
    # A person who says so is believed, as the only one who can know: at a terminal, with no agent and no role behind them.
    monkeypatch.delenv("POLYCTL_ROLE")
    _a_person_at_a_terminal(monkeypatch)
    assert _review(cfg, "openai")[0] == 0 and ran.exists()
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0


def test_the_role_that_counts_is_the_one_held_when_the_statement_was_made(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (qwen,) = _reviewers(project, tmp_path, "qwen")
    assert _review(cfg, "openai")[0] == 2
    moved = _write(root, dict(cfg, implementer={"adapter": "kiro", "session": "s2", "family": "google"}))
    assert _review(moved)[0] == 2 and not qwen.exists()                 # moving the role on lets its old family in no more
    assert "it declares the implementer's model family (qwen)" in _plain(capsys)


def test_a_role_whose_family_nobody_can_name_lets_nobody_review_on_an_agents_word(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    unnamed = _write(root, dict(cfg, implementer={"adapter": "kiro"}))
    assert _review(unnamed, "google")[0] == 2 and not openai.exists()
    assert "write `family` in the implementer block" in _plain(capsys)


def test_with_nobody_in_the_implementer_role_the_statement_stands_alone(project, tmp_path):
    root = project["root"]
    _repo_with_change(root)
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    nobody = _write(root, {key: value for key, value in cfg.items() if key != "implementer"})
    assert _review(nobody, "google")[0] == 0 and openai.exists()
    assert _rows(root)[-1]["tier"] == T.INDEPENDENT


@pytest.mark.parametrize("one, other, same", [
    ("opus", "claude-opus-5-5", True), ("Opus", "opus", True), ("openrouter/deepseek/deepseek-v4", "deepseek-v4", True),
    ("claude-opus-5.5", "claude-opus-5-5", True), ("claude-opus-5-5[1m]", "claude-opus-5-5", True),
    ("claude-opus-5-5@20261101", "claude-opus-5-5-20261101", True), ("qwen4-coder:free", "qwen/qwen4-coder", True),
    ("deepseek-v4", "deepseek-v4-lite", False), ("gpt-6.3", "gpt-6.3-astra", False), ("opus", "claude-sonnet-5", False),
    ("model-a", "model-b", False),
])
def test_one_model_written_two_ways_is_no_second_model(one, other, same):
    for reviewer, author in ((one, other), (other, one)):
        route = {"family": "f", "declared": "f", "model": reviewer}
        role = {"known": True, "family": "f", "declared": "f", "model": author}
        for subject in (role, {"stated": [{"family": "f", "model": author}]}, {"stated": [{"family": "x"}], "implementers": [role]}):
            tier, refused = T.tier(route, subject, same_family=True)
            assert (tier, bool(refused)) == ((None, True) if same else (T.SAME_FAMILY, False)), (subject, refused)


def test_a_matrix_keeps_the_implementers_family_out_until_a_person_states_the_author(project):
    cfg = _strict_config(project, primary_family="writer-family")
    stated = [{"family": "openai"}]
    for argument in ("writer-runtime-v1", "writer-runtime-v2"):         # its own model, and another of its family
        cfg["capability_matrix"]["models"]["model.primary"]["argument"] = argument
        primary, fallback = M.resolve(cfg, stated=stated)["reviewers"]
        assert primary["ineligible_reason"] == "same model family as implementer" and fallback["eligible"]
        assert M.resolve(cfg, stated=stated, implementers=[])["reviewers"][0]["tier"] == T.INDEPENDENT
    assert M.resolve(cfg, stated=stated, same_family=True)["reviewers"][0]["tier"] == T.SAME_FAMILY
    cfg["reviewer"]["fallbacks"] = []
    with pytest.raises(M.MatrixError, match="a person, in their own terminal, stated"):
        M.resolve(cfg, stated=stated)


def test_a_statement_against_the_role_on_record_is_said_and_recorded_everywhere(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (openai, _) = _reviewers(project, tmp_path, "openai", "deepseek")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    monkeypatch.setenv(A.AGENT_HARNESS_ENV[0], "x")
    said = "the author stated, deepseek, does not include qwen, the family of the implementer polyctl has on record (harness qwen)"

    assert _review(cfg, "deepseek")[0] == 0 and openai.exists()

    out = _plain(capsys)
    assert f"contradiction: {said}" in out
    assert "author  deepseek (stated, not proven)" in out and "tier  another model family" in out
    (row,) = _rows(root)
    body = _artefact(cfg, row)
    assert f"- contradiction: {said}" in body and f"in the agent harness {A.AGENT_HARNESS_ENV[0]} names" in body
    assert row["authorship"]["contradicts"] == [{"role": "implementer", "harness": "qwen", "family": "qwen"}]
    moved = _write(root, dict(cfg, implementer={"adapter": "kiro", "session": "s2", "family": "deepseek"}))
    code, out = _commit_ok(moved, monkeypatch, capsys)                  # a role moved since hides nothing
    assert code == 0 and f"contradiction {said}" in out
    assert A.latest_authority_decision(root)["authorship"]["contradicts"][0]["family"] == "qwen"

    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "qwen"}])       # and naming it as well settles it
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "contradiction" not in out


def test_a_person_chooses_refusal_now_and_only_a_person_goes_back(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    cfg, _ = _reviewers(project, tmp_path, "openai")

    def config(action, *words, by=None):
        code = cli.cmd_config(A.load_config(root), SimpleNamespace(
            action=action, key=KEY, value=words[0] if words else None, machine=False, by=by))
        return code, A.load_config(root)

    assert cli._refuses_unstated(cfg) is False
    assert config("set", "refuse")[0] == 2                              # on the record, as every such setting
    code, cfg = config("set", "refuse", by="A. Person")
    assert code == 0 and cli._refuses_unstated(cfg) is True
    # An agent that edits the file neither removes it nor writes the other value.
    for review in ({}, {"unstated_author": "warn"}):
        cfg = _write(root, dict(cfg, review=review))
        assert cli._refuses_unstated(cfg) is True
    code, cfg = config("set", "warn", by="A. Person")
    assert code == 0 and cli._refuses_unstated(cfg) is False
    assert cli._refuses_unstated(dict(cfg, review={"unstated_author": "refuse"})) is True      # stricter needs no record
    # Once the default refuses, a `warn` holds on a person's record alone.
    _says_refuse(monkeypatch)
    assert cli._refuses_unstated(cfg) is False
    code, cfg = config("unset", by="A. Person")
    assert code == 0 and cli._refuses_unstated(_write(root, dict(cfg, review={"unstated_author": "warn"}))) is True


def test_lite_mode_only_warns_and_a_persons_review_needs_no_author(project, tmp_path, monkeypatch, capsys):
    _repo_with_change(project["root"])
    cfg, _ = _reviewers(project, tmp_path, "openai")
    _says_refuse(monkeypatch)
    person = dict(verdict=None, digest=None, findings=None, boundary=None, paths=None, commits=None, by="A. Person")
    assert cli.cmd_person_review(cfg, SimpleNamespace(**person)) == 0
    digest = re.search(r"--digest ([0-9a-f]{64})", _plain(capsys)).group(1)
    assert cli.cmd_person_review(cfg, SimpleNamespace(**dict(person, verdict="APPROVED", digest=digest))) == 0
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "person review" in out and "author not established" not in out

    monkeypatch.setattr(cli, "project_mode", lambda cfg: "lite")
    assert cli._refuses_unstated(cfg) is False


# ---- what a statement is, and what it is bound to -------------------------------------------------------------

@pytest.mark.parametrize("text,said", [
    ("DeepSeek", {"family": "deepseek"}),
    ("tool=codex", {"family": "openai", "tool": "codex"}),
    ("deepseek,tool=opencode,model=a/b:free", {"family": "deepseek", "model": "a/b:free", "tool": "opencode"}),
    ("gemini", {"family": "google"}), ("Claude,model=opus", {"family": "anthropic", "model": "opus"}),
    ("deepsek", "no model family polyctl knows here"),
    ("unknown", "no model family polyctl knows here"),
    ("tool=nosuch", "no adapter 'nosuch'"),
    ("tool=opencode", "names no family"),
    ("deepseek,tool=codex", "names no family"),
    ("model=v4", "no model family polyctl knows here"),
    ("person,tool=codex", "stated alone"),
    ("deepseek,v4", "is not FAMILY"), ("deepseek,model=", "is not FAMILY"), ("", "is not FAMILY"),
    ("deepseek,family=qwen", "is not FAMILY"), ("deepseek,model=a\nb", "is not FAMILY"),
])
def test_a_statement_names_a_family_polyctl_knows_or_says_why_not(project, tmp_path, text, said):
    cfg, _ = _reviewers(project, tmp_path, "deepseek")
    if isinstance(said, dict):
        assert A.parse_author(cfg, text) == said
        return
    with pytest.raises(ValueError, match=re.escape(said)):
        A.parse_author(cfg, text)


def test_an_unknown_family_stops_the_review_and_records_nothing(project, tmp_path, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (deepseek,) = _reviewers(project, tmp_path, "deepseek")
    assert _review(cfg, "openai", "deepsek")[0] == 2
    assert "review.author_families" in _plain(capsys) and not deepseek.exists() and A.author_statements(root) == []
    cfg = dict(cfg, review={"author_families": ["xai"]})
    assert _review(cfg, "xai")[0] == 0 and deepseek.exists()


def test_an_agent_does_not_state_that_a_person_wrote_it(project, monkeypatch):
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    with pytest.raises(ValueError, match="POLYCTL_ROLE=implementer is set here"):
        A.parse_author(project, "person")
    monkeypatch.delenv("POLYCTL_ROLE")
    monkeypatch.setenv(A.AGENT_HARNESS_ENV[0], "x")
    with pytest.raises(ValueError, match=A.AGENT_HARNESS_ENV[0]):
        A.parse_author(project, "person")
    monkeypatch.delenv(A.AGENT_HARNESS_ENV[0])
    with pytest.raises(ValueError, match="no terminal is attached here"):        # an agent whose harness names itself nowhere
        A.parse_author(project, "person")
    _a_person_at_a_terminal(monkeypatch)
    assert A.parse_author(project, "person") == {"family": "person"}


def test_who_stated_it_is_recorded(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "openai")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    assert _review(cfg, "google")[0] == 0
    (row,) = _rows(root)
    (by,) = row["authorship"]["stated_by"]
    assert by["role"] == "implementer" and by["user"] == A._login_and_terminal()[0] and by["interactive"] is False
    assert "stated, not proven, by implementer " in _artefact(cfg, row)


def test_a_statement_is_about_the_bytes_it_was_made_for_and_no_role_change_moves_it(
        project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (deepseek, openai) = _reviewers(project, tmp_path, "deepseek", "openai")
    assert _review(cfg, "deepseek")[0] == 0
    # The role moves to another family, and to the reviewer's own: the review still stands on who wrote it (K4).
    for role in ("google", "openai"):
        moved = _write(root, dict(cfg, implementer={"adapter": "kiro", "session": "s2", "family": role}))
        code, out = _commit_ok(moved, monkeypatch, capsys)
        assert code == 0 and "author deepseek" in out
        assert _review(moved)[0] == 0 and not deepseek.exists()         # asked again with no --author, held to it
    assert _rows(root)[-1]["authorship"]["authors"] == [{"family": "deepseek"}]

    with open(os.path.join(root, "src", "a.py"), "w", encoding="utf-8") as fh:
        fh.write("x = 3\n")
    subprocess.run(["git", "add", "src/a.py"], cwd=root, check=True)
    capsys.readouterr()
    assert _review(cfg)[0] == 0
    assert "author not established" in _plain(capsys) and deepseek.exists()


def test_an_author_stated_after_the_review_is_held_against_it(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "deepseek", "openai")
    assert _review(cfg)[0] == 0                                         # nobody said, and DeepSeek reviewed it
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "deepseek"}])

    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 1 and "r-deepseek may not review this candidate: it declares the author's model family" in out


def test_the_hook_refuses_a_grant_older_than_a_statement(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "deepseek", "openai")
    assert _review(cfg)[0] == 0 and _commit_ok(cfg, monkeypatch, capsys)[0] == 0
    since = "another author of the candidate was stated since the grant"
    cli.cmd_commit_check(cfg, SimpleNamespace())
    assert since not in _plain(capsys)
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "deepseek"}])
    assert cli.cmd_commit_check(cfg, SimpleNamespace()) == 1 and since in _plain(capsys)


def test_another_model_of_the_authors_family_reviews_only_under_the_opt_in_and_a_stated_model(
        project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _same_family(project, opted=False)
    assert _review(cfg, "writer-family,model=model-a")[0] == 2
    cfg = _same_family(project)
    assert _review(cfg, "writer-family,model=model-a")[0] == 0
    assert _rows(root)[-1]["tier"] == T.SAME_FAMILY
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0
    author = lambda **said: {"authors": [dict({"family": "writer-family"}, **said)]}      # noqa: E731
    assert cli._review_decision(cfg, cfg["reviewer"], authorship=author())[1] == "author-family/model-unnamed"
    assert cli._review_decision(cfg, cfg["reviewer"], authorship=author(model="Model-B"))[1] == "author-family/model"


def test_a_statement_made_again_with_a_model_says_what_became_of_the_first(project, tmp_path, capsys):
    _repo_with_change(project["root"])
    cfg, _ = _reviewers(project, tmp_path, "openai")
    assert _review(cfg, "google")[0] == 0 and "more detail" not in _plain(capsys)
    assert _review(cfg, "google,model=v4")[0] == 0
    assert "stated again with more detail: google is now google,model=v4" in _plain(capsys)


def test_a_reviewer_is_recorded_with_the_family_its_adapter_declares(project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    route = {"id": "r1", "adapter": "codex", "argv": ["codex", "exec", "{prompt}"]}
    monkeypatch.setattr(cli, "_invoke_reviewer_chain", lambda root, chain, *a, **kw: {
        "used": chain[0], "used_position": 0, "failures": {}, "labels": {0: "r1"}, "chain": chain,
        "attempt": {"ok": True, "out": "\n".join(APPROVED), "binary": "stand-in"}})
    cfg = _write(root, dict(project, implementer={"adapter": "kiro", "family": "qwen"}, reviewer=route))
    assert _review(cfg, "google")[0] == 0
    assert A.review_evidence(_artefact(cfg, _rows(root)[-1]))["reviewer"]["family"] == "openai"
    # The configuration is a file an agent writes: another family named in it since moves nothing.
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "openai"}])
    moved = _write(root, dict(cfg, reviewer={"id": "r1", "family": "anthropic", "argv": ["stand-in", "{prompt}"]}))
    code, out = _commit_ok(moved, monkeypatch, capsys)
    assert code == 1 and "r1 declared the author's model family (openai) when it reviewed" in out


@pytest.mark.parametrize("value", ["Refuse", "REFUSE", True, "no", 1])
def test_a_value_it_does_not_take_refuses_and_says_so(project, tmp_path, capsys, value):
    _repo_with_change(project["root"])
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    cfg = dict(cfg, review={"unstated_author": value})
    assert S.get(cfg, KEY) == "refuse" and any(key == KEY and "polyctl uses 'refuse'" in text for key, text in S.problems(cfg))
    assert _review(cfg)[0] == 2 and not openai.exists()
    assert f"review.unstated_author is set to {value!r} in the project settings, which is not one of warn, refuse" in _plain(capsys)


def test_commit_ok_takes_the_statement_too(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "openai")
    assert _review(cfg)[0] == 0
    _allowed = lambda *authors: cli.cmd_commit_ok(cfg, SimpleNamespace(        # noqa: E731
        verify=False, profile=None, review=None, authors=list(authors)))
    _commit_ok(cfg, monkeypatch, capsys)
    assert _allowed("deepsek") == 1 and "no model family polyctl knows here" in _plain(capsys)
    assert _allowed("openai") == 1 and "it declares the author's model family (openai)" in _plain(capsys)
    assert [row["authors"] for row in A.author_statements(root)] == [[{"family": "openai"}]]


# ---- where the statement travels ------------------------------------------------------------------------------

def test_a_submitted_reviews_run_reads_the_statement_and_every_surface_shows_it(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (deepseek, openai) = _reviewers(project, tmp_path, "deepseek", "openai")
    spawned = []
    monkeypatch.setattr(cli, "_spawn_review_run", lambda _, rid: spawned.append(rid))
    assert cli.cmd_review(cfg, _submit_args(action="submit", authors=["deepseek"])) == 0
    capsys.readouterr()
    cli.cmd_reviews(cfg, SimpleNamespace())
    assert "author" not in _plain(capsys)                               # not before its verdict
    assert cli.cmd_review(cfg, _submit_args(run=spawned[0], boundary=None)) == 0
    assert not deepseek.exists() and openai.exists()
    assert cli.cmd_review(cfg, _submit_args(action="submit", authors=["qwen"])) == 0
    out = _plain(capsys)
    # Whoever reads a submit's output back takes its first word for the review's id.
    assert out[out.index(spawned[1]):].splitlines()[-1] == (
        "stated before for these same bytes, and still counted: deepseek")
    os.remove(cli._review_state_path(root, spawned[1]))

    old = {"id": "R-1", "state": "finished", "tree": "t" * 40, "verdict": "APPROVED", "tier": T.INDEPENDENT,
           "submitted_at": 1, "finished_at": 2}
    cli._write_review_state(root, old)                                  # one from before authors were recorded (K5)
    cli.cmd_reviews(cfg, SimpleNamespace())
    newest, oldest = _plain(capsys).splitlines()
    assert "author deepseek" in newest and "author not recorded" in oldest
    assert cli.cmd_review(cfg, _submit_args(action="collect", rid="R-1")) == 0
    assert "author: not recorded" in _plain(capsys)


def test_a_review_from_before_authors_were_recorded_is_read_and_says_so(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "openai")
    kept = A.write_review_artefact

    def as_it_was(*args, evidence, **kw):
        """The artefact an older polyctl wrote: tier independent, and no word of an author."""
        before = {key: value for key, value in evidence.items() if key != "authorship"}
        before["review_tier"] = T.INDEPENDENT
        text = args[3].replace(A.review_evidence_line(evidence), A.review_evidence_line(before))
        return kept(*args[:3], text, evidence=before, **kw)

    monkeypatch.setattr(A, "write_review_artefact", as_it_was)
    assert _review(cfg)[0] == 0
    (row,) = _rows(root)
    assert "authorship" not in row and row["tier"] == T.INDEPENDENT
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "author not recorded" in out and T.LABELS[T.INDEPENDENT] not in out
    _says_refuse(monkeypatch)
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 1 and "author not recorded" in out


def test_a_waived_candidates_later_review_is_held_to_who_was_stated(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    _running(root, "[S1] a slice")
    cfg, (deepseek, openai) = _reviewers(project, tmp_path, "deepseek", "openai")
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "deepseek"}, {"family": "google"}])
    A.waive(root, "review", "S1", "the reviewers are out of quota", by="A. Person")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")                       # Qwen's turn lands what others wrote
    code, _ = _commit_ok(cfg, monkeypatch, capsys)
    monkeypatch.delenv("POLYCTL_ROLE")
    grant = A.latest_authority_decision(root)
    # The statement adds to the role that landed it and never stands in its place: any agent can make one.
    assert code == 0 and (grant["author"]["family"], grant["author"]["role"]) == ("qwen", "implementer")
    assert dict(A.grant_trailers(grant))["Polyctl-Author"] == "deepseek; google"
    author = cli._catchup_author({"author": grant["author"], "grant": "C-1"}, None)
    assert cli._range_families(author) == ["deepseek", "google", "qwen"]
    line = cli._author_line(author)
    assert line.startswith("qwen, recorded by grant C-1 (implementer ")
    assert "; deepseek, google, stated, not proven, by login " in line
    commit = {"tree": grant["candidate"]["index_tree"], "parents": [grant["candidate"]["head"]]}
    assert A.commit_author_family(root, cfg, commit) == "qwen"                                # as before
    statements = A.author_statements(root)
    assert A.authorship_families(A.committed_claim(statements, commit)) == ["deepseek", "google"]
    assert A.committed_claim(statements, dict(commit, parents=["0" * 40])) is None            # the same tree elsewhere


def _landed_under_a_waiver(project, tmp_path, monkeypatch, capsys, *families, role="implementer"):
    """Qwen implements and reviews; what is staged lands under a review waiver with these families stated by an agent."""
    root = project["root"]
    _repo_with_change(root)
    _running(root, "[S1] a slice")
    cfg, (qwen,) = _reviewers(project, tmp_path, "qwen")
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": family} for family in families])
    A.waive(root, "review", "S1", "the reviewers are out of quota", by="A. Person")
    if role:
        monkeypatch.setenv("POLYCTL_ROLE", role)
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0
    monkeypatch.delenv("POLYCTL_ROLE", raising=False)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "s1"], cwd=root, check=True)
    monkeypatch.setattr(watchdog, "run", lambda ns: 0)
    capsys.readouterr()
    return cfg, qwen


@pytest.mark.parametrize("role", ["implementer", None])
def test_no_agents_statement_lets_the_implementers_family_catch_up_its_own_range(
        project, tmp_path, monkeypatch, capsys, role):
    root = project["root"]
    cfg, qwen = _landed_under_a_waiver(project, tmp_path, monkeypatch, capsys, "openai", role=role)

    assert _catchup(cfg) != 0

    out = _plain(capsys)
    assert not qwen.exists() and "by a family other than openai, qwen" in out
    assert "it declares the author's model family (qwen)" in out and len(A.open_waivers(root)) == 1


def test_only_in_a_matrix_does_a_grant_of_a_session_nobody_knows_wait_for_a_person(project):
    """The implementer role stands in for the family such a grant did not record, but a matrix takes one from its
    bindings alone."""
    role = {"adapter": "qwen", "family": "qwen", "declared": "qwen", "model": "m"}
    recorded = {"role": None, "family": None, "held": [role],
                "claimed": {"authors": [{"family": "openai"}], "stated_by": [{"implementer": role}]}}
    item = {"author": recorded, "grant": "C-1"}
    assert cli._range_families(cli._catchup_author(item, None)) == ["openai", "qwen"]
    assert cli._range_families(cli._catchup_author(item, None, strict=True)) == []
    named = {"family": "deepseek", "by": "A. Person", "user": "ada", "interactive": True}
    assert cli._range_families(cli._catchup_author(item, named, strict=True)) == ["deepseek", "openai"]
    landed = {"author": dict(recorded, family="qwen"), "grant": "C-1"}
    assert cli._range_families(cli._catchup_author(landed, None, strict=True)) == ["openai", "qwen"]


def test_catch_up_itself_asks_whether_the_project_is_a_matrix(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    cfg, qwen = _landed_under_a_waiver(project, tmp_path, monkeypatch, capsys, "openai", role=None)
    monkeypatch.setattr(cli.M, "is_strict", lambda cfg: True)

    _catchup(cfg)

    out = _plain(capsys)
    assert "the family of the model that wrote it is not established" in out and "--author-family <family>" in out
    assert not qwen.exists() and len(A.open_waivers(root)) == 1


def test_no_reviewer_starts_on_a_range_whose_author_is_not_established(project, tmp_path, monkeypatch, capsys):
    """`polyctl catchup` passes such a range over; the review itself refuses it too, in a capability matrix as well."""
    root = project["root"]
    _repo_with_change(root)
    _commits(root)
    unnamed = {"grant": "C-1", "family": None, "claimed": {"authors": [{"family": "openai"}], "stated_by": []}}
    cfg, (anthropic,) = _reviewers(project, tmp_path, "anthropic")
    for each in (cfg, _strict_config(project)):
        monkeypatch.setattr(cli, "_invoke_reviewer_chain", lambda *a, **kw: pytest.fail("a reviewer started"))
        assert _review(each, commits="HEAD~1..HEAD", author=unnamed)[0] == 2
        assert "is not established" in _plain(capsys) and _rows(root) == []
    assert not anthropic.exists()


def test_the_role_a_waived_grant_is_given_under_is_held_to_as_well(project, tmp_path, monkeypatch, capsys):
    """Another role lands it, so the grant's own family is not the implementer's: only what it held says who that was."""
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "openai")
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "deepseek"}],
                    implementer={"adapter": "kiro", "family": "google", "declared": "google", "model": "m"})
    authorship = cli._candidate_authorship(cfg, A.index_candidate(root))
    author = {"grant": "C-1", "family": "anthropic", "held": cli._held_at_grant(cfg, authorship),
              "claimed": {"authors": authorship["authors"], "stated_by": authorship["stated_by"]}}
    assert cli._range_families(author) == ["anthropic", "deepseek", "google", "qwen"]


def test_a_role_put_aside_for_the_statement_still_shows_as_a_contradiction(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, _ = _reviewers(project, tmp_path, "deepseek")
    aside = {"adapter": "kiro", "model": "m", "family": "google"}
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "openai"}],
                    implementer=cli._implementer_now(dict(cfg, implementer=aside)))
    unnamed = _write(root, dict(cfg, implementer={"adapter": "kiro", "model": "m"}))
    assert cli._candidate_authorship(unnamed, A.index_candidate(root))["contradicts"] == [
        {"role": "implementer", "harness": "kiro", "family": "google"}]


def test_two_roles_with_no_model_named_are_not_taken_for_one(project):
    held = {"adapter": "kiro", "family": None, "declared": None, "model": None, "engines": [], "actor": None}
    named = dict(held, family="qwen", declared="qwen")
    assert cli._named_since([held], [named]) == [held]
    assert cli._named_since([dict(held, model="m")], [dict(named, model="m")]) == [dict(named, model="m")]


def test_a_range_header_names_one_family_once_under_its_two_names():
    claimed = {"authors": [{"family": "openai"}], "stated_by": [
        {"implementer": {"adapter": "kiro", "family": "claude", "declared": "claude", "model": "m"}}]}
    line = cli._author_line({"grant": "C-1", "family": "claude", "role": "implementer", "claimed": claimed})
    assert line.startswith("claude, recorded by grant C-1") and "the implementer role's" not in line


def test_a_matrix_that_does_not_resolve_takes_no_statement(project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _strict_config(project)
    broken = json.loads(json.dumps(cfg))
    broken["capability_matrix"]["version"] = 99
    assert _review(broken, "openai")[0] == 2 and "the capability matrix does not resolve" in _plain(capsys)
    assert A.author_statements(root) == []
    assert _review(cfg, "review-family")[0] == 0


def test_a_person_names_the_family_of_a_range_as_before(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    cfg, qwen = _landed_under_a_waiver(project, tmp_path, monkeypatch, capsys, "openai", role=None)
    assert _catchup(cfg, author_family="deepseek", by="A. Person") == 0      # their word replaces the guess, not the claim
    assert qwen.exists() and A.open_waivers(root) == []
    body = _artefact(cfg, _rows(root)[-1])
    assert re.search(r"^- author's family: openai, stated, not proven, by login .*; deepseek, named by A\. Person ", body, re.M)


def test_a_lite_commit_is_held_to_its_statement_and_to_the_implementer(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (qwen,) = _reviewers(project, tmp_path, "qwen")
    start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "openai"}])
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "lite"], cwd=root, check=True)
    (commit,) = A.lite_window(root, start_head=start, cfg=cfg)
    cli._print_lite_window([commit])
    assert "family: qwen, stated: openai" in _plain(capsys)
    assert cli._review_lite_commit(cfg, root, commit, "Ada") == "pending" and not qwen.exists()
    assert "it declares the author's model family (qwen)" in _plain(capsys)
    # A record of statements that cannot be read is said, and is not taken for nobody having made one.
    path = A.author_ledger_path(root)
    with open(path, encoding="utf-8") as fh:
        rows = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(rows.replace("openai", "google"))
    (commit,) = A.lite_window(root, start_head=start, cfg=cfg)
    cli._print_lite_window([commit])
    assert "stated: cannot be read" in _plain(capsys)
    assert cli._review_lite_commit(dict(cfg, implementer={}), root, commit, "Ada") == "pending" and not qwen.exists()
    assert "the record of who wrote commit" in _plain(capsys)


def test_a_carried_request_names_the_author_and_its_answer_still_grants(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _write(root, dict(project, implementer={"adapter": "kiro", "family": "qwen"},
                            reviewer={"id": "r1", "family": "openai", "argv": _fake("no", exit_code=9)}))
    assert _review(cfg, "google")[0] == 3
    (nonce,) = [name[:-3] for name in os.listdir(A.review_requests_dir(root)) if name.endswith(".md")]
    with open(os.path.join(A.review_requests_dir(root), nonce + ".md"), encoding="utf-8") as fh:
        assert "author's (google, as stated)" in fh.read()
    answer = tmp_path / "answer"
    answer.write_text("\n".join((f"NONCE: {nonce}",) + APPROVED) + "\n", encoding="utf-8")
    assert cli.cmd_collect_review(cfg, SimpleNamespace(nonce=nonce, response=str(answer), model="m", by="A. Person")) == 0
    assert _rows(root)[-1]["authorship"]["authors"] == [{"family": "google"}]
    assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0


def test_a_grants_trailer_names_the_author_and_older_commits_still_match(project):
    old = {"granted": True, "token": "C-1", "candidate": {"index_tree": "a" * 40}, "verification": "V-1", "review": "r.md"}
    grants = [old, dict(old, authorship={"state": A.AUTHOR_NOT_ESTABLISHED}),
              dict(old, authorship={"state": A.AUTHOR_STATED, "authors": [{"family": "deepseek", "model": "v4"}]})]
    # With nobody stated the commit carries no such trailer, so a polyctl that knows none still takes it.
    for grant, said in zip(grants, (None, None, "deepseek,model=v4")):
        trailers = A.grant_trailers(grant)
        assert dict(trailers).get("Polyctl-Author") == said
        commit = {"tree": "a" * 40, "trailers": trailers}
        assert A.trailer_problems(commit) == [] == A.trailer_problems(commit, {"C-1": grant})
    edited = [(key, "qwen" if key == "Polyctl-Author" else value) for key, value in A.grant_trailers(grants[2])]
    assert A.trailer_problems({"tree": "a" * 40, "trailers": edited}, {"C-1": grants[2]}) == [
        "its Polyctl-Author is qwen, where the ledger's C-1 records deepseek,model=v4"]


def test_polyctl_prove_states_the_roles_family_once_an_unstated_author_is_refused(project, tmp_path, monkeypatch):
    cfg, _ = _reviewers(project, tmp_path, "openai")
    assert cli._prove_authors(cfg) is None
    _says_refuse(monkeypatch)
    assert cli._prove_authors(cfg) == ["qwen"] and A.parse_author(cfg, "qwen") == {"family": "qwen"}
    assert cli._prove_authors(dict(cfg, implementer={"adapter": "kiro"})) is None
    assert cli._prove_authors(_strict_config(project)) == ["writer-family,model=writer-runtime-v1"]


def test_a_landed_range_is_reviewed_as_before_and_takes_no_author(project, tmp_path, capsys):
    root = project["root"]
    _repo_with_change(root)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "b"], cwd=root, check=True)
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    assert _review(cfg, "deepseek", commits="HEAD~1..HEAD")[0] == 2
    assert "--author goes with a staged candidate" in _plain(capsys) and not openai.exists()
    assert _review(cfg, commits="HEAD~1..HEAD")[0] == 0
    (row,) = _rows(root)
    assert row["tier"] == T.INDEPENDENT and "authorship" not in row and "author" not in _plain(capsys)
    assert "- tier: another model family" in _artefact(cfg, row)


# ---- every way to an approval asks the one rule: an agent's false statement opens none of them -------------------

def _commits(root, message="s1"):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", message], cwd=root, check=True)


def _head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


# How the implementer that wrote the change stands when an agent states `openai`, how it stands once the work lands,
# and the reviewer's family: its own.
FALSE_STATEMENTS = {
    "its family is written nowhere": ({"adapter": "kiro", "model": "opus"}, None, "anthropic"),
    "another family it cannot be told from": ({"adapter": "opencode", "model": "deepseek/deepseek-v4"}, None, "deepseek"),
    "the role moved on since": ({"adapter": "kiro", "family": "anthropic", "model": "opus"},
                                {"adapter": "kiro", "family": "qwen", "model": "coder"}, "anthropic"),
}


def _stated_falsely(project, tmp_path, monkeypatch, wrote, lands, family):
    root, ran = project["root"], tmp_path / "ran"
    _repo_with_change(root)
    _running(root, "[S1] a slice")
    cfg = _write(root, dict(project, implementer=wrote,
                            reviewer={"id": "r1", "family": family, "argv": _marking(ran, *APPROVED)}))
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "openai"}], implementer=cli._implementer_now(cfg))
    return (_write(root, dict(cfg, implementer=lands)) if lands else cfg), ran


@pytest.mark.parametrize("way", ["review", "submit", "catch-up", "lite window"])
@pytest.mark.parametrize("wrote, lands, family", FALSE_STATEMENTS.values(), ids=FALSE_STATEMENTS)
def test_an_agents_false_statement_opens_no_way_to_an_approval(
        project, tmp_path, monkeypatch, capsys, way, wrote, lands, family):
    root, start = project["root"], None
    cfg, ran = _stated_falsely(project, tmp_path, monkeypatch, wrote, lands, family)
    monkeypatch.setattr(watchdog, "run", lambda ns: 0)
    start = _head(root)

    if way == "review":
        assert _review(cfg)[0] == 2
    elif way == "submit":
        assert cli.cmd_review(cfg, _submit_args(authors=["openai"], review_action="submit")) == 2
    elif way == "catch-up":
        A.waive(root, "review", "S1", "the reviewers are out of quota", by="A. Person")
        assert _commit_ok(cfg, monkeypatch, capsys)[0] == 0
        _commits(root)
        monkeypatch.delenv("POLYCTL_ROLE")
        _catchup(cfg, plan=True)
        planned = _plain(capsys)
        assert "is not established" in planned or f"it declares the author's model family ({family})" in planned
        _catchup(cfg)
        assert len(A.open_waivers(root)) == 1
        # A person who names the author is believed, as before.
        assert not ran.exists() and _catchup(cfg, author_family="openai", by="A. Person") == 0
        assert ran.exists() and A.open_waivers(root) == []
        return
    else:
        _commits(root)
        (commit,) = A.lite_window(root, start_head=start, cfg=cfg)
        assert cli._review_lite_commit(cfg, root, commit, "Ada") == "pending"

    assert not ran.exists() and _rows(root) == []


def test_a_waived_range_an_agent_named_the_author_of_waits_for_a_person_where_nobody_implements(
        project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    cfg, ran = _stated_falsely(project, tmp_path, monkeypatch, {"adapter": "kiro", "family": "qwen"}, None, "anthropic")
    nobody = _write(root, {key: value for key, value in cfg.items() if key != "implementer"})
    claimed = {"authors": [{"family": "openai"}], "stated_by": [{"role": None, "interactive": True, "harness": "X"}]}
    author = {"grant": "C-1", "family": None, "claimed": claimed}
    assert cli._held_at_grant(nobody, claimed) == [] and cli._range_families(author) == []
    # Without a grant - a commit of the lite window - nothing waits with nothing said either: the statement stands alone.
    assert cli._range_families(dict(author, grant=None)) == ["openai"]
    a_persons = dict(claimed, stated_by=[{"role": None, "interactive": True, "harness": None}])
    assert cli._range_families(dict(author, claimed=a_persons)) == ["openai"]


def test_a_matrix_catches_up_no_range_of_the_role_that_held_it_when_it_was_stated(project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    _running(root, "[S1] a slice")
    cfg = _write(root, _strict_config(project))
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    A.state_authors(root, cfg, A.index_candidate(root), [{"family": "writer-family"}],
                    implementer={"family": "review-family", "model": "review-runtime-v1"})
    authorship = cli._candidate_authorship(cfg, A.index_candidate(root))
    author = {"grant": "C-1", "family": "writer-family", "held": cli._held_at_grant(cfg, authorship),
              "claimed": {"authors": authorship["authors"], "stated_by": authorship["stated_by"]}}
    assert cli._range_families(author) == ["review-family", "writer-family"]
    routes = cli._resolve_matrix(cfg, author_families=cli._range_families(author))["reviewers"]
    assert [route["eligible"] for route in routes] == [False, True]


def test_a_matrix_review_is_held_to_the_role_behind_the_statement(project, monkeypatch, capsys):
    """Through the commands, so the way from the record of statements to the matrix is held too, and not the matrix alone."""
    root = project["root"]
    _repo_with_change(root)
    cfg = _write(root, _strict_config(project, primary_family="writer-family"))
    cfg["reviewer"]["fallbacks"] = []
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    assert _review(cfg, "fallback-family")[0] == 2 and _rows(root) == []
    assert "a person, in their own terminal, stated" in _plain(capsys)
    monkeypatch.delenv("POLYCTL_ROLE")
    _a_person_at_a_terminal(monkeypatch)
    assert _review(cfg, "fallback-family")[0] == 0


def test_a_family_written_in_the_implementer_block_after_the_statement_is_enough(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (openai,) = _reviewers(project, tmp_path, "openai")
    unnamed = _write(root, dict(cfg, implementer={"adapter": "kiro", "model": "coder"}))
    assert _review(unnamed, "google")[0] == 2 and "write `family` in the implementer block" in _plain(capsys)

    # What the refusal advises works on the same bytes, stated again or not; another role's family is no answer to it.
    other = _write(root, dict(cfg, implementer={"adapter": "kiro", "model": "another", "family": "qwen"}))
    assert _review(other)[0] == 2 and not openai.exists()
    named = _write(root, dict(cfg, implementer={"adapter": "kiro", "model": "coder", "family": "qwen"}))
    assert _review(named, "google")[0] == 0 and openai.exists()
    named = _write(root, dict(cfg, implementer={"adapter": "kiro", "model": "coder", "family": "openai"}))
    assert _review(named, "google")[0] == 2 and "implementer's model family (openai)" in _plain(capsys)


# ---- the capability matrix ------------------------------------------------------------------------------------

def test_a_matrix_holds_its_bindings_to_the_stated_author(project, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _strict_config(project)

    assert _review(cfg)[0] == 0
    assert _rows(root)[-1]["tier"] == T.UNESTABLISHED
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "tier author not established" in out and "written in session writer-session" in out

    assert _review(cfg, "review-family")[0] == 0
    row = _rows(root)[-1]
    assert (row["reviewer"], row["tier"]) == ("binding.fallback", T.INDEPENDENT)
    code, out = _commit_ok(cfg, monkeypatch, capsys)
    assert code == 0 and "author review-family" in out
    assert "capability matrix" not in _plain(capsys)

    assert _review(cfg, "fallback-family")[0] == 2
    assert "no binding independent of the author's model family" in _plain(capsys)
    routes = M.resolve(cfg, stated=[{"family": "review-family", "model": "review-runtime-v1"}],
                       same_family=True)["reviewers"]
    assert [route["ineligible_reason"] for route in routes] == ["same model as the author", ""]
