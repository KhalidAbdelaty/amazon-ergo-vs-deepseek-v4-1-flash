"""Run agent-written code in a fresh folder with a scrubbed environment."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

GUARD = Path(__file__).with_name("sitecustomize.py")
# Only these variables reach sandboxed processes. AWS_*, GITHUB_*, and the
# Bedrock key never do.
PASS_THROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG")


def prepare(run_dir: Path, sources: dict[str, Path]) -> Path:
    """Copy each source folder or file into a new run folder."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    (run_dir / "_guard").mkdir(parents=True)
    (run_dir / "tmp").mkdir()
    shutil.copy2(GUARD, run_dir / "_guard" / "sitecustomize.py")
    (run_dir / "pytest.ini").write_text("[pytest]\naddopts = -p no:cacheprovider\n", encoding="utf-8")
    for name, src in sources.items():
        if src.is_dir():
            shutil.copytree(src, run_dir / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif src.exists():
            shutil.copy2(src, run_dir / name)
    return run_dir


def scrubbed_env(run_dir: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k in PASS_THROUGH}
    tmp = str(run_dir / "tmp")
    env.update({
        "SANDBOX_ACTIVE": "1", "SANDBOX_ROOT": str(run_dir),
        "PYTHONPATH": str(run_dir / "_guard"), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8", "TEMP": tmp, "TMP": tmp, "TMPDIR": tmp,
        "HOME": tmp, "USERPROFILE": tmp, "CONNECTOR_ROOT": str(run_dir),
    })
    return env


def run(run_dir: Path, args: list[str], timeout: int) -> dict:
    """Run `python <args>` inside run_dir. Returns exit code, output, and time."""
    started = time.perf_counter()
    try:
        proc = subprocess.run([sys.executable, *args], cwd=run_dir, env=scrubbed_env(run_dir),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
        code, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        code = "timeout"
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = f"Timed out after {timeout} seconds."
    return {"exit_code": code, "stdout": out, "stderr": err,
            "seconds": round(time.perf_counter() - started, 3)}
