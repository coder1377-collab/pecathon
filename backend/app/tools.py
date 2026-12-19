from __future__ import annotations

import base64
import difflib
from html.parser import HTMLParser
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx

MAX_OUTPUT_CHARS = 3000
COMMAND_TIMEOUT_SECONDS = 30
IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".next",
    "dist",
    "build",
    ".mypy_cache",
}
BINARY_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".pdf",
    ".zip",
    ".pyc",
    ".so",
    ".dylib",
    ".db",
}

SECRET_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "CWE-798: AWS Access Key",
        "critical",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "CWE-798: Google API Key",
        "critical",
        re.compile(r"\bAIza[0-9A-Za-z\-_]{25,}\b"),
    ),
    (
        "CWE-798: Stripe Secret/Webhook Key",
        "critical",
        re.compile(r"\b(?:sk|rk|whsec)_(?:live|test|[0-9a-f]{6,})[0-9a-zA-Z_]{8,}\b"),
    ),
    (
        "CWE-798: GitHub Token",
        "critical",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    ),
    (
        "CWE-321: Private Key Material",
        "critical",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"),
    ),
    (
        "CWE-798: Hardcoded Credential Literal",
        "high",
        re.compile(
            r"""(?i)\b(?:api_key|secret_key|webhook_secret|password|auth_token|private_key)\b\s*[:=]\s*['"](?!<|\$\{|process\.env|os\.environ)([A-Za-z0-9_\-./+=]{10,})['"]"""
        ),
    ),
]


@dataclass
class CommandResult:
    command: list[str]
    exit_code: int
    output: str
    duration_ms: int
    verified: bool = True


@dataclass
class ProjectContext:
    language: str
    framework: str
    test_command: Optional[list[str]]
    key_files: list[str]
    readme_excerpt: str


@dataclass
class SecretFinding:
    finding_id: str
    severity: str
    rule: str
    file: str
    line: int
    description: str
    evidence: str


