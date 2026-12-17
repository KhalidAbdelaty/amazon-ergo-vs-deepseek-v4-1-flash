"""The five shared tools every model can request, executed identically inside a guarded subprocess."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from harness import config, sandbox

TOOLS = [
    {"type": "function", "function": {
        "name": "list_files",
        "description": "List files you are allowed to read in the project workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Folder relative to the workspace root, for example 'docs' or '.'."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a text file from the workspace. Large files are cut at 60,000 characters.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path relative to the workspace root."}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": ("Create or overwrite one Python file inside connector/. Send the complete file. "
                        "The file must compile, or the write is rejected."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Path starting with 'connector/' and ending in '.py'."},
            "content": {"type": "string", "description": "Full file content."}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "run_connector",
        "description": ("Run `python -m connector sync` once against a local mock of the GitHub API "
                        "and report the exit code, summary line, requests sent, and stored rows."),
        "parameters": {"type": "object", "properties": {
            "scenario": {"type": "string", "enum": ["smoke", "empty"],
                         "description": "'smoke': 75 issues and pull requests, no faults. 'empty': no issues."}},
            "required": ["scenario"]}}},
    {"type": "function", "function": {
        "name": "run_visible_tests",
        "description": "Run the visible integration tests in tests_visible/ with pytest and return the output.",
        "parameters": {"type": "object", "properties": {
            "test_filter": {"type": "string", "description": "Optional pytest -k expression to run a subset."}},
            "required": []}}},
]


class ToolError(Exception):
    pass


class Toolbox:
    def __init__(self, workspace: Path, runs_dir: Path, stage: str):
        self.workspace = workspace.resolve()
        self.runs_dir = runs_dir.resolve()
        self.stage = stage
        self.run_count = 0
        self.test_runs: list[dict] = []

    def _resolve(self, rel: str) -> tuple[Path, str]:
        rel = (rel or ".").replace("\\", "/").strip()
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
            raise ToolError("absolute paths are not allowed")
        target = (self.workspace / rel).resolve()
        if target != self.workspace and self.workspace not in target.parents:
            raise ToolError("path escapes the workspace")
        relp = target.relative_to(self.workspace).as_posix()
        return target, ("" if relp == "." else relp)

    def _readable(self, relp: str) -> bool:
        allowed = config.READABLE_REFINE if self.stage == "refine" else config.READABLE_BUILD
        return any(relp == a.rstrip("/") or relp.startswith(a) for a in allowed)

    def list_files(self, path="."):
        target, relp = self._resolve(path)
        if not target.is_dir():
            raise ToolError(f"not a folder: {path}")
        files = []
        for p in sorted(target.rglob("*")):
            r = p.relative_to(self.workspace).as_posix()
            if p.is_file() and self._readable(r) and "__pycache__" not in r:
                files.append(f"{r} ({p.stat().st_size} bytes)")
        return "\n".join(files) or "(no readable files here)"

    def read_file(self, path):
        target, relp = self._resolve(path)
        if not self._readable(relp):
            raise ToolError(f"you are not allowed to read {relp} in this stage")
        if not target.is_file():
            raise ToolError(f"file not found: {relp}")
        text = target.read_text(encoding="utf-8", errors="replace")
        return text if len(text) <= 60_000 else text[:60_000] + "\n[cut at 60,000 characters]"

    def write_file(self, path, content):
        target, relp = self._resolve(path)
        if not relp.startswith(config.WRITABLE) or not relp.endswith(".py"):
            raise ToolError("writes are limited to .py files under connector/")
        if len(content) > 120_000:
            raise ToolError("file too large (limit 120,000 characters)")
        try:
            compile(content, relp, "exec")
        except SyntaxError as exc:
            raise ToolError(f"rejected, file does not compile: {exc}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"wrote {relp} ({len(content.splitlines())} lines)"

    def _run_dir(self, with_tests: bool) -> Path:
        self.run_count += 1
        run_dir = self.runs_dir / f"{self.stage}-{self.run_count:03d}"
        sources = {"connector": self.workspace / "connector", "mock_api": self.workspace / "mock_api"}
        if with_tests:
            sources["tests_visible"] = self.workspace / "tests_visible"
        return sandbox.prepare(run_dir, sources)

    def run_connector(self, scenario):
        if scenario not in ("smoke", "empty"):
            raise ToolError("scenario must be 'smoke' or 'empty'")
        if not (self.workspace / "connector" / "__main__.py").exists():
            raise ToolError("connector/__main__.py does not exist yet")
        result = sandbox.run(self._run_dir(False), ["-m", "mock_api.smoke", scenario], config.TOOL_TIMEOUT_S)
        return json.dumps({
            "exit_code": result["exit_code"],
            "output": result["stdout"][-8000:],
            "stderr": result["stderr"][-3000:],
        })

    def run_visible_tests(self, test_filter=None, source="agent"):
        if self.stage != "refine":
            raise ToolError("run_visible_tests becomes available after Snapshot 1 is saved")
        return self.visible_tests(test_filter, source)

    def visible_tests(self, test_filter=None, source="harness"):
        args = ["-m", "pytest", "-q", "-rf", "--tb=short", "tests_visible"]
        if test_filter:
            if not re.fullmatch(r"[\w\s\-]+", test_filter):
                raise ToolError("test_filter may contain only letters, digits, spaces, '_' and '-'")
            args += ["-k", test_filter]
        result = sandbox.run(self._run_dir(True), args, config.TOOL_TIMEOUT_S)
        text = result["stdout"] + ("\n" + result["stderr"] if result["stderr"].strip() else "")
        counts = parse_counts(text)
        self.test_runs.append({
            "source": source,
            "filter": test_filter,
            **counts,
            "seconds": result["seconds"],
            "at": time.time(),
        })
        return text[-9000:] if len(text) > 9000 else text

    def call(self, name: str, raw_args: str) -> tuple[str, bool]:
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ToolError("arguments must be a JSON object")
            fn = {
                "list_files": self.list_files,
                "read_file": self.read_file,
                "write_file": self.write_file,
                "run_connector": self.run_connector,
                "run_visible_tests": self.run_visible_tests,
            }.get(name)
            if fn is None:
                raise ToolError(f"unknown tool {name}")
            return fn(**args), True
        except json.JSONDecodeError as exc:
            return f"ERROR: arguments are not valid JSON ({exc})", False
        except TypeError as exc:
            return f"ERROR: bad arguments for {name}: {exc}", False
        except ToolError as exc:
            return f"ERROR: {exc}", False


def parse_counts(text: str) -> dict:
    counts = {"passed": 0, "failed": 0, "errors": 0}
    tail = text.strip().splitlines()[-1] if text.strip() else ""
    for number, word in re.findall(r"(\d+) (passed|failed|errors?)", tail):
        key = "errors" if word.startswith("error") else word
        counts[key] = int(number)
    counts["total"] = counts["passed"] + counts["failed"] + counts["errors"]
    return counts
