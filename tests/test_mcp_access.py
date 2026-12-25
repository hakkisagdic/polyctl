"""The MCP server's access classes are switched on and off, and a closed one is closed on every path (FAB-792).

`--allow-verify` was the only switch, so a client that wanted a read-only server had no way to ask for one: every
server listed and ran the tools that write. `--no-read` and `--no-write` each close a class, `--allow-verify` opens
`run`, and a server given none serves what it served before. The server is driven as a client drives it - `polyctl
mcp serve`, JSON-RPC lines on stdin - and the registration as `polyctl init` writes, keeps and removes it.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, mcp, skillkit
from tests.test_docs_names import _access_table
from tests.test_mcp_roles import ROOT, _contents, _listed, _meta, _registered, _required, _serve
from tests.test_profiles import _init_args

READ = [name for name in mcp.EVERY_TOOL if mcp.TOOL_ACCESS.get(name) == "read"]
WRITE = [name for name in mcp.EVERY_TOOL if mcp.TOOL_ACCESS.get(name) == "write"]


def _mail(project):
    """A message waiting for the implementer, urgent, and the project's name written: what a write tool could change."""
    implementer, architect = A.mail_names(project)
    name = f"20260926-0900-{architect}-to-{implementer}-DECISION-scratch.md"
    Path(project["root"], "agent-mail", name).write_text("# scratch\n\n## URGENT\n\nApply it.\n", encoding="utf-8")
    A.project_key(project["root"])
    return name


def _refusal(answer):
    """The reason a tools/call was refused with; it fails when the call was not."""
    result = answer["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert list(payload) == ["error"]                      # nothing rides along on a refusal
    return payload["error"]


# ---- one class a tool ------------------------------------------------------------------------

def test_every_tool_has_the_one_access_class_docs_mcp_lists():
    """A tool added without a class fails here; tests/test_docs_names.py measures each class the table lists."""
    table = {tool: access for tool, (_, access) in _access_table((ROOT / "docs" / "mcp.md").read_text(
        encoding="utf-8")).items()}

    assert set(mcp.TOOL_ACCESS) == set(mcp.EVERY_TOOL)
    assert set(mcp.TOOL_ACCESS.values()) == set(mcp.ACCESS_CLASSES)
    assert mcp.TOOL_ACCESS == table


@pytest.mark.parametrize("closed", [(), ("write",)])
def test_a_tool_with_no_class_is_refused_rather_than_served(project, monkeypatch, closed):
    monkeypatch.delitem(mcp.TOOL_ACCESS, "polyctl_board")

    assert mcp.call("polyctl_board", {}, project, True, closed=closed) == {
        "error": "polyctl_board has no access class, so it is not served"}
    assert "polyctl_board" not in mcp.served_tools(None, ("write",), True)


# ---- what is listed --------------------------------------------------------------------------

@pytest.mark.parametrize("role", [None, *sorted(mcp.ROLE_TOOLS)])
def test_without_a_flag_each_role_is_listed_what_it_was(project, monkeypatch, capsys, role):
    flags = ["--role", role] if role else []
    everything = [{"id": 1, "method": "tools/list"}, {"id": 2, "method": "resources/list"},
                  {"id": 3, "method": "resources/templates/list"}]

    answers, _ = _serve(monkeypatch, capsys, project["root"], everything, *flags)

    assert answers[1]["result"]["tools"] == [tool for tool in mcp.TOOLS if role is None or tool["name"] in mcp.ROLE_TOOLS[role]]
    assert len(answers[2]["result"]["resources"]) == len(answers[3]["result"]["resourceTemplates"]) == 4


@pytest.mark.parametrize("role", [None, *sorted(mcp.ROLE_TOOLS)])
@pytest.mark.parametrize("flags, open_classes", [
    (["--no-write"], {"read"}),
    (["--no-write", "--allow-verify"], {"read", "run"}),
    (["--no-read"], {"write"}),
    (["--no-read", "--no-write", "--allow-verify"], {"run"}),
    (["--no-read", "--no-write"], set()),
])
def test_a_closed_class_is_listed_to_no_role(project, monkeypatch, capsys, role, flags, open_classes):
    listed, err = _listed(monkeypatch, capsys, project["root"], *flags, *(["--role", role] if role else []))

    served = mcp.EVERY_TOOL if role is None else mcp.ROLE_TOOLS[role]
    also_read = () if "read" in open_classes else ("polyctl_inbox", "polyctl_fanout")
    assert listed == [name for name in mcp.EVERY_TOOL if name in served and mcp.TOOL_ACCESS[name] in open_classes
                      and name not in also_read]
    assert "so every tool is served" not in err             # it is not, with or without a role


# ---- what is refused -------------------------------------------------------------------------

@pytest.mark.parametrize("flags", [[], ["--role", "architect"], ["--role", "implementer"], ["--project", "all"]],
                         ids=["no role", "architect", "implementer", "every project"])
def test_a_read_only_server_runs_no_tool_that_writes_whichever_way_it_is_called(project, monkeypatch, capsys, flags):
    root = project["root"]
    message = _mail(project)
    tools = [tool for tool in mcp.TOOLS if tool["name"] in WRITE]
    before = _contents(root)
    requests = []
    for number, tool in enumerate(tools):
        arguments = dict(_required(tool, message), project=A.registered_key(root))
        call = {"method": "tools/call", "params": {"name": tool["name"], "arguments": arguments}}
        requests += [dict(call, id=number), call,           # and as a notification, which nothing answers
                     dict(call, id=100 + number, params=dict(call["params"], _meta=_meta()))]

    answers, _ = _serve(monkeypatch, capsys, root, requests, "--no-write", *flags)

    assert len(answers) == 2 * len(tools)
    for number, tool in enumerate(tools):
        for answer in (answers[number], answers[100 + number]):
            assert _refusal(answer) == f"{tool['name']} is a write tool, and this server was started with --no-write"
    assert _contents(root) == before                        # no report, no question, no mail read or acknowledged


def test_a_batch_reaches_no_closed_tool(project, monkeypatch, capsys):
    root, message = project["root"], _mail(project)
    before = _contents(root)
    monkeypatch.setattr(sys, "argv", ["polyctl-mcp", "-C", root, "--no-write"])
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "polyctl_ack", "arguments": {"id": message}}}]
    monkeypatch.setattr(sys, "stdin", iter([json.dumps(batch) + "\n"]))

    assert mcp.main() in (0, None)

    assert json.loads(capsys.readouterr().out)["error"]["code"] == -32600
    assert _contents(root) == before


