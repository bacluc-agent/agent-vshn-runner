"""Validate the invariants of model-deny-list.txt and its workflow wiring.

hourly-issue.yml, opencode.yml and refine-issues.yml feed this file to
`grep -Ev -f`, so every line is a live extended regex: a blank line would
match every model and deny everything, an invalid pattern would make grep
itself fail at runtime, and a pipe in a comment would create alternation
that could deny a valid model.
"""

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DENY_LIST = REPO_ROOT / "scripts" / "model-deny-list.txt"
WORKFLOWS = [
    REPO_ROOT / ".github" / "workflows" / "opencode.yml",
    REPO_ROOT / ".github" / "workflows" / "refine-issues.yml",
    REPO_ROOT / ".github" / "workflows" / "hourly-issue.yml",
]


def read_lines():
    return DENY_LIST.read_text().splitlines()


def is_denied(model):
    result = subprocess.run(
        ["grep", "-Ev", "-f", str(DENY_LIST)],
        input=model,
        capture_output=True,
        text=True,
    )
    return result.returncode == 1


def test_no_blank_lines():
    lines = read_lines()
    assert lines
    assert all(line.strip() for line in lines)


def test_every_line_compiles_as_regex():
    for line in read_lines():
        re.compile(line)


def test_comment_lines_contain_no_pipe():
    for line in read_lines():
        if line.lstrip().startswith("#"):
            assert "|" not in line


def test_comment_lines_contain_a_space():
    for line in read_lines():
        if line.lstrip().startswith("#"):
            assert " " in line


def test_denies_b_reachable_weak_models():
    for model in [
        "opencode/nemotron-3-ultra-free",
        "opencode/nemotron-3.5-free",
        "opencode/ling-3.0-flash-fin-free",
        "opencode/mimo-v2.5-free",
        "opencode/mimo-v2.6-flash-free",
        "vshn-llm-router/opencode/mimo-v2.6-flash",
        "vshn-us-ai/subscription.opencode/mimo-v2.6-flash",
        "opencode/muse-spark-1.3-contributor-free",
        "opencode/space-bunny-free",
        "opencode/longcat-2.5-preview-free",
        "opencode/inkling-2-small-free",
        "opencode/iceman-free",
    ]:
        assert is_denied(model), f"{model} must be deny-listed"


def test_keeps_b_reachable_models():
    for model in [
        "opencode/big-pickle",
        "opencode/beam-free",
        "vshn-llm-router/opencode/glm-5.3-flash",
        "vshn-llm-router/opencode/qwen3.8-flash",
        "vshn-llm-router/opencode/longcat-2.0",
        "vshn-us-ai/subscription.opencode/glm-5.3-flash",
    ]:
        assert not is_denied(model), f"{model} must be kept"


def test_workflows_use_the_shared_deny_list():
    for workflow in WORKFLOWS:
        text = workflow.read_text()
        assert "scripts/model-deny-list.txt" in text, workflow
        assert r"(ling-3\.0-flash-fin|mimo-v2\.5)" not in text, workflow
