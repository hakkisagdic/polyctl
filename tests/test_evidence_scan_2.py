# gate: kritik
"""A secret assigned to the name it goes by in an environment is redacted (EVIDENCE-SCAN-2).

The retrospective review of EVIDENCE-SCAN found the assigned-secret rule reading its name between `\b`
boundaries, which an underscore is not: DB_PASSWORD, CLIENT_SECRET and AWS_SECRET_ACCESS_KEY matched
nothing and were written into the repository as they were. And Slack's app-level tokens, `xapp-`, were
not the Slack tokens the rule named.
"""
import pytest

from polyctl import lib as A

VALUE = "Q7" + "zX9" * 5                       # fourteen characters of nothing in particular


@pytest.mark.parametrize("line", [
    f'POSTGRES_PASSWORD="{VALUE}"',
    f"DB_PASSWORD={VALUE}",
    f"CLIENT_SECRET={VALUE}",
    f"AWS_SECRET_ACCESS_KEY={VALUE}",
    f"export NPM_TOKEN={VALUE}",
    f'"client_secret": "{VALUE}"',
    f"password = {VALUE}",
])
def test_a_secret_assigned_to_the_name_it_goes_by_is_redacted(line):
    out, hits = A.scan_evidence(f"before {line} after")

    assert hits == ["assigned-secret"] and VALUE not in out and out.startswith("before ")


@pytest.mark.parametrize("line", ["max_tokens=128000", "password: short", "the secret is out", "tokens = 12"])
def test_a_short_value_or_no_assignment_is_left_as_it_is(line):
    assert A.scan_evidence(line) == (line, [])


def test_a_slack_app_level_token_is_redacted():
    token = "xa" + "pp-1-A0123456789-" + "0f" * 8

    assert A.scan_evidence(token)[1] == ["slack-token"]
    assert token not in A.redact(f"log {token}")


OPENAI_KEY = "s" + "k-proj-" + "aB3dE5fG7h" * 3
ANTHROPIC_KEY = "s" + "k-ant-" + "api03-" + "qR7sT9uV1w" * 3
SHORT_SK = "s" + "k-" + "aB3d" * 4


def test_sk_inside_a_word_such_as_a_task_path_is_left_as_it_is():
    path = "/w/archon/task-fab-kit-96e8c3f8-12f5-4f5f-ba1e-09d536889cf1/.venv/bin/python"

    assert A.scan_evidence(path) == (path, [])
    assert A.redact("task-fab-kit-96e8c3f8") == "task-fab-kit-96e8c3f8"


@pytest.mark.parametrize("rule,key", [
    ("openai-key", OPENAI_KEY),
    ("anthropic-key", ANTHROPIC_KEY),
])
@pytest.mark.parametrize("template", [
    "{key}",
    " {key}",
    "OPENAI_API_KEY={key}",
    '"{key}"',
    "/{key}",
])
def test_sk_keys_still_redact_after_non_word_boundaries(rule, key, template):
    out, hits = A.scan_evidence(template.format(key=key))

    assert key not in out
    assert out == template.format(key=f"[redacted:{rule}]")
    assert hits == [rule]


@pytest.mark.parametrize("template", [
    "{key}",
    " {key}",
    "OPENAI_API_KEY={key}",
    '"{key}"',
    "/{key}",
])
def test_redact_masks_sk_key_after_non_word_boundaries(template):
    assert A.redact(template.format(key=SHORT_SK)) == template.format(key="[redacted]")