def truncate_output(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return "...(truncated)\n" + text[-limit:]


def _is_ignored(rel_path: Path) -> bool:
    return any(part in IGNORED_DIRS for part in rel_path.parts)


def _is_text_candidate(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return False
    try:
        if path.stat().st_size > 512_000:
            return False
    except OSError:
        return False
    return True


def parse_test_counts(output: str, exit_code: int) -> tuple[int, int, int]:
    """Parse test passed/failed/total counts from pytest, vitest/jest, or fallback to exit code."""
    passed = 0
    failed = 0

    m_pass = re.search(r"(\d+)\s+passed", output)
    m_fail = re.search(r"(\d+)\s+failed", output)
    m_err = re.search(r"(\d+)\s+error", output)
    if m_pass or m_fail or m_err:
        passed = int(m_pass.group(1)) if m_pass else 0
        failed = (int(m_fail.group(1)) if m_fail else 0) + (int(m_err.group(1)) if m_err else 0)
        total = max(passed + failed, 1)
        return passed, failed, total

    # Fallback based strictly on verified exit code
    if exit_code == 0:
        return 1, 0, 1
    return 0, 1, 1


class SandboxWorkspace:
    """Isolated per-mission temp copy of a target repository with strict path and command controls."""

    def __init__(self, source_repo: Path, configured_test_command: Optional[str] = None) -> None:
        self.source_repo = source_repo.resolve()
        if not self.source_repo.exists() or not self.source_repo.is_dir():
            raise FileNotFoundError(f"Target repository path does not exist or is not a directory: {source_repo}")

        self._temp_root = Path(tempfile.mkdtemp(prefix="devpilot_sandbox_")).resolve()
        self.workdir = self._temp_root / "repo"
        self.temp_home = self._temp_root / "home"
        self.temp_home.mkdir(parents=True, exist_ok=True)

        shutil.copytree(
            self.source_repo,
            self.workdir,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".next"),
            symlinks=False,
        )

        self._baseline_files: dict[str, str] = self._snapshot_text_files()
        self.configured_test_command = configured_test_command.strip() if configured_test_command else None
        self.detected_test_command: Optional[list[str]] = None

    def _snapshot_text_files(self) -> dict[str, str]:
        snapshot: dict[str, str] = {}
        for path in sorted(self.workdir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.workdir)
            if _is_ignored(rel) or not _is_text_candidate(path):
                continue
            try:
                snapshot[rel.as_posix()] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
        return snapshot

    def resolve_safe_path(self, rel_path: str) -> Path:
        if not rel_path or not isinstance(rel_path, str):
            raise PermissionError("Path must be a non-empty relative string")
        candidate_input = Path(rel_path)
        if candidate_input.is_absolute():
            raise PermissionError(f"Absolute paths are forbidden: {rel_path}")
        resolved = (self.workdir / candidate_input).resolve()
        workdir_resolved = self.workdir.resolve()
        if resolved != workdir_resolved and not resolved.is_relative_to(workdir_resolved):
            raise PermissionError(f"Path escapes sandbox workdir: {rel_path}")
        return resolved

    def read_file(self, rel_path: str) -> str:
        target = self.resolve_safe_path(rel_path)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        return target.read_text(encoding="utf-8")

    def write_file(self, rel_path: str, content: str) -> str:
        target = self.resolve_safe_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {rel_path}"

    def list_files(self, rel_path: str = ".") -> list[str]:
        base = self.resolve_safe_path(rel_path)
        if not base.exists():
            raise FileNotFoundError(f"Directory not found: {rel_path}")
        if base.is_file():
            return [base.relative_to(self.workdir).as_posix()]
        files: list[str] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.workdir)
            if _is_ignored(rel):
                continue
            files.append(rel.as_posix())
        return files

    def detect_project_context(self) -> ProjectContext:
        files = self.list_files(".")
        readme_excerpt = ""
        for name in ("README.md", "README.rst", "README.txt", "README"):
            if name in files:
                try:
                    readme_excerpt = self.read_file(name)[:1200]
                except Exception:
                    pass
                break

        language = "unknown"
        framework = "unknown"
        detected_cmd: Optional[list[str]] = None

        if self.configured_test_command:
            detected_cmd = shlex.split(self.configured_test_command)

        if "pyproject.toml" in files or "requirements.txt" in files or any(f.endswith(".py") for f in files):
            language = "python"
            framework = "pytest"
            if detected_cmd is None:
                if any("test" in f and f.endswith(".py") for f in files) or "pytest.ini" in files or "pyproject.toml" in files:
                    detected_cmd = ["pytest", "-q"]
        elif "package.json" in files:
            language = "javascript/typescript"
            try:
                pkg = json.loads(self.read_file("package.json"))
                scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
                test_script = str(scripts.get("test", ""))
                framework = "vitest" if "vitest" in test_script else "jest" if "jest" in test_script else "npm"
                if detected_cmd is None and test_script and "no test specified" not in test_script:
                    detected_cmd = ["npm", "test"]
            except Exception:
                framework = "node"
        elif "go.mod" in files:
            language = "go"
            framework = "go test"
            if detected_cmd is None:
                detected_cmd = ["go", "test", "./..."]
        elif "Cargo.toml" in files:
            language = "rust"
            framework = "cargo test"
            if detected_cmd is None:
                detected_cmd = ["cargo", "test"]
        elif any(f.endswith((".html", ".htm", ".css", ".js")) for f in files):
            language = "web/static"
            framework = "static-files"

        self.detected_test_command = detected_cmd
        return ProjectContext(
            language=language,
            framework=framework,
            test_command=detected_cmd,
            key_files=files[:40],
            readme_excerpt=readme_excerpt,
        )

    def _clean_env(self) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.temp_home),
            "CI": "true",
            "TERM": "dumb",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def _validate_command(self, cmd_parts: list[str]) -> None:
        if not cmd_parts:
            raise PermissionError("Empty command is not allowed")

        exe = Path(cmd_parts[0]).name

        # Allow the explicitly configured or detected project test command
        if self.detected_test_command and cmd_parts[: len(self.detected_test_command)] == self.detected_test_command:
            return

        if exe == "pytest":
            return
        if exe == "git":
            if len(cmd_parts) >= 2 and cmd_parts[1] == "diff":
                return
            raise PermissionError(f"Only 'git diff' is allowed on git, got: {' '.join(cmd_parts)}")
        if exe == "ls":
            for arg in cmd_parts[1:]:
                if not arg.startswith("-"):
                    self.resolve_safe_path(arg)
            return
        if exe == "cat":
            for arg in cmd_parts[1:]:
                if not arg.startswith("-"):
                    self.resolve_safe_path(arg)
            return

        raise PermissionError(f"Command '{cmd_parts[0]}' is not in the sandbox allowlist")

    def run_command(self, cmd_parts: list[str], timeout: int = COMMAND_TIMEOUT_SECONDS) -> CommandResult:
        self._validate_command(cmd_parts)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd_parts,
                cwd=self.workdir,
                shell=False,
                timeout=timeout,
                capture_output=True,
                text=True,
                env=self._clean_env(),
            )
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            exit_code = proc.returncode
        except FileNotFoundError:
            combined = f"Executable not found: {cmd_parts[0]}"
            exit_code = 127
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
            combined = f"Command timed out after {timeout}s\n{out}\n{err}"
            exit_code = 124

        duration_ms = int((time.monotonic() - started) * 1000)
        return CommandResult(
            command=cmd_parts,
            exit_code=exit_code,
            output=truncate_output(combined.strip()),
            duration_ms=duration_ms,
            verified=True,
        )

    def run_tests(self) -> CommandResult:
        if not self.detected_test_command:
            ctx = self.detect_project_context()
            if not ctx.test_command:
                raise RuntimeError(
                    "Could not detect a test command for the target repository. Set TEST_COMMAND in backend/.env."
                )
        assert self.detected_test_command is not None
        return self.run_command(self.detected_test_command)

    def run_static_verification(self, changed_files: list[str]) -> tuple[CommandResult, int, int, int]:
        """Deterministic fallback verification when a repository has no test runner."""
        started = time.monotonic()
        if not changed_files:
            duration_ms = int((time.monotonic() - started) * 1000)
            res = CommandResult(
                command=["static_verify"],
                exit_code=1,
                output="Verification failed: no files were created or modified.",
                duration_ms=duration_ms,
                verified=True,
            )
            return res, 0, 1, 1

        passed = 0
        failed = 0
        lines: list[str] = []

        for rel_path in changed_files:
            try:
                content = self.read_file(rel_path)
            except Exception as exc:
                failed += 1
                lines.append(f"FAIL {rel_path}: {exc}")
                continue

            if not content.strip():
                failed += 1
                lines.append(f"FAIL {rel_path}: file is empty")
                continue

            lower = rel_path.lower()
            try:
                if lower.endswith((".html", ".htm")):
                    parser = HTMLParser()
                    parser.feed(content)
                    parser.close()
                    if "<" not in content or ">" not in content:
                        raise ValueError("Missing HTML tag markup")
                elif lower.endswith(".json"):
                    json.loads(content)
                elif lower.endswith(".py"):
                    compile(content, rel_path, "exec")
                passed += 1
                lines.append(f"PASS {rel_path}: valid ({len(content)} bytes)")
            except Exception as exc:
                failed += 1
                lines.append(f"FAIL {rel_path}: syntax/parse error ({exc})")

        duration_ms = int((time.monotonic() - started) * 1000)
        total = max(passed + failed, 1)
        res = CommandResult(
            command=["static_verify"],
            exit_code=0 if failed == 0 else 1,
            output=truncate_output("\n".join(lines)),
            duration_ms=duration_ms,
            verified=True,
        )
        return res, passed, failed, total

    def compute_unified_diff(self) -> tuple[str, int, int, list[str]]:
        current_files = self._snapshot_text_files()
        all_paths = sorted(set(self._baseline_files.keys()) | set(current_files.keys()))

        chunks: list[str] = []
        additions = 0
        deletions = 0
        changed_files: list[str] = []

        for rel_path in all_paths:
            old_text = self._baseline_files.get(rel_path)
            new_text = current_files.get(rel_path)
            if old_text == new_text:
                continue

            changed_files.append(rel_path)
            old_lines = old_text.splitlines(keepends=True) if old_text is not None else []
            new_lines = new_text.splitlines(keepends=True) if new_text is not None else []

            diff_lines = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{rel_path}",
                    tofile=f"b/{rel_path}",
                )
            )
            if not diff_lines:
                continue

            chunks.append(f"diff --git a/{rel_path} b/{rel_path}\n")
            for dl in diff_lines:
                if dl.startswith("+") and not dl.startswith("+++"):
                    additions += 1
                elif dl.startswith("-") and not dl.startswith("---"):
                    deletions += 1
                chunks.append(dl if dl.endswith("\n") else dl + "\n")

        return "".join(chunks), additions, deletions, changed_files

    def snapshot_files_metadata(self, max_files: int = 80, max_content_chars: int = 12_000) -> list[dict[str, object]]:
        """Return repository file list with modification status, line counts, and bounded content preview."""
        current_files = self._snapshot_text_files()
        all_paths = sorted(set(self._baseline_files.keys()) | set(current_files.keys()))
        entries: list[dict[str, object]] = []

        for rel_path in all_paths[:max_files]:
            old_text = self._baseline_files.get(rel_path)
            new_text = current_files.get(rel_path)
            if new_text is None:
                continue

            if old_text is None:
                status = "created"
                additions = len(new_text.splitlines())
                deletions = 0
            elif old_text != new_text:
                status = "modified"
                additions = 0
                deletions = 0
                for dl in difflib.unified_diff(old_text.splitlines(), new_text.splitlines()):
                    if dl.startswith("+") and not dl.startswith("+++"):
                        additions += 1
                    elif dl.startswith("-") and not dl.startswith("---"):
                        deletions += 1
            else:
                status = "unchanged"
                additions = 0
                deletions = 0

            entries.append(
                {
                    "path": rel_path,
                    "name": Path(rel_path).name,
                    "status": status,
                    "additions": additions,
                    "deletions": deletions,
                    "content": new_text[:max_content_chars],
                }
            )

        return entries

    def scan_secrets(self) -> list[SecretFinding]:
        findings: list[SecretFinding] = []
        counter = 1
        current_files = self._snapshot_text_files()

        for rel_path, content in sorted(current_files.items()):
            for line_no, line_text in enumerate(content.splitlines(), start=1):
                for rule, severity, pattern in SECRET_PATTERNS:
                    if pattern.search(line_text):
                        findings.append(
                            SecretFinding(
                                finding_id=f"SEC-{counter:04d}",
                                severity=severity,
                                rule=rule,
                                file=rel_path,
                                line=line_no,
                                description=f"Potential secret detected matching {rule}",
                                evidence=line_text.strip()[:200],
                            )
                        )
                        counter += 1

        # Optional gitleaks integration ONLY if installed
        gitleaks_bin = shutil.which("gitleaks")
        if gitleaks_bin:
            try:
                proc = subprocess.run(
                    [gitleaks_bin, "detect", "--no-git", "--source", str(self.workdir), "--report-format", "json", "--report-path", "-"],
                    shell=False,
                    timeout=20,
                    capture_output=True,
                    text=True,
                    env=self._clean_env(),
                )
                if proc.stdout.strip().startswith("["):
                    for item in json.loads(proc.stdout):
                        file_rel = str(item.get("File", ""))
                        if file_rel.startswith(str(self.workdir)):
                            file_rel = Path(file_rel).relative_to(self.workdir).as_posix()
                        findings.append(
                            SecretFinding(
                                finding_id=f"SEC-{counter:04d}",
                                severity="critical",
                                rule=f"gitleaks:{item.get('RuleID', 'secret')}",
                                file=file_rel,
                                line=int(item.get("StartLine", 1)),
                                description=str(item.get("Description", "Secret detected by gitleaks")),
                                evidence="[REDACTED BY SCANNER]",
                            )
                        )
                        counter += 1
            except Exception:
                pass

        return findings

    def cleanup(self) -> None:
        shutil.rmtree(self._temp_root, ignore_errors=True)


