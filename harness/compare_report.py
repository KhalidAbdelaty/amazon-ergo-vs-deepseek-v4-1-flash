"""Stage 8: aggregate metrics across Ergo (fresh), DeepSeek (1214), and Dec 3 Ergo baseline + comparison charts.

python -m harness.compare_report --charts
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

from harness import config

NAVY, GREEN, BLUE, PURPLE, ORANGE, GREY = "#05192D", "#03EF62", "#06BDFC", "#7933FF", "#FF931E", "#9AA5B1"
DEC3_METRICS = config.ROOT.parent / "amazon-ergo-api-tutorial" / "artifacts" / "metrics.json"


def _load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _load_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def summarize_provider(provider: str) -> dict:
    spec = config.get_provider(provider)
    art = config.provider_artifacts(provider)
    logs = config.provider_logs(provider)

    reqs = _load_jsonl(logs / "requests.jsonl")
    ok = [r for r in reqs if r.get("ok")]
    tools = _load_jsonl(logs / "tools.jsonl")
    stages = _load_json(logs / "stages.json", {})
    progress = _load_json(logs / "visible_progress.json", [])

    per_stage = defaultdict(lambda: {
        "requests": 0, "input": 0, "output": 0, "cache_read": 0,
        "cache_write": 0, "reasoning": 0, "cost_usd": 0.0,
        "cost_peak_usd": 0.0, "cost_offpeak_usd": 0.0, "latency_s": 0.0,
    })
    batch_sizes = []
    windows_seen = set()

    for r in ok:
        s = per_stage[r["stage"]]
        u = r.get("usage") or {}
        c = r.get("cost") or {}
        rt = c.get("reasoning_tokens")
        if rt is None:
            rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        s["requests"] += 1
        s["input"] += u.get("prompt_tokens", 0)
        s["output"] += c.get("output", u.get("completion_tokens", 0))
        s["cache_read"] += c.get("cache_read", 0)
        s["cache_write"] += c.get("cache_write", 0)
        s["reasoning"] += rt or 0
        s["cost_usd"] += c.get("cost_usd", 0.0)
        s["cost_peak_usd"] += c.get("cost_peak_usd", c.get("cost_usd", 0.0))
        s["cost_offpeak_usd"] += c.get("cost_offpeak_usd", c.get("cost_usd", 0.0))
        s["latency_s"] += r.get("latency_s", 0.0)
        if r.get("tool_call_batch_size", 0) > 0:
            batch_sizes.append(r["tool_call_batch_size"])
        if c.get("pricing_window"):
            windows_seen.add(c["pricing_window"])

    totals = {
        k: sum(s[k] for s in per_stage.values())
        for k in ("requests", "input", "output", "cache_read", "cache_write", "reasoning",
                  "cost_usd", "cost_peak_usd", "cost_offpeak_usd", "latency_s")
    }
    tool_time = sum(t.get("seconds", 0.0) for t in tools)
    retry_delay = sum(r.get("retry_delay_s", 0.0) for r in ok)
    stage_wall = sum(s.get("seconds", 0.0) for s in stages.values())
    tool_counts = defaultdict(int)
    for t in tools:
        tool_counts[t["name"]] += 1

    final_dir = art / "final" / "connector"
    py_files = sorted(final_dir.rglob("*.py")) if final_dir.exists() else []
    total_lines = sum(len(f.read_text(encoding="utf-8", errors="replace").splitlines()) for f in py_files)

    eval_final = _load_json(art / "eval" / "final.json")
    eval_snap1 = _load_json(art / "eval" / "snapshot1.json")

    def _fmt_eval(e):
        if not e:
            return None
        return {
            "visible": f"{e['visible']['passed']}/{e['visible']['total']}",
            "hidden": f"{e['hidden']['passed']}/{e['hidden']['total']}",
            "private": f"{e['private']['passed']}/{e['private']['total']}",
            "total": f"{e['full_gate']['total_passed']}/{e['full_gate']['total_tests']}",
            "gate": e["gate"]["passed"],
            "full_gate": e["full_gate"]["passed"],
        }

    plan_latency = per_stage["plan"]["latency_s"]
    out_tok = totals["output"]
    eff_tps = round(out_tok / totals["latency_s"], 1) if totals["latency_s"] > 0 else 0.0
    reason_pct = round(100.0 * totals["reasoning"] / out_tok, 1) if out_tok > 0 else 0.0

    return {
        "provider": provider,
        "display_name": spec["display_name"],
        "model": spec["model"],
        "reasoning_effort": spec["reasoning_effort"],
        "max_output_tokens": spec["max_output_tokens"],
        "pricing_windows_seen": sorted(windows_seen),
        "requests": totals["requests"],
        "failed_attempts": sum(1 for r in reqs if not r.get("ok")),
        "tokens": {
            "input": totals["input"],
            "output": out_tok,
            "cache_read": totals["cache_read"],
            "cache_write": totals["cache_write"],
            "reasoning": totals["reasoning"],
            "reasoning_share_pct": reason_pct,
        },
        "cost_usd": round(totals["cost_usd"], 4),
        "cost_peak_usd": round(totals["cost_peak_usd"], 4),
        "cost_offpeak_usd": round(totals["cost_offpeak_usd"], 4),
        "effective_output_tok_per_s": eff_tps,
        "time_s": {
            "model_latency": round(totals["latency_s"], 1),
            "tool_execution": round(tool_time, 1),
            "api_retry_delays": round(retry_delay, 1),
            "plan_request": round(plan_latency, 1),
            "agent_stages_wall": round(stage_wall, 1),
            "total_wall_plan_to_freeze": round(plan_latency + stage_wall, 1),
        },
        "per_stage": {
            k: {
                **v,
                "cost_usd": round(v["cost_usd"], 4),
                "cost_peak_usd": round(v["cost_peak_usd"], 4),
                "cost_offpeak_usd": round(v["cost_offpeak_usd"], 4),
                "latency_s": round(v["latency_s"], 1),
            }
            for k, v in per_stage.items()
        },
        "tool_calls": dict(tool_counts),
        "tool_calls_total": sum(tool_counts.values()),
        "tool_errors": sum(1 for t in tools if not t.get("ok")),
        "tool_call_batches": {
            "turns_with_tools": len(batch_sizes),
            "parallel_batches_gt1": sum(1 for b in batch_sizes if b > 1),
            "max_batch_size": max(batch_sizes) if batch_sizes else 0,
            "avg_batch_size": round(sum(batch_sizes) / len(batch_sizes), 2) if batch_sizes else 0.0,
            "per_turn": batch_sizes,
        },
        "generated_code": {"python_files": len(py_files), "total_lines": total_lines, "files": [f.name for f in py_files]},
        "stages": stages,
        "visible_progress": progress,
        "eval": {"snapshot1": _fmt_eval(eval_snap1), "final": _fmt_eval(eval_final)},
        "live": _load_json(art / "live" / "live_run.json"),
    }


def draw_charts(summary: dict) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figs = config.ARTIFACTS / "figures"
    figs.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 11, "axes.spines.top": False, "axes.spines.right": False})

    ergo = summary["providers"]["ergo"]
    ds = summary["providers"]["deepseek"]

    # 1. Cost comparison: Ergo Global vs DeepSeek Peak vs DeepSeek Off-Peak (and Dec 3 baseline)
    labels = ["Amazon Ergo\n(Fresh, Global)", "DeepSeek V4.1 Flash\n(Peak rates)", "DeepSeek V4.1 Flash\n(Off-peak rates)"]
    plan_costs = [
        ergo["per_stage"].get("plan", {}).get("cost_usd", 0.0),
        ds["per_stage"].get("plan", {}).get("cost_peak_usd", 0.0),
        ds["per_stage"].get("plan", {}).get("cost_offpeak_usd", 0.0),
    ]
    build_costs = [
        ergo["cost_usd"] - plan_costs[0],
        ds["cost_peak_usd"] - plan_costs[1],
        ds["cost_offpeak_usd"] - plan_costs[2],
    ]
    fig, ax = plt.subplots(figsize=(8.5, 4.4), dpi=160)
    xs = range(len(labels))
    ax.bar(xs, plan_costs, color=BLUE, label="Planning")
    ax.bar(xs, build_costs, bottom=plan_costs, color=NAVY, label="Building & repair")
    for i, (p, b) in enumerate(zip(plan_costs, build_costs)):
        ax.text(i, p + b + 0.008, f"${p + b:.3f}", ha="center", va="bottom", fontweight="bold")
    ax.set_xticks(xs, labels)
    ax.set_ylabel("Total API cost (USD)")
    ax.set_title("Controlled Head-to-Head Build Cost (65,536 Output Cap)")
    ax.legend(frameon=False, loc="upper right")
    fig.tight_layout()
    fig.savefig(figs / "cost_comparison.png")
    plt.close(fig)

    # 2. Time comparison (plan + build + refine)
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=160)
    m_labels = ["Amazon Ergo 1.0", "DeepSeek V4.1 Flash (1214)"]
    p_times = [ergo["time_s"]["plan_request"], ds["time_s"]["plan_request"]]
    a_times = [ergo["time_s"]["agent_stages_wall"], ds["time_s"]["agent_stages_wall"]]
    xs = range(2)
    ax.bar(xs, p_times, color=BLUE, label="Planning request")
    ax.bar(xs, a_times, bottom=p_times, color=GREEN, label="Agent build & repair")
    for i, (pt, at) in enumerate(zip(p_times, a_times)):
        tot = pt + at
        ax.text(i, tot + 4, f"{tot:.0f}s ({tot / 60:.1f}m)", ha="center", va="bottom", fontweight="bold")
    ax.set_xticks(xs, m_labels)
    ax.set_ylabel("Wall-clock time (seconds)")
    ax.set_title("End-to-End Task Completion Time (Plan Through Freeze)")
    ax.legend(frameon=False, loc="upper right")
    fig.tight_layout()
    fig.savefig(figs / "time_comparison.png")
    plt.close(fig)

    # 3. Output tokens split: reasoning vs visible answer
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=160)
    r_toks = [ergo["tokens"]["reasoning"] / 1000.0, ds["tokens"]["reasoning"] / 1000.0]
    v_toks = [
        (ergo["tokens"]["output"] - ergo["tokens"]["reasoning"]) / 1000.0,
        (ds["tokens"]["output"] - ds["tokens"]["reasoning"]) / 1000.0,
    ]
    ax.bar(xs, r_toks, color=NAVY, label="Reasoning tokens")
    ax.bar(xs, v_toks, bottom=r_toks, color=GREEN, label="Non-reasoning completion tokens")
    for i, (rt, vt) in enumerate(zip(r_toks, v_toks)):
        pct = 100.0 * rt / (rt + vt) if (rt + vt) else 0
        ax.text(i, rt + vt + 2, f"{rt + vt:.1f}k ({pct:.0f}% reasoning)", ha="center", va="bottom", fontweight="bold")
    ax.set_xticks(xs, m_labels)
    ax.set_ylabel("Output tokens (thousands)")
    ax.set_title("Output Token Breakdown: Reasoning vs. Non-Reasoning Tokens")
    ax.legend(frameon=False, loc="upper right")
    fig.tight_layout()
    fig.savefig(figs / "tokens_comparison.png")
    plt.close(fig)


def main():
    summary = {
        "providers": {p: summarize_provider(p) for p in ("ergo", "deepseek")},
        "historical_baseline_ergo_dec3": _load_json(DEC3_METRICS),
    }
    config.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    out = config.ARTIFACTS / "comparison_metrics.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    for p, m in summary["providers"].items():
        print(
            f"[{p:<8}] reqs={m['requests']:>2}  in={m['tokens']['input']:>9,}  out={m['tokens']['output']:>7,} "
            f"(reason {m['tokens']['reasoning_share_pct']}%)  wall={m['time_s']['total_wall_plan_to_freeze']}s  "
            f"cost=${m['cost_usd']:.4f} (peak=${m['cost_peak_usd']:.4f} off=${m['cost_offpeak_usd']:.4f})  "
            f"tools={m['tool_calls_total']} (max_batch={m['tool_call_batches']['max_batch_size']})  "
            f"eval={m['eval']['final']}"
        )
    if "--charts" in sys.argv:
        draw_charts(summary)
        print("Comparison charts written to artifacts/figures/")


if __name__ == "__main__":
    main()
