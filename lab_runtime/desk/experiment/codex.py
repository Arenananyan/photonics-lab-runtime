"""Run a text-only structured request through the operator's signed-in Codex CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .decisions import decision_schema, parse_decision


def cli_binary():
    if os.environ.get("LAB_CODEX_CLI"):
        return os.environ["LAB_CODEX_CLI"]
    if shutil.which("codex"):
        return "codex"
    # A server launched from Finder or launchd may have only the system PATH.
    for binary in ("/opt/homebrew/bin/codex", "/usr/local/bin/codex",
                   "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"):
        if os.access(binary, os.X_OK):
            return binary
    return "codex"


def cli_error(returncode, stderr):
    # Raw CLI output can echo the prompt, the environment and the full conversation.
    details = (stderr or "").lower()
    if any(word in details for word in ("operation not permitted", "readonly database", "permission denied")):
        return ("Codex could not initialize in the server's launch environment. Start the desk "
                "from Terminal as the signed-in Mac user with access to its Codex state and network.")
    if any(word in details for word in ("unauthorized", "authentication", "401", "not logged in")):
        return "Codex authentication failed. Run codex login status in the Terminal launching the desk."
    if any(word in details for word in ("usage limit", "rate limit", "quota", "429")):
        return "Codex reached its account or rate limit. Retry when CLI access is available."
    if any(word in details for word in ("connection", "network", "dns", "connect", "stream disconnected")):
        return "Codex could not reach its service. Check network access from the Terminal launching the desk."
    if "unexpected argument" in details or "unknown feature" in details:
        return "The installed Codex CLI does not support the required exec options. Check codex exec --help."
    return f"Codex exited with code {returncode}. Check codex login status and codex exec in the server's Terminal."


class CodexDecision:
    model = "Codex CLI"
    configured = True

    def decide(self, prompt, context, properties, *, message_limit=600):
        instructions = f"{prompt}\nContext for this request:\n{json.dumps(context, ensure_ascii=False, allow_nan=False)}"
        with TemporaryDirectory(prefix="lab-codex-") as directory:
            workdir = Path(directory)
            schema = workdir / "schema.json"
            answer = workdir / "answer.json"
            schema.write_text(json.dumps(decision_schema(properties)), encoding="utf-8")
            args = [
                cli_binary(), "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--disable", "shell_tool",
                "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                "--output-schema", str(schema), "--output-last-message", str(answer), "-",
            ]
            try:
                result = subprocess.run(
                    args, cwd=workdir, input=instructions, encoding="utf-8", errors="replace",
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
                )
            except FileNotFoundError as error:
                raise ValueError("Codex CLI was not found. Set LAB_CODEX_CLI to the signed-in CLI executable.") from error
            except subprocess.TimeoutExpired as error:
                raise ValueError("Codex did not respond within 60 seconds. Check the server's network access.") from error
            if result.returncode:
                raise ValueError(cli_error(result.returncode, result.stderr))
            try:
                return parse_decision(answer.read_text(encoding="utf-8"), properties, message_limit=message_limit)
            except (OSError, ValueError) as error:
                raise ValueError("Codex returned an empty or invalid structured response.") from error
