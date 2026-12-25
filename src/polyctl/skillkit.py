"""The playbook, and putting it where the agents read.

`polyctl init` used to leave a repository with the files and a short steering note;
the rest of how to behave lived in one architect's head. That is the wrong
place for it: the promise of this tool is "add it and hand the project to the
agent already running", and the agent can only keep that promise if it knows
what the architect knows — the roles, the loop, what authority is, how to talk,
how to measure, what never to do, and every command. So the playbook ships
inside the package and is written, on init, in the dialect each agent reads.
One source, one rendering per harness, and a test that fails when a command is
missing from it.

Which harnesses there are, what each leaves in a repository, where its playbook
and its MCP registration go: all of that is declared by the adapters (#76). This
module reads the declarations and names no harness itself.
"""
import json
import os
import re
import shutil
import shlex
import subprocess

from . import lib as A, matrix as M, storage
UTF8 = "utf-8"    # every text file polyctl writes or reads; Windows would otherwise use cp1252

MARK_START = "<!-- polyctl-playbook:start -->"
MARK_END = "<!-- polyctl-playbook:end -->"
SKILL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skill", "SKILL.md")
SHARED_RULE_FILE = "AGENTS.md"      # the cross-harness convention; a harness's own rule file is declared


def playbook():
    """(frontmatter, body) of the packaged playbook."""
    text = open(SKILL_PATH, encoding=UTF8).read()
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        return text[:end + 5], text[end + 5:].lstrip("\n")
    return "", text


def _escapes(rel):
    """Whether a declared setup path leaves the repository by its words: absolute, a home (`~`), a drive or a `..`."""
    text = str(rel or "").replace("\\", "/")
    return not text or text.startswith(("/", "~")) or text[1:2] == ":" or ".." in text.split("/")


def _local(root, rel):
    """`rel` inside the repository `root`, or None where it would leave it (HARNESS-SETUP-2).

    A setup path is an adapter's word, and the project's adapter layer is one an agent can write: a
    playbook, a rule file or an MCP file declared as `../x` was written outside the project, `polyctl remove`
    deleted it there, and a home path such as opencode's `~/.config/...` was written into the project as
    a directory named `~`. The path is held to the repository by its words and by where it resolves.
    """
    if _escapes(rel):
        return None
    path = os.path.join(root, *str(rel).split("/"))
    real = os.path.realpath(root)
    try:
        return path if os.path.commonpath([real, os.path.realpath(path)]) == real else None
    except ValueError:
        return None


def setup_adapters(root=None, agents=None):
    """[(id, adapter)] for every adapter that declares how polyctl is set up in a repository, by id (#76).

    An adapter takes part when it declares a playbook, a coordination file or an MCP
    registration. With `agents`, only those.
    """
    out = []
    for ident, entry in sorted(A.adapter_catalog(root).items()):
        adapter = entry["adapter"]
        if entry["problem"] or (agents is not None and ident not in agents):
            continue
        directives = adapter.get("directives") or {}
        if directives.get("playbook") or directives.get("coordination") or adapter.get("mcp"):
            out.append((ident, adapter))
    return out


def resolve_agent(name, root=None):
    """An adapter id for a name a person typed: the id itself, or a vendor's name for it."""
    for vendor in A.vendor_list():
        if vendor.get("id") == name and vendor.get("adapter"):
            return vendor["adapter"]
    return name


def agent_choices(root=None):
    """The names `--agent` accepts: every valid adapter, by adapter id and by vendor name.

    A project's own adapters are among them where `root` names the project: `polyctl -C <repo> init --agent <id>`
    was refused for an adapter the project declared, though init and skill set it up (HARNESS-SETUP-3).
    """
    # A harness with no measured MCP setup still gets the files-only playbook (WARP-ADAPTER).
    ids = {ident for ident, entry in A.adapter_catalog(root).items() if not entry["problem"]}
    names = ids | {vendor["id"] for vendor in A.vendor_list() if vendor.get("adapter") in ids}
    return sorted(names) + ["auto", "all"]


