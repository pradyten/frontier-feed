"""Tests for scripts/check_staged.py, the hard-rule check run by the git hook, the Claude Code hook
and CI (#29). Each test builds a throwaway git repo; nothing touches this repo's index."""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_staged", ROOT / "scripts" / "check_staged.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)

# Built at runtime so no secret-shaped string sits in the repo (or trips push protection).
FAKE_KEY = "sk-" + "ant-" + "api03-" + "x" * 40


def git(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=check)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / "README.md").write_text("hello\n")
    git(tmp_path, "add", "README.md")
    git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def stage(repo, path, text):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    git(repo, "add", "-f", path)          # -f: .gitignore alone must not be the only guard


def test_staged_dummy_secret_is_blocked(repo):
    stage(repo, "backend/settings.py", f'KEY = "{FAKE_KEY}"\n')
    problems = cs.staged(cwd=repo)
    assert problems == ["backend/settings.py:1: possible Anthropic API key"]
    assert FAKE_KEY not in "\n".join(problems)          # never echoes the secret itself


def test_staged_eval_output_is_blocked(repo):
    stage(repo, "eval/out/v7_dev.json", "{}\n")
    assert any(p.startswith("eval/out/v7_dev.json") for p in cs.staged(cwd=repo))


def test_clean_change_passes(repo):
    stage(repo, "backend/x.py", 'import os\nKEY = os.environ["ANTHROPIC_API_KEY"]\n')
    stage(repo, "config/reader_profile.example.yaml", "reader: generic\n")
    assert cs.staged(cwd=repo) == []


@pytest.mark.parametrize("path", [
    "config/reader_profile.local.yaml", "config/concept_state.local.yaml", ".env", "keys/server.pem",
    "data/s4/review.json", "eval/papers/p.pdf", "eval/labels/l.csv", "eval/commentary/c.json",
    "backend/spikes/out/x.json", "eval/out/texts/s1/a.html", "cards.json", ".claude/settings.local.json",
    "scheduler/wrangler.toml", "scheduler/wrangler.jsonc", "scheduler/.dev.vars",
])
def test_forbidden_paths(path):
    assert cs.forbidden(path)


@pytest.mark.parametrize("path", [
    "config/reader_profile.example.yaml", ".env.example", "config/pipeline.yaml",
    "android/app/src/main/java/ff/data/Repo.kt", "backend/frontier_feed/data/x.py",
    "backend/frontier_feed/cards/checks.py", "prompts/card_v7.txt", ".claude/settings.json",
    "scheduler/wrangler.example.toml", "scheduler/src/index.js",
])
def test_allowed_paths(path):
    assert not cs.forbidden(path)


@pytest.mark.parametrize("line,flagged", [
    ("ghp_" + "a" * 36, True),
    ("-----BEGIN RSA " + "PRIVATE KEY-----", True),
    ("OPENALEX_API_KEY=" + "q" * 24, True),
    ('OPENALEX_API_KEY = os.environ["OPENALEX_API_KEY"]', False),
    ("ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY", False),
    ("ANTHROPIC_API_KEY=<your key>", False),
    ("max_tokens: 16000", False),
])
def test_secret_patterns(line, flagged):
    assert bool(cs.secrets_in({"f.txt": [(1, line)]})) == flagged


def test_claude_hook_blocks_commit_with_secret(repo, capsys):
    stage(repo, "notes.txt", f"{FAKE_KEY}\n")
    code = cs.claude_hook(json.dumps({"cwd": str(repo), "tool_input": {"command": 'git commit -m "wip"'}}))
    assert code == 2 and "Anthropic API key" in capsys.readouterr().err


def test_claude_hook_allows_clean_commit(repo):
    stage(repo, "notes.txt", "fine\n")
    assert cs.claude_hook(json.dumps({"cwd": str(repo), "tool_input": {"command": "git commit -m ok"}})) == 0


@pytest.mark.parametrize("cmd,skips", [
    ("git commit --no-verify -m x", True),
    ("git commit --no-verif -m x", True),          # git accepts unambiguous prefixes
    ("git commit -n -m x", True),
    ("git commit -anm x", True),
    ("git add . && git commit -an -m wip", True),
    ("git -C . commit --no-verify -m x", True),
    ('git commit -m "skip -n and --no-verify in a message"', False),
    ("git commit -m -n", False),
    ("git commit -am 'fix: tests'", False),
    ("git commit -uno -m x", False),               # -u takes an attached value
    ("git commit -m x\necho -n hi", False),        # a newline ends the commit command
    ("git log -n 3 && git commit -m ok", False),
    ("git commit --no-verbose -m x", False),
])
def test_skipping_hooks_is_detected(cmd, skips):
    assert cs.skips_hooks(cmd) == skips