def test_no_urgent_mail_rides_along_where_polyctl_inbox_is_closed(project, monkeypatch, capsys):
    _mail(project)
    call = [{"id": 1, "method": "tools/call", "params": {"name": "polyctl_board", "arguments": {}}}]

    told, _ = _serve(monkeypatch, capsys, project["root"], call)
    quiet, _ = _serve(monkeypatch, capsys, project["root"], call, "--no-write")

    assert "URGENT_UNACKNOWLEDGED" in told[1]["result"]["content"][0]["text"]
    assert "URGENT" not in quiet[1]["result"]["content"][0]["text"]


def test_a_server_that_closes_read_answers_no_read_tool_resource_or_prompt(project, monkeypatch, capsys):
    root = project["root"]
    requests = [{"id": number, "method": "tools/call", "params": {"name": name, "arguments": {}}}
                for number, name in enumerate(READ)]
    uri = {"uri": "polyctl://proj/board"}
    requests += [{"id": "list", "method": "resources/list"}, {"id": "templates", "method": "resources/templates/list"},
                 {"id": "old", "method": "resources/read", "params": uri},
                 {"id": "new", "method": "resources/read", "params": dict(uri, _meta=_meta())},
                 {"id": "prompts", "method": "prompts/list"},
                 {"id": "prompt", "method": "prompts/get", "params": {"name": "status"}}]

    _mail(project)
    before = _contents(root)
    # The mail and the board's items reach a session through these two as well, though they write.
    requests += [{"id": name, "method": "tools/call", "params": {"name": name, "arguments": {}}}
                 for name in ("polyctl_inbox", "polyctl_fanout")]

    answers, _ = _serve(monkeypatch, capsys, root, requests, "--no-read")

    for name in ("polyctl_inbox", "polyctl_fanout"):
        assert _refusal(answers[name]) == f"{name} reads the project too, and this server was started with --no-read"
    assert _contents(root) == before
    for number, name in enumerate(READ):
        assert _refusal(answers[number]) == f"{name} is a read tool, and this server was started with --no-read"
    assert answers["list"]["result"] == {"resources": []}
    assert answers["templates"]["result"] == {"resourceTemplates": []}
    for rid, code in (("old", -32002), ("new", -32602)):
        assert answers[rid]["error"]["code"] == code and "--no-read" in answers[rid]["error"]["message"]
    assert answers["prompts"]["result"] == {"prompts": []}
    assert "--no-read" in answers["prompt"]["error"]["message"]