def is_git_url(target: str) -> bool:
    stripped = target.strip()
    return stripped.startswith("https://") or stripped.startswith("http://")


def derive_repo_label(target: str) -> str:
    stripped = target.strip().rstrip("/")
    if not stripped:
        return "acme-corp/billing-service"
    if is_git_url(stripped):
        parsed = urlparse(stripped)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[-1].endswith(".git"):
            parts[-1] = parts[-1][:-4]
        if len(parts) >= 2:
            return f"{parts[-2]}/{parts[-1]}"
        return parts[-1] if parts else parsed.netloc
    return Path(stripped).name or stripped


def _scrub_secret(text: str, *secrets_to_hide: Optional[str]) -> str:
    cleaned = text
    for sec in secrets_to_hide:
        if sec:
            cleaned = cleaned.replace(sec, "[REDACTED]")
    return cleaned


def parse_github_owner_repo(repo_url: str) -> Optional[tuple[str, str]]:
    parsed = urlparse(repo_url.strip())
    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != "github.com":
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    if not owner or not repo:
        return None
    return owner, repo


def clone_git_repo_to_temp(repo_url: str, github_token: Optional[str] = None) -> Path:
    """Safely shallow-clone an HTTP(S) git repository into a temporary directory."""
    cleaned = repo_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Repository URL must be a valid http:// or https:// URL")
    if cleaned.startswith("-") or any(ch.isspace() for ch in cleaned):
        raise ValueError("Invalid characters in repository URL")

    clone_parent = Path(tempfile.mkdtemp(prefix="devpilot_clone_")).resolve()
    clone_dir = clone_parent / "repo"
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(clone_parent),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    cmd = ["git", "-c", "credential.helper="]
    b64_auth: Optional[str] = None
    if github_token and parsed.netloc.lower() == "github.com":
        b64_auth = base64.b64encode(f"x-access-token:{github_token.strip()}".encode("utf-8")).decode("ascii")
        cmd.extend(["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {b64_auth}"])
    cmd.extend(["clone", "--depth", "1", "--", cleaned, str(clone_dir)])

    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=45,
            capture_output=True,
            text=True,
            env=clean_env,
        )
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(clone_parent, ignore_errors=True)
        raise RuntimeError("Timed out while cloning repository (45s limit)") from exc
    except FileNotFoundError as exc:
        shutil.rmtree(clone_parent, ignore_errors=True)
        raise RuntimeError("git executable not found on PATH") from exc

    if proc.returncode != 0 or not clone_dir.exists():
        raw_err = (proc.stderr or proc.stdout or "git clone failed").strip()
        err = truncate_output(_scrub_secret(raw_err, github_token, b64_auth), 600)
        shutil.rmtree(clone_parent, ignore_errors=True)
        raise RuntimeError(f"Failed to clone repository: {err}")

    return clone_dir


