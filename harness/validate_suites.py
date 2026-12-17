"""Check all three test suites (11 visible, 12 hidden, 5 private) before any model call."""
import json
import shutil

from harness import config
from harness.evaluate import SUITES, run_suite_path

MUTANTS = {
    "since_without_overlap": ("checkpoint - timedelta(seconds=1) if checkpoint", "checkpoint if checkpoint"),
    "ascending_pagination": ('"direction": "desc"', '"direction": "asc"'),
    "retry_every_403": ('raise SyncError(f"HTTP 403: {resp.text[:200]}")', "wait = 60.0"),
}


def main():
    ref = config.ROOT / "eval_hidden" / "reference" / "connector"
    config.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, change in [("reference", None), *MUTANTS.items()]:
        dest = config.ARTIFACTS / f"_check_{name}" / "connector"
        shutil.rmtree(dest.parent, ignore_errors=True)
        shutil.copytree(ref, dest)
        if change:
            src = (dest / "__main__.py").read_text(encoding="utf-8")
            assert change[0] in src, name
            (dest / "__main__.py").write_text(src.replace(change[0], change[1], 1), encoding="utf-8")
        row = {}
        for suite in SUITES:
            r = run_suite_path(dest, f"_check_{name}", suite)
            row[suite] = f"{r['passed']}/{r['total']}"
            row[f"{suite}_failed"] = [c for c, i in r["cases"].items() if not i["passed"]]
        results[name] = row
        shutil.rmtree(dest.parent, ignore_errors=True)
        print(
            f"{name:<24} visible {row['visible']:>6}   hidden {row['hidden']:>6}   "
            f"private {row['private']:>5}   hidden fails: {', '.join(row['hidden_failed']) or 'none'}"
        )
    (config.ARTIFACTS / "suite_validation.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