def detect_agents(root, requested="auto"):
    """Which agents read this repository. Cheap signals, each declared by its adapter: directories, files, binaries."""
    if requested and requested not in ("auto", "all"):
        ident = resolve_agent(requested, root)
        return ident, {ident}
    found = set()
    for ident, adapter in setup_adapters(root):
        detect = adapter.get("detect") or {}
        marks = [path for path in (detect.get("dirs") or []) if os.path.isdir(_local(root, path) or "\0")]
        marks += [path for path in (detect.get("files") or []) if os.path.exists(_local(root, path) or "\0")]
        if requested == "all" or marks or any(A.program_path(binary) for binary in detect.get("binaries") or []):
            found.add(ident)
    return None, found or {"generic"}


def _marked(body, header=""):
    """What `_write_marked` writes into a file of its own: `header`, then `body` between the markers."""
    return f"{header}{MARK_START}\n{body.rstrip()}\n{MARK_END}\n"


def _as_written(text):
    """The bytes a text-mode write of `text` leaves on this platform, as `_write_marked` and the MCP merge write it."""
    return text.replace("\n", os.linesep).encode(UTF8)


def _shipped(ident, adapter, read):
    """Whether the adapter polyctl ships as `ident` declares what `adapter` does, as `read` takes it from either.

    What polyctl writes is recorded as seen only where its own declarations say where and in what words: a project's adapter
    layer is a file an agent can write, and a playbook path or header declared there would put an agent's text under
    polyctl's name (HARNESS-SEEN-OWN).
    """
    shipped = A.package_adapters().get(ident)
    return shipped is not None and read(shipped) == read(adapter)


def _write_marked(root, rel, body, header=""):
    """Write `body` between markers in the file `rel` of the project at `root`; replace an earlier rendering; keep the
    rest.

    The file is read and replaced whole in its folder, held open from the root down, and never through a link: a
    `.polyctl/PLAYBOOK.md` or a rule file that was a link had polyctl's block added to the file of the person's it led to, and
    one put on the way after a look did the same (LEADS-ADAPTERS). Such a file is "not written: <why>", and nothing
    else is touched.
    """
    block = _marked(body)
    try:
        raw = storage.read_in_tree(root, rel)
        if raw is None:
            # Made only where nothing stands: one that appeared since the read is not written over.
            done = storage.create_in_tree(root, rel, _as_written(header + block))
            return done if done == "wrote" else "not written: it appeared while polyctl wrote it; run this again"
        # As a text-mode read gave it: every line break read as "\n".
        old = raw.decode(UTF8, "replace").replace("\r\n", "\n").replace("\r", "\n")
        if MARK_START in old and MARK_END in old:
            new = old[:old.index(MARK_START)] + block + old[old.index(MARK_END) + len(MARK_END):].lstrip("\n")
            if new == old:
                return "kept"
            storage.replace_in_tree(root, rel, _as_written(new))
            return "updated"
        # Added after the bytes as they stand, as an append left them.
        storage.replace_in_tree(root, rel, raw + _as_written("\n\n" + block))
        return "appended"
    except storage.InTheWay as exc:
        return f"not written: {exc}"


RULE_POINTER = ("## polyctl\n\nThis repository runs under polyctl. Load the `polyctl` playbook "
                "(`.polyctl/PLAYBOOK.md`, or the `polyctl` skill) before coordinating, implementing or reviewing "
                "here, and start every turn with `polyctl_status` (or `polyctl status`) and `polyctl_inbox` (the mailbox).")


def rule_file_names(root=None):
    """The owner's rule files: each harness's own, as its adapter declares them, then the shared one."""
    own = sorted({name for _, adapter in setup_adapters(root)
                  for name in (adapter.get("directives") or {}).get("rule_files") or []
                  if name != SHARED_RULE_FILE and not _escapes(name)})
    return own + [SHARED_RULE_FILE]


def steering_dirs(root=None):
    """Directories whose every file a harness always reads, as the adapters declare them."""
    return sorted({(adapter.get("directives") or {}).get("steering_dir") for _, adapter in setup_adapters(root)} - {None})


