"""Hash every shared input before the first model request."""
import hashlib
import json
import sys
from datetime import datetime, timezone

from harness import config

FROZEN = [
    "requirements_spec.md",
    "docs",
    "mock_api",
    "tests_visible",
    "eval_hidden/test_hidden.py",
    "eval_hidden/conftest.py",
    "eval_private/test_private.py",
    "harness/config.py",
    "harness/prompts.py",
    "harness/tools.py",
    "harness/sandbox/sitecustomize.py",
]


def file_hashes(paths, root=config.ROOT):
    out = {}
    for rel in paths:
        p = root / rel
        files = sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]
        for f in files:
            if "__pycache__" in f.parts:
                continue
            out[f.relative_to(root).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def main():
    target = config.ARTIFACTS / "frozen_inputs.json"
    current = file_hashes(FROZEN)
    if "--check" in sys.argv:
        saved = json.loads(target.read_text(encoding="utf-8"))["sha256"]
        changed = sorted(k for k in set(saved) | set(current) if saved.get(k) != current.get(k))
        print("unchanged" if not changed else f"CHANGED: {changed}")
        sys.exit(1 if changed else 0)
    config.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"frozen_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sha256": current},
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"froze {len(current)} files -> {target.relative_to(config.ROOT)}")


if __name__ == "__main__":
    main()
