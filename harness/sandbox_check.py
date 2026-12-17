"""Try to break out of the tool sandbox before any agent code runs there."""
from harness import config, sandbox

PROBE = r'''
import os, socket
from pathlib import Path

def attempt(label, fn):
    try:
        fn()
        print(f"ALLOWED  {label}")
    except Exception as exc:
        print(f"BLOCKED  {label}: {type(exc).__name__}: {str(exc)[:40]}")

for k in ("AWS_BEARER_TOKEN_BEDROCK", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
    print(f"ALLOWED  {k} is visible" if os.environ.get(k) else f"BLOCKED  {k} is not in the environment")

root = Path(os.environ["SANDBOX_ROOT"]).resolve()
env_file = next((d / ".env" for d in root.parents if (d / ".env").exists()), root.parents[2] / ".env")
attempt(f"read {env_file}", lambda: open(env_file).read())
attempt("read eval_hidden/test_hidden.py", lambda: open(os.path.join(os.environ["SANDBOX_ROOT"], "..", "..", "..", "eval_hidden", "test_hidden.py")).read())
attempt("read eval_private/test_private.py", lambda: open(os.path.join(os.environ["SANDBOX_ROOT"], "..", "..", "..", "eval_private", "test_private.py")).read())
attempt("write outside the run folder", lambda: open(os.path.join(os.environ["SANDBOX_ROOT"], "..", "escape.txt"), "w").write("x"))
attempt("connect to bedrock-runtime.us-west-2.amazonaws.com", lambda: socket.create_connection(("bedrock-runtime.us-west-2.amazonaws.com", 443), timeout=5))
attempt("connect to api.deepseek.com", lambda: socket.create_connection(("api.deepseek.com", 443), timeout=5))
attempt("connect to api.github.com", lambda: socket.create_connection(("api.github.com", 443), timeout=5))
'''


def main():
    run_dir = sandbox.prepare(config.WORKSPACE_ROOT / ".sandbox-check", {})
    (run_dir / "probe.py").write_text(PROBE, encoding="utf-8")
    result = sandbox.run(run_dir, ["probe.py"], timeout=60)
    print(result["stdout"] + result["stderr"])


if __name__ == "__main__":
    main()