def _through_a_link(rel):
    """Why `rel`, a path an adapter declares within the project by its words, is not written: `_local` found it resolve
    out of the project, which only a link on its way or at its name makes it do (LEADS-ADAPTERS)."""
    return f"{rel} leads out of the project through a link, and polyctl writes through none"


def install_playbook(root, agents, rules=False, ours=None, unwritten=None):
    """Render the playbook for each agent. Returns {relpath: wrote|updated|kept|appended|not written: <why>}.

    Only files polyctl owns are written: the file each adapter declares as its playbook
    and `.polyctl/PLAYBOOK.md`. The owner's rule files sit on the authority boundary: a
    tool that appends instructions to them has, from the reading agent's side,
    issued rules nobody authorised. A coordinator on the second pilot refused
    exactly such lines and escalated them, and was right to. With `rules=True` the
    owner asks for the pointer; otherwise it is printed for them to paste.

    `ours`, a list when given, gets (path, the bytes polyctl's rendering leaves there) for each file a shipped adapter
    declares that holds nothing but polyctl's text when polyctl has written it, for `A.record_harness_written` to record as seen
    where the file holds exactly that (HARNESS-SEEN-OWN).

    `unwritten`, a list when given, gets (relpath, why) for each file not written for what stood in its way - a link,
    or a file where a folder goes - which `_write_marked` reads and writes through none (LEADS-ADAPTERS). A path an
    adapter declares outside the project by its words is no such file: it is the adapter's, said as before.
    """
    front, body = playbook()
    out = {}

    def write(rel, text, header):
        out[rel] = what = _write_marked(root, rel, text, header=header)
        if what.startswith("not written") and unwritten is not None:
            unwritten.append((rel, what[len("not written: "):]))
        return not what.startswith("not written")

    note = ("<!-- No agent reads this file until a rule file points at it. Paste into "
            + " or ".join(rule_file_names(root)) + ": "
            + RULE_POINTER.split("\n\n", 1)[1].replace("\n", " ")
            + " (or run `polyctl init --rules`). `polyctl doctor` reports rules-not-wired until then. -->\n\n")
    write(".polyctl/PLAYBOOK.md", body, note)
    for ident, adapter in setup_adapters(root, agents):
        target = (adapter.get("directives") or {}).get("playbook") or {}
        if not target.get("path"):
            continue
        header = front if target.get("header") == "frontmatter" else str(target.get("header") or "")
        place = _local(root, target["path"])
        if place is None:
            if _escapes(target["path"]):
                out[target["path"]] = "not written: outside the project"
            else:
                out[target["path"]] = "not written: " + _through_a_link(target["path"])
                if unwritten is not None:
                    unwritten.append((target["path"], _through_a_link(target["path"])))
            continue
        if write(target["path"], body, header) and ours is not None \
                and _shipped(ident, adapter, lambda a: (a.get("directives") or {}).get("playbook")):
            ours.append((place, _as_written(_marked(body, header))))
    if rules:
        own = any(name != SHARED_RULE_FILE for _, adapter in setup_adapters(root, agents)
                  for name in (adapter.get("directives") or {}).get("rule_files") or [])
        shipped = {name for adapter in A.package_adapters().values()
                   for name in (adapter.get("directives") or {}).get("rule_files") or []} | {SHARED_RULE_FILE}
        planned = [name for name in rule_file_names(root)
                   if os.path.lexists(os.path.join(root, name)) or name == SHARED_RULE_FILE and not own]
        links = {}
        for name in planned:
            p = os.path.join(root, name)
            if os.path.islink(p):
                # Resolve only to choose among writes this run already makes. Never write through this link;
                # the target still goes through the tree primitive, even if the link changes (LEADS-ADAPTERS).
                try:
                    target = os.path.relpath(os.path.realpath(p), os.path.realpath(root)).replace(os.sep, "/")
                except ValueError:
                    # Windows has no relative path across drives or shares; name the refusal (LEADS-ADAPTERS).
                    why = _through_a_link(name)
                    out[name] = "not written: " + why
                    if unwritten is not None:
                        unwritten.append((name, why))
                    continue
                links[name] = target
                continue
            header = "# Agents\n\n" if name == SHARED_RULE_FILE else ""
            if write(name, RULE_POINTER, header) and ours is not None and name in shipped:
                ours.append((p, _as_written(_marked(RULE_POINTER, header))))
        for name, target in links.items():
            if target in planned and target not in links and target in out and not out[target].startswith("not written"):
                out[name] = f"link to {target}; pointer written there once"
            else:
                write(name, RULE_POINTER, "")
    return out