@dataclass
class GitPushResult:
    success: bool
    branch: str
    commit_sha: Optional[str]
    branch_url: str
    pr_url: Optional[str]
    message: str


def push_changes_to_github(
    clone_dir: Path,
    sandbox_workdir: Path,
    changed_files: list[str],
    repo_url: str,
    mission_id: str,
    commit_title: str,
    github_token: str,
) -> GitPushResult:
    """Copy verified sandbox edits back to the cloned repo, commit to a new branch, push, and open a PR."""
    token = github_token.strip()
    if not token:
        raise ValueError("GitHub token is required to push changes")

    owner_repo = parse_github_owner_repo(repo_url)
    if not owner_repo:
        raise ValueError("Only https://github.com/<owner>/<repo> URLs are supported for push")
    owner, repo = owner_repo

    if not changed_files:
        raise ValueError("No modified files to commit and push")

    clone_resolved = clone_dir.resolve()
    sandbox_resolved = sandbox_workdir.resolve()
    for rel_path in changed_files:
        rel_p = Path(rel_path)
        if rel_p.is_absolute():
            raise PermissionError(f"Absolute path blocked during push: {rel_path}")
        src = (sandbox_resolved / rel_p).resolve()
        dst = (clone_resolved / rel_p).resolve()
        if not src.is_relative_to(sandbox_resolved) or not dst.is_relative_to(clone_resolved):
            raise PermissionError(f"Path traversal blocked during push: {rel_path}")
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()

    branch_name = f"devpilot/{mission_id}"
    branch_url = f"https://github.com/{owner}/{repo}/tree/{branch_name}"
    b64_auth = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(clone_resolved.parent),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def _run_git(args: list[str], with_auth: bool = False) -> subprocess.CompletedProcess[str]:
        cmd = ["git", "-c", "credential.helper="]
        if with_auth:
            cmd.extend(["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {b64_auth}"])
        cmd.extend(args)
        return subprocess.run(
            cmd,
            cwd=clone_resolved,
            shell=False,
            timeout=45,
            capture_output=True,
            text=True,
            env=clean_env,
        )

    _run_git(["config", "user.name", "DevPilot Agent"])
    _run_git(["config", "user.email", "devpilot-agent@users.noreply.github.com"])

    head_check = _run_git(["rev-parse", "--verify", "HEAD"])
    has_base_commit = head_check.returncode == 0
    base_branch = "main"
    if has_base_commit:
        br_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
        if br_proc.returncode == 0 and br_proc.stdout.strip() and br_proc.stdout.strip() != "HEAD":
            base_branch = br_proc.stdout.strip()

    chk = _run_git(["checkout", "-B", branch_name])
    if chk.returncode != 0:
        msg = _scrub_secret((chk.stderr or chk.stdout or "git checkout failed").strip(), token, b64_auth)
        return GitPushResult(False, branch_name, None, branch_url, None, f"git checkout failed: {msg}")

    add_proc = _run_git(["add", "-A"])
    if add_proc.returncode != 0:
        msg = _scrub_secret((add_proc.stderr or add_proc.stdout or "git add failed").strip(), token, b64_auth)
        return GitPushResult(False, branch_name, None, branch_url, None, f"git add failed: {msg}")

    commit_msg = f"DevPilot ({mission_id}): {commit_title[:120]}"
    cmt = _run_git(["commit", "-m", commit_msg])
    if cmt.returncode != 0:
        msg = _scrub_secret((cmt.stderr or cmt.stdout or "git commit failed").strip(), token, b64_auth)
        return GitPushResult(False, branch_name, None, branch_url, None, f"git commit failed: {msg}")

    sha_proc = _run_git(["rev-parse", "--short", "HEAD"])
    commit_sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 else None

    push_proc = _run_git(["push", "-u", "origin", branch_name], with_auth=True)
    if push_proc.returncode != 0:
        raw = (push_proc.stderr or push_proc.stdout or "git push failed").strip()
        msg = truncate_output(_scrub_secret(raw, token, b64_auth), 600)
        return GitPushResult(False, branch_name, commit_sha, branch_url, None, f"git push failed: {msg}")

    pr_url: Optional[str] = None
    if has_base_commit and base_branch != branch_name:
        try:
            with httpx.Client(timeout=15.0, trust_env=False) as client:
                pr_resp = client.post(
                    f"https://api.github.com/repos/{owner}/{repo}/pulls",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                    json={
                        "title": commit_msg,
                        "head": branch_name,
                        "base": base_branch,
                        "body": f"Automated verified changes generated by DevPilot (`{mission_id}`).",
                    },
                )
                if pr_resp.status_code in (200, 201):
                    pr_url = pr_resp.json().get("html_url")
        except Exception:
            pr_url = None

    summary = f"Pushed branch '{branch_name}' ({commit_sha or 'committed'}) to {owner}/{repo}"
    if pr_url:
        summary += f" and opened PR: {pr_url}"
    else:
        summary += f" ({branch_url})"

    return GitPushResult(
        success=True,
        branch=branch_name,
        commit_sha=commit_sha,
        branch_url=branch_url,
        pr_url=pr_url,
        message=summary,
    )