def test_a_read_only_server_offers_only_the_prompts_it_can_carry_out(project, monkeypatch, capsys):
    requests = [{"id": 1, "method": "prompts/list"},
                {"id": 2, "method": "prompts/get", "params": {"name": "status"}},
                {"id": 3, "method": "prompts/get", "params": {"name": "stuck"}},
                {"id": 4, "method": "resources/read", "params": {"uri": "polyctl://proj/board"}}]

    answers, _ = _serve(monkeypatch, capsys, project["root"], requests, "--no-write")

    assert [prompt["name"] for prompt in answers[1]["result"]["prompts"]] == ["status"]
    assert "messages" in answers[2]["result"] and "contents" in answers[4]["result"]
    assert answers[3]["error"]["message"] == ("Invalid params: prompt 'stuck' is not served: polyctl_inbox is a write "
                                              "tool, and this server was started with --no-write")


def test_run_stays_closed_until_allow_verify_and_opens_to_no_role_without_it(project, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: ran.append(args) or SimpleNamespace(
        returncode=0, stdout="ran", stderr=""))
    cfg = dict(project)
    monkeypatch.setattr(A, "latest_verification", lambda root: None)

    closed = mcp.call("polyctl_verify", {}, cfg, False, closed=("write",))
    foreign = mcp.call("polyctl_verify", {}, cfg, True, "reviewer", closed=("write",))

    assert closed == {"error": "verify is disabled; start the server with --allow-verify"}
    assert foreign["error"].startswith("polyctl_verify is not one of the reviewer's tools")
    assert not ran
    assert mcp.call("polyctl_verify", {}, cfg, True, closed=("write",))["output"] == "ran"


def test_a_server_that_closes_read_says_how_the_gates_ended_and_nothing_they_printed(project, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stdout="FAIL app.py:3 the project's own line", stderr=""))
    monkeypatch.setattr(A, "latest_verification", lambda root: {"candidate": {"changed_paths": ["app.py"]}})

    answer = mcp.call("polyctl_verify", {}, dict(project), True, closed=("read",))

    assert answer["exit"] == 1 and "--no-read" in answer["note"]
    assert "app.py" not in json.dumps(answer) and not {"output", "record"} & set(answer)


def test_stdout_holds_the_protocol_and_nothing_a_tool_prints(project, monkeypatch, capsys):
    """The watchdog's dry cycle printed each line it decided between the replies, and a client reads JSON there."""
    monkeypatch.setattr(sys, "argv", ["polyctl-mcp", "-C", project["root"], "--role", "implementer"])
    monkeypatch.setattr(sys, "stdin", iter([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "polyctl_watchdog", "arguments": {"action": "explain"}}}) + "\n"]))

    assert mcp.main() is None

    captured = capsys.readouterr()
    [reply] = [json.loads(line) for line in captured.out.splitlines()]
    trace = json.loads(reply["result"]["content"][0]["text"])["trace"]
    assert trace and all(line in captured.err for line in trace)


@pytest.mark.parametrize("flag", ["--no-wrte", "--no-write=1", "--no-", "--no-run"])
def test_an_unknown_closing_flag_stops_the_server(project, monkeypatch, capsys, flag):
    """A misspelt flag that read as none would serve every tool to a client promised a read-only server."""
    monkeypatch.setattr(sys, "argv", ["polyctl-mcp", "-C", project["root"], flag])
    monkeypatch.setattr(sys, "stdin", iter(['{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}\n']))

    assert mcp.main() == 2
    captured = capsys.readouterr()
    assert captured.out == "" and repr(flag) in captured.err and "--no-read, --no-write" in captured.err
    with pytest.raises(SystemExit) as refused:
        cli.main(["-C", project["root"], "mcp", "serve", flag])
    assert refused.value.code == 2


# ---- the flag in a client's registration ------------------------------------------------------

