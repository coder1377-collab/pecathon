from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.tools import (
    MAX_OUTPUT_CHARS,
    SandboxWorkspace,
    _scrub_secret,
    clone_git_repo_to_temp,
    derive_repo_label,
    is_git_url,
    parse_github_owner_repo,
    push_changes_to_github,
    truncate_output,
)


def _create_sample_repo(root: Path) -> Path:
    repo = root / "sample_repo"
    repo.mkdir()
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return repo


def test_path_validation_blocks_traversal(tmp_path: Path):
    repo = _create_sample_repo(tmp_path)
    ws = SandboxWorkspace(repo)
    try:
        assert ws.read_file("app.py").startswith("def add")

        with pytest.raises(PermissionError):
            ws.read_file("../outside.txt")

        with pytest.raises(PermissionError):
            ws.write_file("../../evil.txt", "nope")

        with pytest.raises(PermissionError):
            ws.resolve_safe_path("/etc/passwd")
    finally:
        ws.cleanup()


def test_command_allowlist_and_clean_env(tmp_path: Path, monkeypatch):
    repo = _create_sample_repo(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-do-not-leak")
    ws = SandboxWorkspace(repo, configured_test_command=f"{sys.executable} -m pytest -q")
    ws.detect_project_context()
    try:
        # Allowed commands
        res_ls = ws.run_command(["ls"])
        assert res_ls.exit_code == 0
        assert "app.py" in res_ls.output

        res_cat = ws.run_command(["cat", "app.py"])
        assert res_cat.exit_code == 0
        assert "def add" in res_cat.output

        # Disallowed commands
        for bad_cmd in (["rm", "-rf", "."], ["bash", "-c", "echo hi"], ["curl", "https://example.com"], ["git", "push"], ["cat", "/etc/passwd"]):
            with pytest.raises(PermissionError):
                ws.run_command(bad_cmd)

        # Clean env check: secrets not leaked into sandbox env
        clean = ws._clean_env()
        assert "GEMINI_API_KEY" not in clean
        assert clean["HOME"] == str(ws.temp_home)
    finally:
        ws.cleanup()


def test_output_truncation_and_diff_and_secret_scan(tmp_path: Path):
    repo = _create_sample_repo(tmp_path)
    ws = SandboxWorkspace(repo)
    try:
        long_text = "x" * (MAX_OUTPUT_CHARS + 500)
        truncated = truncate_output(long_text)
        assert len(truncated) <= MAX_OUTPUT_CHARS + 20
        assert truncated.startswith("...(truncated)\n")

        # Write edit in sandbox -> original repo must remain untouched
        ws.write_file("app.py", "def add(a, b):\n    return a + b\n")
        assert "return a - b" in (repo / "app.py").read_text(encoding="utf-8")

        diff_text, adds, dels, changed = ws.compute_unified_diff()
        assert changed == ["app.py"]
        assert adds == 1 and dels == 1
        assert "diff --git a/app.py b/app.py" in diff_text

        # Secret scan check (construct test secret string dynamically so scanner tests cleanly)
        fake_prefix = "whsec_"
        fake_secret = fake_prefix + "1234567890abcdef1234"
        ws.write_file("config.py", f'WEBHOOK_SECRET = "{fake_secret}"\n')
        findings = ws.scan_secrets()
        assert len(findings) >= 1
        assert findings[0].file == "config.py"
    finally:
        ws.cleanup()


def test_git_url_validation_and_repo_label():
    assert is_git_url("https://github.com/acme/billing-service.git")
    assert not is_git_url("/tmp/local-repo")
    assert derive_repo_label("https://github.com/acme/billing-service.git") == "acme/billing-service"
    assert derive_repo_label("/Users/dev/my-app") == "my-app"

    for bad_url in ("file:///etc/passwd", "ext::sh -c id", "https://github.com/acme/repo with spaces", "-uorigin"):
        with pytest.raises(ValueError):
            clone_git_repo_to_temp(bad_url)


def test_github_push_helper_commits_pushes_and_redacts_token(tmp_path: Path, monkeypatch):
    import subprocess
    import app.tools as tools_mod

    assert parse_github_owner_repo("https://github.com/coder1377-collab/a-demo-for-shogun.git") == (
        "coder1377-collab",
        "a-demo-for-shogun",
    )
    assert parse_github_owner_repo("https://gitlab.com/foo/bar") is None

    fake_token = "ghp_superSecretTokenValue12345"
    assert fake_token not in _scrub_secret(f"remote rejected {fake_token}", fake_token)

    clone_dir = tmp_path / "clone"
    sandbox_dir = tmp_path / "sandbox"
    clone_dir.mkdir()
    sandbox_dir.mkdir()
    (sandbox_dir / "index.html").write_text("<h1>Hello</h1>\n", encoding="utf-8")

    # Path traversal blocked before git runs
    with pytest.raises(PermissionError):
        push_changes_to_github(
            clone_dir=clone_dir,
            sandbox_workdir=sandbox_dir,
            changed_files=["../escape.txt"],
            repo_url="https://github.com/coder1377-collab/a-demo-for-shogun",
            mission_id="mission_009",
            commit_title="Add index.html",
            github_token=fake_token,
        )

    git_calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        git_calls.append(list(cmd))
        if "rev-parse" in cmd and "--verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="abc1234\n", stderr="")
        if "rev-parse" in cmd and "--abbrev-ref" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        if "rev-parse" in cmd and "--short" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="def5678\n", stderr="")
        if "push" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"fatal: error with {fake_token}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(tools_mod.subprocess, "run", fake_run)

    res = push_changes_to_github(
        clone_dir=clone_dir,
        sandbox_workdir=sandbox_dir,
        changed_files=["index.html"],
        repo_url="https://github.com/coder1377-collab/a-demo-for-shogun",
        mission_id="mission_009",
        commit_title="Add index.html",
        github_token=fake_token,
    )
    assert res.success is False
    assert fake_token not in res.message
    assert "[REDACTED]" in res.message
    assert (clone_dir / "index.html").read_text(encoding="utf-8") == "<h1>Hello</h1>\n"
    assert any("push" in c and "devpilot/mission_009" in c for c in git_calls)