@pytest.mark.parametrize("cmd,stages", [
    ("git commit -m x", False),
    ("git commit -am x", True),
    ("git commit --all -m x", True),
    ("git commit -m x scripts/a.py", True),
    ("git commit -F msg.txt", False),
])
def test_commit_that_stages_files_is_detected(cmd, stages):
    assert cs.commit_flags(cmd)["stages"] == stages


def test_claude_hook_sees_files_a_compound_command_will_add(repo, capsys):
    """`git add -A && git commit`: PreToolUse runs before the add, so the index is still empty."""
    (repo / "notes.txt").write_text(f"{FAKE_KEY}\n")
    (repo / "data").mkdir()
    (repo / "data" / "app.json").write_text("{}\n")
    hook = {"cwd": str(repo), "tool_input": {"command": "git add -A && git commit -m wip"}}
    assert cs.claude_hook(json.dumps(hook)) == 2
    err = capsys.readouterr().err
    assert "notes.txt:1: possible Anthropic API key" in err and "data/app.json" in err


def test_claude_hook_checks_commit_all_on_tracked_changes(repo, capsys):
    (repo / "README.md").write_text(f"hello\n{FAKE_KEY}\n")
    hook = {"cwd": str(repo), "tool_input": {"command": "git commit -am wip"}}
    assert cs.claude_hook(json.dumps(hook)) == 2 and "README.md:2" in capsys.readouterr().err


def test_claude_hook_checks_forced_add_of_ignored_file(repo):
    (repo / ".gitignore").write_text("eval/out/\n")
    (repo / "eval" / "out").mkdir(parents=True)
    (repo / "eval" / "out" / "cards.json").write_text("{}\n")
    hook = {"cwd": str(repo), "tool_input": {"command": "git add -f eval/out/cards.json && git commit -m x"}}
    assert cs.claude_hook(json.dumps(hook)) == 2


def test_prompt_rule():
    paths = ["prompts/card_v7.txt", "backend/x.py"]
    assert cs.prompt_rule(paths, "## What changed\nstuff")
    assert cs.prompt_rule(paths, "## Eval summary\n")                  # heading alone isn't a summary
    assert not cs.prompt_rule(paths, "## Eval summary (card eval, dev set)\n- span check 97%\n")
    assert not cs.prompt_rule(paths, "### Eval summary\nTriage eval named in #50: 92% agreement.")
    assert not cs.prompt_rule(["prompts/README.md", "backend/x.py"], "")   # docs, not a prompt
    assert cs.prompt_rule(paths, "## Eval summary\r\n\r\n## What's new\r\nx")   # empty section
    assert not cs.prompt_rule(paths, "## Eval summary\r\nCard eval: pass\r\n")


def test_range_mode_checks_each_commit(repo):
    """A file added in one commit and deleted in the next stays in the history: still caught."""
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    stage(repo, "eval/out/x.json", "{}\n")
    git(repo, "commit", "-q", "-m", "oops")
    git(repo, "rm", "-q", "eval/out/x.json")
    git(repo, "commit", "-q", "-m", "remove")
    problems, paths = cs.in_range(f"{base}..HEAD", cwd=repo)
    assert any("eval/out/x.json" in p for p in problems) and paths == []


def test_unusual_file_names_are_reported_plainly(repo):
    stage(repo, "café notes.txt", f"{FAKE_KEY}\n")
    assert cs.staged(cwd=repo) == ["café notes.txt:1: possible Anthropic API key"]


def test_range_mode_sees_committed_files(repo):
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    stage(repo, "prompts/triage_v2.txt", "prompt\n")
    stage(repo, "data/app.json", "{}\n")
    git(repo, "commit", "-q", "-m", "change")
    problems, paths = cs.in_range(f"{base}...HEAD", cwd=repo)
    assert "prompts/triage_v2.txt" in paths and any("data/app.json" in p for p in problems)


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh for the git hook")
def test_git_pre_commit_hook_blocks_end_to_end(repo):
    """The real hook: copy it and the scripts into the throwaway repo, enable it, try to commit."""
    for rel in (".githooks/pre-commit", "scripts/check_staged.sh", "scripts/check_staged.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, repo / rel)
    git(repo, "config", "core.hooksPath", ".githooks")
    stage(repo, "eval/out/cards.json", "{}\n")
    r = git(repo, "commit", "-q", "-m", "should fail", check=False)
    assert r.returncode != 0 and "eval/out/cards.json" in r.stderr
    git(repo, "rm", "-q", "--cached", "eval/out/cards.json")
    stage(repo, "ok.txt", "fine\n")
    assert git(repo, "commit", "-q", "-m", "ok", check=False).returncode == 0
