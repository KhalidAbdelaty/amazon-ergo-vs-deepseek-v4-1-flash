"""Stage 2: Request #1 asks the selected provider for an implementation plan.

python -m harness.plan --provider ergo
python -m harness.plan --provider deepseek
"""
import argparse
import json
import time

from harness import config, llm, prompts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=sorted(config.PROVIDERS))
    args = parser.parse_args()
    provider = args.provider

    if not (config.ARTIFACTS / "frozen_inputs.json").exists():
        raise SystemExit("Run `python -m harness.freeze` first so the inputs are fixed before Request #1.")

    art = config.provider_artifacts(provider)
    logs = config.provider_logs(provider)
    art.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)

    plan_file = art / "plan.md"
    if plan_file.exists() and plan_file.read_text(encoding="utf-8").strip():
        raise SystemExit(f"{plan_file.relative_to(config.ROOT)} already exists; the plan is generated once.")

    messages = [
        {"role": "system", "content": prompts.SYSTEM},
        {"role": "user", "content": prompts.PLAN_REQUEST.format(bundle=prompts.bundle())},
    ]
    started = time.perf_counter()
    resp = llm.chat(provider, messages, stage="plan", turn=1)
    msg = resp.choices[0].message
    plan = msg.content or ""
    plan_file.write_text(plan, encoding="utf-8")
    messages.append(llm.assistant_message(provider, msg))
    (logs / "plan_conversation.json").write_text(json.dumps(messages, indent=2), encoding="utf-8")

    entry = llm.logged_requests(provider)[-1]
    print(
        f"[{provider}] Request #{entry['request_no']}: finish_reason={entry['finish_reason']} "
        f"latency={entry['latency_s']}s wall={time.perf_counter() - started:.1f}s "
        f"reasoning_chars={entry['reasoning_chars']}"
    )
    print("usage:", json.dumps(entry["usage"]))
    print(f"cost: ${entry['cost']['cost_usd']:.4f} ({entry['cost']['pricing_window']})")
    if not plan.strip():
        raise SystemExit(
            f"No plan text came back (finish_reason={entry['finish_reason']}). "
            "Reasoning used the whole output budget."
        )
    print(f"plan saved: {plan_file.relative_to(config.ROOT)} ({len(plan.split())} words)")


if __name__ == "__main__":
    main()
