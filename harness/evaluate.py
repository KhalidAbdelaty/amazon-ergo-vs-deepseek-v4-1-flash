"""Stage 6: score a frozen connector on visible (11), hidden (12), and private (5) suites.

python -m harness.evaluate --provider ergo --snapshot final
python -m harness.evaluate --provider deepseek --snapshot final
"""
import argparse
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from harness import config, sandbox

HIDDEN_ESSENTIAL = {"h02", "h03", "h04", "h06", "h07", "h08", "h10"}
SUITES = ("visible", "hidden", "private")


def run_suite_path(connector_dir: Path, run_label: str, suite: str) -> dict:
    run_dir = config.WORKSPACE_ROOT / ".eval" / f"{run_label}-{suite}"
    sources = {"connector": connector_dir, "mock_api": config.ROOT / "mock_api"}
    if suite == "hidden":
        sources["eval_hidden"] = config.ROOT / "eval_hidden"
        target = "eval_hidden/test_hidden.py"
    elif suite == "private":
        sources["eval_private"] = config.ROOT / "eval_private"
        target = "eval_private/test_private.py"
    else:
        sources["tests_visible"] = config.ROOT / "tests_visible"
        target = "tests_visible"

    sandbox.prepare(run_dir, sources)
    if suite == "hidden":
        shutil.rmtree(run_dir / "eval_hidden" / "reference", ignore_errors=True)

    result = sandbox.run(
        run_dir,
        ["-m", "pytest", "-q", "-rf", "--tb=line", target, "--junitxml", "tmp/junit.xml"],
        timeout=900,
    )
    cases = {}
    junit = run_dir / "tmp" / "junit.xml"
    if junit.exists():
        for case in ET.parse(junit).getroot().iter("testcase"):
            failed = case.find("failure") is not None or case.find("error") is not None
            detail = ""
            for tag in ("failure", "error"):
                node = case.find(tag)
                if node is not None:
                    detail = (node.get("message") or "")[:400]
            cases[case.get("name")] = {"passed": not failed, "detail": detail}
    return {
        "cases": cases,
        "passed": sum(c["passed"] for c in cases.values()),
        "total": len(cases),
        "seconds": result["seconds"],
        "output_tail": result["stdout"][-4000:],
    }


def evaluate_provider(provider: str, snapshot: str = "final") -> dict:
    art = config.provider_artifacts(provider)
    connector_dir = art / snapshot / "connector"
    report = {"provider": provider, "snapshot": snapshot}
    for suite in SUITES:
        report[suite] = run_suite_path(connector_dir, f"{provider}-{snapshot}", suite)
        r = report[suite]
        print(f"[{provider}] {snapshot} {suite}: {r['passed']}/{r['total']} passed ({r['seconds']}s)")
        for case, info in r["cases"].items():
            mark = "PASS" if info["passed"] else "FAIL"
            print(f"  {mark}  {case}" + (f"  -- {info['detail'][:160]}" if not info["passed"] else ""))

    essential = {
        c: i for c, i in report["hidden"]["cases"].items() if c.split("_")[1] in HIDDEN_ESSENTIAL
    }
    report["gate"] = {
        "essential": sorted(essential),
        "passed": all(i["passed"] for i in essential.values()) and len(essential) == len(HIDDEN_ESSENTIAL),
    }
    priv_ok = report["private"]["total"] > 0 and report["private"]["passed"] == report["private"]["total"]
    report["full_gate"] = {
        "passed": report["gate"]["passed"] and priv_ok,
        "total_passed": sum(report[s]["passed"] for s in SUITES),
        "total_tests": sum(report[s]["total"] for s in SUITES),
    }
    print(
        f"[{provider}] Live-run gate (7 essential hidden): {'PASS' if report['gate']['passed'] else 'FAIL'} | "
        f"Total: {report['full_gate']['total_passed']}/{report['full_gate']['total_tests']}"
    )
    out = art / "eval"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{snapshot}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=sorted(config.PROVIDERS))
    parser.add_argument("--snapshot", default="final", choices=["snapshot1", "final"])
    args = parser.parse_args()
    evaluate_provider(args.provider, args.snapshot)


if __name__ == "__main__":
    main()