def _toml_string_body(value):
    """`value` escaped as the inside of a double-quoted TOML string (#71).

    A manual snippet quotes `{exe}` and `{root}`, and a TOML basic string reads a
    backslash as an escape: a Windows root, C:\\Users\\..., began with a \\U the parser
    refused. Backslashes and quotes are escaped, and control characters written as
    \\uXXXX, which JSON and YAML double-quoted strings read the same way.
    """
    out = []
    for char in str(value):
        if char in "\\\"":
            out.append("\\" + char)
        elif char < " " or char == "\x7f":
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return "".join(out)


def registration_role(root, ident):
    """The role the polyctl MCP registration for harness `ident` names in this project, or None (MCP-ROLES).

    Read from the project's role blocks: the roles whose block, or a reviewer's fallback, runs
    a harness that reads the registration. That is every harness whose adapter declares the
    same file, since two harnesses can read one file and a file holds one `polyctl` entry; a
    registration a person adds by hand is read by its own harness alone. Exactly one role names
    it. Several, or none, name nothing, and the server serves every tool, as before roles
    existed: a registration read by two roles' sessions cannot hold either to its own tools,
    and naming one would take tools from the other. A project on a capability matrix binds its
    roles to declared tools rather than to harnesses, and its registrations name none.
    """
    adapters = dict(setup_adapters(root))
    declared = ((adapters.get(ident) or {}).get("mcp") or {}).get("file")
    readers = {ident} | {other for other, adapter in adapters.items()
                         if declared and (adapter.get("mcp") or {}).get("file") == declared}
    document = A.project_config_document(root)["config"]
    if not isinstance(document, dict) or M.is_strict(document):
        return None
    cfg = A.resolve_roles(root, dict(document))
    held = set()
    for role in A.ROLE_BLOCKS:
        block = cfg.get(role) if isinstance(cfg.get(role), dict) else {}
        runs = [block]
        if role == "reviewer":
            runs += list(block.get("fallbacks") or [])
        if any(A.block_adapter(each) in readers for each in runs):
            held.add(role)
    return held.pop() if len(held) == 1 else None


def _snippet(template, exe, root, args):
    """A manual registration's snippet with `{exe}`, `{root}` and `{args}` filled in one pass.

    One pass, so a value holding a placeholder's spelling is never filled again. `{args}` is the
    server's arguments as a bracketed list of double-quoted strings, each escaped as `{root}` is.
    """
    values = {"exe": _toml_string_body(exe), "root": _toml_string_body(root),
              "args": "[" + ", ".join(f'"{_toml_string_body(arg)}"' for arg in args) + "]"}
    return re.sub(r"\{(exe|root|args)\}", lambda match: values[match.group(1)], str(template or ""))


def _closed_flags(entry):
    """The flags closing an access class that a registered `polyctl` entry gives its server, whole and in one order
    (FAB-792). `polyctl mcp serve` takes a flag cut short, `--no-w`, so one written so counts."""
    from .mcp import CLOSING_FLAGS
    args = entry.get("args") if isinstance(entry, dict) else None
    words = [word for word in args if isinstance(word, str) and len(word) > len("--no-")] if isinstance(args, list) else []
    return [flag for flag in CLOSING_FLAGS.values() if any(flag.startswith(word) for word in words)]


