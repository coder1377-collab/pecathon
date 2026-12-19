from __future__ import annotations

import json
import re

from app.llm.base import LLMResponse


async def generate_mock(
    system_prompt: str,
    user_prompt: str,
    agent: str,
    json_mode: bool = False,
) -> LLMResponse:
    """Deterministic offline responses for testing and zero-key local runs."""
    _ = (system_prompt, json_mode)

    if agent == "shogun":
        payload = {
            "goal": "Diagnose failing checks, implement a clean fix, and pass security review",
            "acceptanceCriteria": [
                "Target repository baseline and regression tests pass with exit code 0",
                "Zero hardcoded secrets or critical vulnerabilities remain",
                "Unified diff is minimal and passes operator approval",
            ],
            "tasks": [
                {
                    "id": "t1",
                    "title": "Inspect repository files and failing test diagnostics",
                    "status": "in_progress",
                    "assignee": "samurai",
                },
                {
                    "id": "t2",
                    "title": "Implement code fix in isolated sandbox copy",
                    "status": "pending",
                    "assignee": "samurai",
                },
                {
                    "id": "t3",
                    "title": "Run test suite and verify exit code",
                    "status": "pending",
                    "assignee": "sentinel",
                },
                {
                    "id": "t4",
                    "title": "Run secret & security audit across modified files",
                    "status": "pending",
                    "assignee": "shadow",
                },
            ],
            "riskAssessment": "Low-to-medium risk: isolated temp sandbox protects source repository until sign-off.",
            "unverifiedClaims": [
                "Shogun estimates change complexity is low and requires minimal maintenance."
            ],
        }
        text = json.dumps(payload)

    elif agent == "samurai":
        edits = _build_mock_samurai_edits(user_prompt)
        payload = {
            "summary": "Applied deterministic code fix based on test diagnostics and security feedback.",
            "edits": edits,
            "unverified_claims": [
                "Samurai claims the updated implementation scales smoothly under concurrent requests."
            ],
        }
        text = json.dumps(payload)

    elif agent == "sentinel":
        payload = {
            "summary": "Analyzed test runner output and highlighted failing assertions for Samurai.",
            "suggested_fix_hint": "Inspect the failing assertion in the test output and align implementation behavior.",
            "unverified_claims": [
                "Sentinel estimates runtime overhead of the patched path is negligible (<1ms)."
            ],
        }
        text = json.dumps(payload)

    elif agent == "shadow":
        payload = {
            "summary": "Completed security and code-quality review of modified files.",
            "findings": [],
            "unverified_claims": [
                "Shadow believes no timing side-channels exist in the reviewed logic."
            ],
        }
        text = json.dumps(payload)

    else:
        text = json.dumps({"ok": True})

    tokens = max(120, (len(system_prompt) + len(user_prompt) + len(text)) // 4)
    return LLMResponse(
        text=text,
        usage_tokens=tokens,
        provider="mock",
        model="mock-deterministic-v1",
    )


def _build_mock_samurai_edits(user_prompt: str) -> list[dict[str, str]]:
    """Produce deterministic edits for mock mode, including common toy patterns in tests."""
    # If security remediation is requested, scrub any secret literal found in prompt context
    if "SECURITY FINDINGS" in user_prompt or "CWE-798" in user_prompt or "SEC-" in user_prompt:
        file_match = re.search(r"--- FILE:\s*(\S+)\s*---\n(.*?)\n--- END FILE ---", user_prompt, re.DOTALL)
        if file_match:
            path, content = file_match.group(1), file_match.group(2)
            cleaned = re.sub(
                r"""(['"])(?:sk|rk|whsec)_[0-9a-zA-Z_]{8,}\1""",
                'os.environ.get("WEBHOOK_SECRET", "")',
                content,
            )
            cleaned = re.sub(
                r"""(['"])AIza[0-9A-Za-z\-_]{25,}\1""",
                'os.environ.get("API_KEY", "")',
                cleaned,
            )
            if "os.environ" in cleaned and "import os" not in cleaned and path.endswith(".py"):
                cleaned = "import os\n" + cleaned
            return [{"path": path, "new_content": cleaned}]

    # If a Python file in the prompt has a simple deliberate bug (e.g. `return a - b` in `add`), fix on retry or attempt 2
    file_blocks = re.findall(r"--- FILE:\s*(\S+)\s*---\n(.*?)\n--- END FILE ---", user_prompt, re.DOTALL)
    is_retry = "RETRY" in user_prompt or "TEST FAILURE" in user_prompt

    for path, content in file_blocks:
        if "def add(a, b):" in content and "return a - b" in content:
            if not is_retry:
                # First attempt intentionally introduces a minor incomplete edit so retry loop is exercised
                updated = content.replace("return a - b", "return a - b  # mock attempt 1")
                return [{"path": path, "new_content": updated}]
            updated = content.replace("return a - b  # mock attempt 1", "return a + b").replace(
                "return a - b", "return a + b"
            )
            return [{"path": path, "new_content": updated}]

    # Support creating index.html in mock mode when requested in objective
    if "index.html" in user_prompt.lower():
        return [
            {
                "path": "index.html",
                "new_content": (
                    "<!DOCTYPE html>\n"
                    "<html lang=\"en\">\n"
                    "<head>\n"
                    "  <meta charset=\"UTF-8\" />\n"
                    "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\" />\n"
                    "  <title>DevPilot Demo</title>\n"
                    "</head>\n"
                    "<body>\n"
                    "  <main>\n"
                    "    <h1>DevPilot Mission Complete</h1>\n"
                    "    <p>Generated cleanly inside sandbox workspace.</p>\n"
                    "  </main>\n"
                    "</body>\n"
                    "</html>\n"
                ),
            }
        ]

    return []
