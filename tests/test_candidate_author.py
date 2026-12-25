"""A reviewer is held to who wrote the staged candidate, never to the implementer role (FAB-4945).

polyctl decided "another model family" by comparing the reviewer with the configured implementer. With Qwen in that role
and DeepSeek as the reviewer, DeepSeek reviewed the branch DeepSeek had written, and the record said another family
had read it. Whoever hands a candidate over now states who wrote it; the statement is recorded for exactly those
bytes with who made it, every stated family is held to, and with none stated no review is called independent: a
warning for one release, a refusal after it.
"""
import os
import re
import subprocess
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, matrix as M, settings as S, tiers as T
from tests.test_capability_matrix import _strict_config
from tests.test_catchup_ready import _marking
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


def test_the_roles_family_may_review_what_another_family_wrote(project, tmp_path, monkeypatch, capsys):
    _repo_with_change(project["root"])
    cfg, (qwen,) = _reviewers(project, tmp_path, "qwen")
    assert _review(cfg)[0] == 2 and not qwen.exists()                  # with no author stated the role is the guess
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
    ("person", {"family": "person"}),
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


# ---- where the statement travels ------------------------------------------------------------------------------

def test_a_submitted_reviews_run_reads_the_statement_and_every_surface_shows_it(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg, (deepseek, openai) = _reviewers(project, tmp_path, "deepseek", "openai")
    spawned = []
    monkeypatch.setattr(cli, "_spawn_review_run", lambda _, rid: spawned.append(rid))
    assert cli.cmd_review(cfg, _submit_args(action="submit", authors=["deepseek"])) == 0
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
    assert code == 0 and grant["author"]["family"] == "deepseek, google" and grant["author"]["role"] == "implementer"
    assert dict(A.grant_trailers(grant))["Polyctl-Author"] == "deepseek; google"
    assert cli._author_families(cli._catchup_author({"author": grant["author"]}, None)) == ["deepseek", "google"]
    commit = {"tree": grant["candidate"]["index_tree"], "parents": [grant["candidate"]["head"]]}
    assert A.commit_author_family(root, cfg, commit) == "deepseek, google"
    statements = A.author_statements(root)
    assert A.committed_families(statements, dict(commit, parents=["0" * 40])) is None         # the same tree elsewhere
    assert A.commit_author_family(root, cfg, dict(commit, tree="b" * 40)) == "qwen"           # as before


def test_a_carried_request_names_the_author_and_its_answer_still_grants(project, tmp_path, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _write(root, dict(project, reviewer={"id": "r1", "family": "openai", "argv": _fake("no", exit_code=9)}))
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
    for grant, said in zip(grants, (None, "not established", "deepseek,model=v4")):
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