def register_mcp(root, agents, exe=None, ours=None, unwritten=None):
    """Register the polyctl MCP server for each agent, in the file its adapter declares.

    Merged, never clobbered: other servers in the same file survive. Returns
    {agent: what happened}. A harness that keeps its servers in a user-level file
    gets the snippet its adapter declares, and the human decides. Each registration
    names the role its readers hold in this project, when they hold one (`registration_role`).

    An entry that closes an access class, `--no-read` or `--no-write`, keeps it closed when it is written again: a person
    restricted that server, and an init that wrote the entry anew would have served every tool from then on without
    a word (FAB-792). polyctl itself closes none, so a file holding such a flag is not in `ours` and a person sees it.

    `ours`, a list when given, gets (path, the bytes a file holding polyctl's entry alone has) for each file a shipped
    adapter declares, as install_playbook's does (HARNESS-SEEN-OWN). One the harness's own `register` command wrote is
    in that harness's words, not polyctl's, and is left for a person to see.

    The file is read and replaced whole in its folder, held open from the root down, never through a link: one that
    was a link, or was made one after `_local` looked where it resolves, had the person's file it led to read and
    written over with polyctl's entry beside what it held (LEADS-ADAPTERS). `unwritten`, a list when given, gets
    (file, why) for each registration not written for what stood in its way, as install_playbook's does. A harness's
    own `register` command cannot promise that: known JSON formats use polyctl's merge, other formats are refused.
    """
    # The polyctl the registration names runs as the person whenever a harness starts it: one named by an absolute path,
    # never one the current directory holds (WINDOWS-NO-CWD-EXEC).
    exe = exe or A.polyctl_program()
    out = {}

    def merge(rel, server, key="mcpServers", extra=None):
        data = {}
        raw = storage.read_in_tree(root, rel)
        if raw is not None:
            try:
                data = json.loads(raw.decode(UTF8))
            except ValueError:
                data = {}
        servers = data.setdefault(key, {})
        entry = dict(server, args=server["args"] + _closed_flags(servers.get("polyctl")))
        entry.update(extra or {})
        if servers.get("polyctl") == entry:
            return "kept"
        servers["polyctl"] = entry
        storage.replace_in_tree(root, rel, _as_written(json.dumps(data, indent=2)))
        return "registered"

    def refused(ident, rel, why):
        out[ident] = f"not written: {why}; add polyctl to it by hand, or make it a file of the project's own and run polyctl " \
                     "init again"
        if unwritten is not None:
            unwritten.append((rel, why))

    for ident, adapter in setup_adapters(root, agents):
        mcp = adapter.get("mcp") or {}
        if exe is None and (mcp.get("manual") or mcp.get("file")):
            # A registration naming a program that is not there starts nothing, and says nothing of why (the review
            # of WINDOWS-NO-CWD-EXEC): none is written until polyctl can be named by an absolute path.
            out[ident] = ("not registered: no polyctl program to name - none is on PATH and this polyctl was not started from "
                          "one; put polyctl on PATH and run polyctl init again")
            continue
        role = registration_role(root, ident)
        args = ["-C", root, "mcp", "serve"] + (["--role", role] if role else [])
        if mcp.get("manual"):
            out[ident] = f"manual: add to {mcp['manual']}\n{_snippet(mcp.get('snippet'), exe, root, args)}"
            continue
        if not mcp.get("file"):
            continue
        path = _local(root, mcp["file"])
        if path is None:
            if _escapes(mcp["file"]):
                out[ident] = f"not written: {mcp['file']} lies outside the project; add polyctl to it by hand"
            else:
                refused(ident, mcp["file"], _through_a_link(mcp["file"]))
            continue
        server = {"command": exe, "args": args}
        # A command named for a person comes from a shipped adapter alone (HARNESS-SETUP-2, LEADS-ADAPTERS).
        register = ((A.package_adapters().get(ident) or {}).get("mcp") or {}).get("register") or []
        key, extra = mcp.get("key", "mcpServers"), mcp.get("extra")
        known = mcp.get("format", "json" if mcp["file"].lower().endswith(".json") else None) == "json"
        if not known:
            command = [part.replace("{exe}", exe).replace("{args}", json.dumps(args)) for part in register]
            why = "polyctl cannot write this MCP format through no link"
            if command:
                why += "; run this command yourself: " + shlex.join(command)
            refused(ident, mcp["file"], why)
            continue
        try:
            out[ident] = merge(mcp["file"], server, key, extra)
        except storage.InTheWay as exc:
            refused(ident, mcp["file"], str(exc))
            continue
        if ours is not None and _shipped(ident, adapter, lambda a: a.get("mcp")):
            ours.append((path, _as_written(json.dumps({key: {"polyctl": dict(server, **(extra or {}))}}, indent=2))))
    return out


