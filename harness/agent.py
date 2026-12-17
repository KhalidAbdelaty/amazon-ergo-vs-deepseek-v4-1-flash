"""Stages 3 to 5: the coding agent builds Snapshot 1, then repairs it with visible-test feedback.

python -m harness.agent --provider ergo
python -m harness.agent --provider deepseek
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import time

from harness import config, llm, prompts
from harness.tools import TOOLS, Toolbox


def log_tool(provider: str, entry: dict) -> None:
    logs = config.provider_logs(provider)
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "tools.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def log_stage(provider: str, name: str, **fields) -> None:
    path = config.provider_logs(provider) / "stages.json"
    stages = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    stages[name] = fields
    path.write_text(json.dumps(stages, indent=2), encoding="utf-8")


def build_workspace(provider: str) -> None:
    ws = config.provider_workspace(provider)
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    for name in ("docs", "mock_api", "tests_visible"):
        shutil.copytree(config.ROOT / name, ws / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(config.ROOT / "requirements_spec.md", ws / "requirements_spec.md")
    shutil.copy2(config.provider_artifacts(provider) / "plan.md", ws / "plan.md")
    (ws / "connector").mkdir()


def snapshot(provider: str, name: str) -> dict:
    dest = config.provider_artifacts(provider) / name / "connector"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(
        config.provider_workspace(provider) / "connector",
        dest,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    hashes = {
        f.relative_to(dest).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in sorted(dest.rglob("*.py"))
    }
    (config.provider_artifacts(provider) / name / "hashes.json").write_text(
        json.dumps(hashes, indent=2), encoding="utf-8"
    )
    return hashes


def save_progress(provider: str, toolbox_runs: list[dict]) -> None:
    path = config.provider_logs(provider) / "visible_progress.json"
    runs = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    runs.extend(toolbox_runs)
    path.write_text(json.dumps(runs, indent=2), encoding="utf-8")


def run_stage(provider: str, stage: str, messages: list[dict], toolbox: Toolbox, max_turns: int, turn_offset: int = 0):
    conv_file = config.provider_logs(provider) / "conversation.json"
    for turn in range(1, max_turns + 1):
        if llm.spent_usd(provider) >= config.SPEND_CAP_USD:
            return turn - 1, "spend cap"
        resp = llm.chat(provider, messages, stage=stage, turn=turn_offset + turn, tools=TOOLS)
        entry = llm.logged_requests(provider)[-1]
        msg = resp.choices[0].message
        messages.append(llm.assistant_message(provider, msg))
        u = entry["usage"] or {}
        print(
            f"[{provider} req #{entry['request_no']:>2} {stage} t{turn_offset + turn:02d}] "
            f"{entry['latency_s']:6.1f}s in={u.get('prompt_tokens', 0):>7,} "
            f"out={u.get('completion_tokens', 0):>6,} batch={entry['tool_call_batch_size']} "
            f"finish={entry['finish_reason']}"
        )
        if not msg.tool_calls:
            if entry["finish_reason"] == "length":
                messages.append({"role": "user", "content": prompts.TRUNCATED})
                continue
            conv_file.write_text(json.dumps(messages, indent=2), encoding="utf-8")
            return turn, "model finished"
        for call in msg.tool_calls:
            started = time.perf_counter()
            result, ok = toolbox.call(call.function.name, call.function.arguments)
            seconds = time.perf_counter() - started
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"unparsed": True}
            shown = {k: (f"<{len(v)} chars>" if k == "content" else v) for k, v in args.items()}
            log_tool(
                provider,
                {
                    "provider": provider,
                    "stage": stage,
                    "turn": turn_offset + turn,
                    "request_no": entry["request_no"],
                    "batch_size": entry["tool_call_batch_size"],
                    "name": call.function.name,
                    "args": shown,
                    "ok": ok,
                    "seconds": round(seconds, 3),
                    "result_chars": len(result),
                    "result_head": result[:300],
                },
            )
            label = shown.get("path") or shown.get("scenario") or shown.get("test_filter") or ""
            status = "ok" if ok else "ERROR"
            if call.function.name == "run_visible_tests" and toolbox.test_runs:
                t = toolbox.test_runs[-1]
                status = f"{t['passed']} passed, {t['failed']} failed"
            print(f"      -> {call.function.name}({label}) {status} [{seconds:.1f}s]")
        conv_file.write_text(json.dumps(messages, indent=2), encoding="utf-8")
    return max_turns, "turn limit"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=sorted(config.PROVIDERS))
    args = parser.parse_args()
    provider = args.provider

    art = config.provider_artifacts(provider)
    logs = config.provider_logs(provider)
    if (art / "snapshot1").exists():
        raise SystemExit(f"{(art / 'snapshot1').relative_to(config.ROOT)} already exists; the agent run happens once.")

    build_workspace(provider)
    messages = json.loads((logs / "plan_conversation.json").read_text(encoding="utf-8"))

    # Stage 4: build Snapshot 1 without visible-test feedback
    t0 = time.perf_counter()
    toolbox = Toolbox(config.provider_workspace(provider), config.provider_runs(provider), "build")
    messages.append({"role": "user", "content": prompts.BUILD_START})
    turns, reason = run_stage(provider, "build", messages, toolbox, config.MAX_TURNS_BUILD)
    snap1 = snapshot(provider, "snapshot1")
    log_stage(provider, "build", turns=turns, stop_reason=reason, seconds=round(time.perf_counter() - t0, 1), files=list(snap1))
    print(f"[{provider}] Snapshot 1 saved ({len(snap1)} files), stop reason: {reason}")

    # Baseline visible test run
    toolbox.stage = "refine"
    baseline = toolbox.visible_tests(source="baseline")
    b = toolbox.test_runs[-1]
    print(f"[{provider}] Snapshot 1 visible baseline: {b['passed']} passed, {b['failed']} failed")
    (art / "snapshot1" / "visible_baseline.txt").write_text(baseline, encoding="utf-8")

    # Stage 5: repair with visible-test feedback, same conversation
    t1 = time.perf_counter()
    rounds, total_turns, reason = 0, 0, "already passing"
    if b["failed"] or b["errors"] or b["passed"] == 0:
        messages.append({"role": "user", "content": prompts.REFINE_START.format(test_output=baseline)})
        while True:
            used, reason = run_stage(
                provider,
                "refine",
                messages,
                toolbox,
                config.MAX_TURNS_REFINE - total_turns,
                turn_offset=total_turns,
            )
            total_turns += used
            check = toolbox.visible_tests(source="harness check")
            c = toolbox.test_runs[-1]
            print(f"[{provider}] Harness check: {c['passed']} passed, {c['failed']} failed")
            if not c["failed"] and not c["errors"] and c["passed"]:
                reason = "all visible tests pass"
                break
            if reason != "model finished" or rounds >= config.MAX_FEEDBACK_ROUNDS or total_turns >= config.MAX_TURNS_REFINE:
                break
            rounds += 1
            messages.append({"role": "user", "content": prompts.REFINE_AGAIN.format(test_output=check)})

    save_progress(provider, toolbox.test_runs)
    final = snapshot(provider, "final")
    log_stage(
        provider,
        "refine",
        turns=total_turns,
        feedback_rounds=rounds,
        stop_reason=reason,
        seconds=round(time.perf_counter() - t1, 1),
        files=list(final),
    )
    (logs / "conversation.json").write_text(json.dumps(messages, indent=2), encoding="utf-8")
    print(
        f"[{provider}] Final connector frozen ({len(final)} files). Stop reason: {reason}. "
        f"Spend so far: ${llm.spent_usd(provider):.4f}"
    )


if __name__ == "__main__":
    main()
