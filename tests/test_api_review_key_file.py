"""FAB-3556: the API reviewer reads its key from a 0600 file named in review.api_providers (`file:<path>`)."""
import os
import threading

import pytest

from polyctl import api_review
from tests.test_api_review import APPROVED, _providers, _run, endpoint  # noqa: F401  (endpoint is a fixture)

URL = "https://example.com/v1"
needs_modes = pytest.mark.skipif(os.name == "nt", reason="permission bits mean nothing on this platform")


def _key():
    return "ks_" + "A" * 32


def _key_file(tmp_path, content=None, mode=0o600, name="keysmith.key"):
    path = tmp_path / name
    path.write_bytes((_key() + "\n").encode() if content is None else content)
    os.chmod(path, mode)
    return path


def test_providers_parses_a_file_source_with_tilde_and_env_entries_as_before(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    table = api_review.providers([
        f"envy {URL}/ SOME_VARIABLE",
        f"filed {URL} file:~/.config/polyctl-reviewer/keysmith.key",
        f"spaced {URL} file:{tmp_path}/a dir/k.key",
    ])

    assert table["envy"] == (URL, ("env", "SOME_VARIABLE"))
    assert table["filed"] == (URL, ("file", os.path.abspath(os.path.join(
        str(tmp_path), ".config", "polyctl-reviewer", "keysmith.key"))))
    assert table["spaced"][1] == ("file", os.path.abspath(f"{tmp_path}/a dir/k.key"))


@pytest.mark.parametrize("entry, why", [
    (f"x {URL} not-a-name", "no environment variable"),
    (f"x {URL} file:", "names no file"),
    (f"x {URL} file: ", "names no file"),
    ("x http://example.com/v1 file:/k", "https"),
])
def test_providers_refuses_a_bad_variable_name_an_empty_file_and_a_bad_url(entry, why):
    with pytest.raises(ValueError, match=why):
        api_review.providers([entry])


def test_the_key_sent_is_the_file_content_without_its_newline_and_the_variable_is_not_consulted(
        monkeypatch, tmp_path, endpoint, capsys):
    served = endpoint()
    path = _key_file(tmp_path)
    _providers(monkeypatch, tmp_path, f"local {served.url} file:{path}")
    monkeypatch.delenv("POLYCTL_TEST_API_KEY", raising=False)

    code, answer = _run(tmp_path, "local/m")

    assert code == 0 and answer == APPROVED
    (asked,) = served.requests
    assert asked["headers"]["Authorization"] == "Bearer " + _key()
    assert _key() not in capsys.readouterr().out


def test_a_crlf_line_end_is_dropped_too(monkeypatch, tmp_path, endpoint):
    served = endpoint()
    path = _key_file(tmp_path, (_key() + "\r\n").encode())
    _providers(monkeypatch, tmp_path, f"local {served.url} file:{path}")

    assert _run(tmp_path, "local/m")[0] == 0
    assert served.requests[0]["headers"]["Authorization"] == "Bearer " + _key()


def _refused(monkeypatch, tmp_path, endpoint, capsys, path, reason):
    served = endpoint()
    _providers(monkeypatch, tmp_path, f"local {served.url} file:{path}")

    code, answer = _run(tmp_path, "local/m")

    err = capsys.readouterr().err
    assert code == 2 and answer is None and served.requests == []
    assert _key() not in err and str(path) in err and reason in err


@needs_modes
def test_a_file_readable_by_group_or_others_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    path = _key_file(tmp_path, mode=0o644)
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "readable by group or others (mode 0644)")


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "symlink"), reason="no O_NOFOLLOW here")
def test_a_symlink_to_a_private_file_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    target = _key_file(tmp_path, name="real.key")
    link = tmp_path / "link.key"
    link.symlink_to(target)
    _refused(monkeypatch, tmp_path, endpoint, capsys, link, "symbolic link")


@needs_modes
def test_a_directory_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    folder = tmp_path / "keys"
    folder.mkdir(mode=0o700)
    _refused(monkeypatch, tmp_path, endpoint, capsys, folder, "not a regular file")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no mkfifo on this platform")
def test_a_fifo_is_refused_without_waiting_for_a_writer(tmp_path):
    path = tmp_path / "fifo.key"
    os.mkfifo(path)
    outcome = {}

    def read():
        try:
            api_review._read_key_file(str(path))
        except BaseException as exc:
            outcome["error"] = exc

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(5)

    assert not reader.is_alive(), "reading a FIFO waited for a writer instead of refusing it"
    assert isinstance(outcome.get("error"), ValueError)
    assert "not a regular file" in str(outcome["error"])


def test_a_missing_file_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    _refused(monkeypatch, tmp_path, endpoint, capsys, tmp_path / "absent.key", "cannot be opened")


def test_a_file_over_4096_bytes_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    path = _key_file(tmp_path, ("ks_" + "A" * 4096 + "\n").encode())
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "larger than 4096 bytes")


def test_a_key_with_a_non_ascii_character_is_refused_without_naming_it(monkeypatch, tmp_path, endpoint, capsys):
    path = _key_file(tmp_path, (_key() + "\u00e7\n").encode("utf-8"))
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "outside printable ASCII")


def test_an_empty_file_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    path = _key_file(tmp_path, b"\n")
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "holds no key")


@pytest.mark.parametrize("content", [b" ", b"   \n", b"\t\n"])
def test_a_file_holding_only_whitespace_is_refused(monkeypatch, tmp_path, endpoint, capsys, content):
    path = _key_file(tmp_path, content)
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "holds no key")


def test_a_key_with_a_line_break_inside_is_refused(monkeypatch, tmp_path, endpoint, capsys):
    path = _key_file(tmp_path, (_key() + "\n" + _key() + "\n").encode())
    _refused(monkeypatch, tmp_path, endpoint, capsys, path, "outside printable ASCII")


def test_key_env_and_key_file_together_are_a_usage_error(tmp_path, capsys):
    diff = tmp_path / "candidate.diff"
    diff.write_text("diff --git a/x b/x\n", encoding="utf-8")

    code = api_review.main(["--protocol", "uhp", "--default-url", URL, "--key-env", "SOME_VARIABLE",
                            "--key-file", str(tmp_path / "k"), "--model", "m", "--diff-file", str(diff),
                            "--output", str(tmp_path / "answer.md"), "review this"])

    assert code == 2 and "--key-env and --key-file" in capsys.readouterr().err


def test_key_file_gives_the_uhp_default_url_its_key(monkeypatch, tmp_path, endpoint, capsys):
    served = endpoint(reply={
        "id": "resp_1", "object": "response", "status": "completed", "model": "m",
        "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": APPROVED}]}],
        "metadata": {"model_fallback": False},
    })
    path = _key_file(tmp_path)
    _providers(monkeypatch, tmp_path)
    diff, out = tmp_path / "candidate.diff", tmp_path / "answer.md"
    diff.write_text("diff --git a/x b/x\n", encoding="utf-8")

    code = api_review.main(["--protocol", "uhp", "--default-url", served.url, "--key-file", str(path),
                            "--model", "m", "--diff-file", str(diff), "--output", str(out), "review this"])

    assert code == 0 and out.read_text(encoding="utf-8") == APPROVED
    assert served.requests[0]["headers"]["Authorization"] == "Bearer " + _key()
    assert _key() not in capsys.readouterr().out