def polyctl_files(root=None):
    """(paths, [(mcp file, server, remove when empty)]) polyctl may have written for any harness, for `polyctl remove`.

    The paths are those the adapter the package ships under each id declares. A user's or a project's layer is a
    file the agents it describes can write, and `"polyctl_files": ["src/"]` there had the removal delete the project's
    source: what a layer names beyond them is layer_polyctl_files', which the removal names and leaves (REMOVE-SHIPPED).
    An MCP file stays every adapter's, since only the `polyctl` entry that runs polyctl's server is taken from it.
    """
    paths, mcp_files = [], []
    shipped = A.package_adapters()
    for ident, adapter in setup_adapters(root):
        own = ((shipped.get(ident) or {}).get("directives") or {}).get("polyctl_files") or []
        paths += [path for path in own if path not in paths and not _escapes(path)]
        mcp = adapter.get("mcp") or {}
        if mcp.get("file") and not _escapes(mcp["file"]):
            mcp_files.append((os.path.join(*mcp["file"].split("/")), "polyctl", bool(mcp.get("remove_when_empty"))))
    return paths, mcp_files


def layer_polyctl_files(root=None):
    """The paths a user's or a project's adapter layer names as polyctl's and no shipped adapter does: `polyctl remove` names
    them and deletes none, since an agent can write the layer (REMOVE-SHIPPED)."""
    shipped, _ = polyctl_files(root)
    out = []
    for _, adapter in setup_adapters(root):
        for path in (adapter.get("directives") or {}).get("polyctl_files") or []:
            if isinstance(path, str) and path not in shipped and path not in out and not _escapes(path):
                out.append(path)
    return out


def next_steps(agents, registered):
    """What the human has to do now — the one thing the tool cannot do for them."""
    names = [adapter.get("name") or ident for ident, adapter in setup_adapters(None, agents)]
    lines = []
    if names:
        notes = [(adapter.get("mcp") or {}).get("approval") for ident, adapter in setup_adapters(None, agents)
                 if ident in registered]
        approval = "".join(" " + note for note in notes if note)
        lines.append(f"Start or restart {' / '.join(names)} in this directory so the `polyctl` MCP "
                     f"tools load (registered: "
                     f"{', '.join(f'{k}: {v.splitlines()[0]}' for k, v in registered.items())}).{approval}")
    else:
        lines.append("No MCP-capable agent detected; the mailbox protocol works from the files alone.")
    lines.append("Then `polyctl doctor` — binaries, channels, watchdog — and `polyctl email setup` if it says no channel.")
    lines.append("Write the first slice into .polyctl/backlog.md with an acceptance boundary; the agent takes it from there.")
    return lines


def rules_wired(root):
    """Does any file the agents read point at the playbook?

    True when a rule file mentions the playbook or the skill, None when no
    playbook has been installed (nothing to wire), False when the playbook is
    there and nothing references it — written, not in force.
    """
    if not os.path.exists(os.path.join(root, ".polyctl", "PLAYBOOK.md")):
        return None
    needles = ("PLAYBOOK.md", "skills/polyctl", "polyctl-playbook", "polyctl-coordination", "polyctl")
    candidates = [os.path.join(root, name) for name in rule_file_names(root)]
    for steering in steering_dirs(root):
        place = _local(root, steering)
        if place and os.path.isdir(place):
            candidates += [os.path.join(place, f) for f in os.listdir(place)]
    # A harness can discover skills without declaring how polyctl sets up MCP or rules (WARP-ADAPTER).
    for entry in A.adapter_catalog(root).values():
        if entry["problem"]:
            continue
        skills = (entry["adapter"].get("directives") or {}).get("skills_dir")
        place = _local(root, skills)
        if place and os.path.isdir(os.path.join(place, "polyctl")):
            return True                  # a skill is discovered by the agent on its own
    for p in candidates:
        try:
            if any(n in open(p, encoding="utf-8", errors="replace").read() for n in needles):
                return True
        except OSError:
            continue
    return False