def test_the_config_polyctl_prints_starts_the_server_it_was_asked_for(project, monkeypatch, capsys):
    """`polyctl mcp config` to a server process of its own, as a client starts one."""
    root = project["root"]
    monkeypatch.setattr(A, "polyctl_program", lambda: "/opt/polyctl/bin/polyctl")
    assert cli.main(["-C", root, "mcp", "config", "--no-write", "--role", "implementer"]) == 0
    out = capsys.readouterr().out
    args = json.loads(out[out.index("{"):])["mcpServers"]["polyctl"]["args"]
    assert args == ["-C", root, "mcp", "serve", "--role", "implementer", "--no-write"]

    done = subprocess.run([sys.executable, "-m", "polyctl", *args], capture_output=True, text=True, encoding="utf-8",
                          input='{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}\n', timeout=120,
                          env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))

    assert done.returncode == 0, done.stderr
    listed = [tool["name"] for tool in json.loads(done.stdout)["result"]["tools"]]
    assert listed == [name for name in READ if name in mcp.ROLE_TOOLS["implementer"]]


def test_the_config_printed_without_a_flag_is_as_it_was(project, monkeypatch, capsys):
    monkeypatch.setattr(A, "polyctl_program", lambda: "/opt/polyctl/bin/polyctl")
    assert cli.main(["-C", project["root"], "mcp", "config"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{"):])["mcpServers"]["polyctl"]["args"] == ["-C", project["root"], "mcp", "serve"]


def _restrict(root, relative, *flags):
    path = Path(root, *relative.split("/"))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["mcpServers"]["polyctl"]["args"] += flags
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")


@pytest.mark.parametrize("written, kept", [
    (["--no-write"], ["--no-write"]), (["--no-write", "--no-read"], ["--no-read", "--no-write"]),
    (["--no-w"], ["--no-write"]),                          # as the command line takes it
    (["--allow-verify"], []),                              # what init did with it before: a wider server is not kept
], ids=["no-write", "both", "cut short", "allow-verify"])
def test_init_never_reopens_a_class_a_registration_closes(project, monkeypatch, written, kept):
    root = project["root"]
    monkeypatch.setattr(skillkit.shutil, "which", lambda name, *args, **kwargs: None)
    skillkit.register_mcp(root, {"kiro"}, exe="/x/polyctl")
    _restrict(root, ".kiro/settings/mcp.json", *written)

    skillkit.register_mcp(root, {"kiro"}, exe="/moved/polyctl")      # what init writes anew: another program

    assert _registered(root, ".kiro/settings/mcp.json") == ["-C", root, "mcp", "serve", "--role", "implementer", *kept]
    assert skillkit.register_mcp(root, {"kiro"}, exe="/moved/polyctl") == {"kiro": "kept"}


def test_a_registration_a_person_restricted_is_not_vouched_for_as_polyctl_s_own(project):
    """polyctl writes no such flag itself, so a person sees the file rather than init recording it as seen."""
    root, ours = project["root"], []
    skillkit.register_mcp(root, {"claude-code"}, exe="/x/polyctl")
    _restrict(root, ".mcp.json", "--no-write")

    assert skillkit.register_mcp(root, {"claude-code"}, exe="/x/polyctl", ours=ours) == {"claude-code": "kept"}

    assert [data for _, data in ours] and all(data != Path(root, ".mcp.json").read_bytes() for _, data in ours)


def test_init_and_the_removal_take_a_read_only_registration_as_polyctl_s(tmp_path, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run([A.git_binary(), "init", "-q"], cwd=root, check=True)
    arguments = dict(profile=None, agent="claude-code", no_mcp=False)
    assert cli.cmd_init({"root": str(root)}, _init_args(**arguments)) == 0, capsys.readouterr().out
    _restrict(root, ".mcp.json", "--no-write")

    assert cli.cmd_init({"root": str(root)}, _init_args(**arguments)) == 0, capsys.readouterr().out

    assert _registered(root, ".mcp.json")[-1] == "--no-write"
    found, unread = cli._mcp_entries(str(root))
    assert [path for path, _, _ in found] == [str(root / ".mcp.json")] and not unread
    path, key, remove_when_empty = found[0]
    cli._drop_mcp_entry(path, key, remove_when_empty, str(root))
    assert not (root / ".mcp.json").exists() or "polyctl" not in json.loads(
        (root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def test_docs_mcp_names_the_switch_of_each_class():
    text = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    rows = {access: (state, flag) for access, state, flag in re.findall(
        r"^\| (read|write|run) \| (open|closed) \| `(--[a-z-]+)`", text, re.M)}

    assert rows == {"read": ("open", mcp.CLOSING_FLAGS["read"]), "write": ("open", mcp.CLOSING_FLAGS["write"]),
                    "run": ("closed", mcp.ALLOW_RUN)}
