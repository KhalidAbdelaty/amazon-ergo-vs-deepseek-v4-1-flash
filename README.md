# Amazon Ergo vs. DeepSeek V4.1 Flash: Head-to-Head Coding Agent Comparison

Companion code, frozen inputs, generated connectors, evaluation suites, and recorded logs for the DataCamp comparison blog *Amazon Ergo vs. DeepSeek V4.1 Flash: Which Is Better for Agentic Coding?*.

Both models receive identical GitHub REST API documentation (`2026-03-10`), requirements, and five tools inside isolated workspaces, then build a standalone Python connector that syncs GitHub issues into DuckDB. After freezing each model's code, both connectors are evaluated on **28 tests** (11 visible, 12 hidden, and 5 new private holdout tests), reviewed manually for security issues, and run unauthenticated against `pandas-dev/pandas`.

## Recorded comparison results (December 17, 2026)

| Measure | Amazon Ergo 1.0 (fresh) | DeepSeek V4.1 Flash (1214) |
| --- | --- | --- |
| API model ID | `global.amazon.ergo-1.0` | `deepseek-flash` |
| Initial / final output cap | 65,536 -> 131,072 (after empty plan) | 65,536 (unchanged) |
| Requests (plan + build) | 12 (2 plan, 10 build) | 8 (1 plan, 7 build) |
| Output tokens (reasoning share) | 227,172 (94.2%) | 99,328 (84.2%) |
| Largest tool-call batch per response | 1 | 11 |
| End-to-end wall time (plan to freeze) | 606.1s (10.1 min) | 426.5s (7.1 min) |
| Calculated inference cost | $0.7370 (Global) | $0.0708 (Off-Peak) / $0.1417 (Peak) |
| Visible / hidden / private tests | 11/11, 11/12, 3/5 (25/28) | 11/11, 12/12, 3/5 (26/28) |
| Live sync on `pandas-dev/pandas` | 104 issues, 0 model calls | 103 issues, 0 model calls |

Full logs and per-request usage live in `artifacts/comparison_metrics.json`, `artifacts/ergo/logs/requests.jsonl`, and `artifacts/deepseek/logs/requests.jsonl`. The earlier December 3 Amazon Ergo baseline (27/28 tests across the same suites, $0.6717) is preserved separately in [`amazon-ergo-api-tutorial`](https://github.com/KhalidAbdelaty/amazon-ergo-api-tutorial).

## Security note before running either connector

Run both live demos **without** a GitHub token, and keep `GITHUB_TOKEN` unset in your shell. Manual review found that **both** generated connectors attach `Authorization: Bearer <token>` to `Link` `next` URLs without verifying scheme, host, and port against `--base-url`. Both connectors are kept unmodified so the recorded test results remain reproducible; `harness/live_run.py` ignores `GITHUB_TOKEN` automatically.

## Setup and reproduction

```bash
git clone https://github.com/KhalidAbdelaty/amazon-ergo-vs-deepseek-v4-1-flash.git
cd amazon-ergo-vs-deepseek-v4-1-flash
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env              # set AWS_BEARER_TOKEN_BEDROCK and DEEPSEEK_API_KEY
```

The recorded run is already in `artifacts/`. To start from a clean slate, move `artifacts/` aside first:

```bash
python -m harness.sandbox_check
python -m harness.validate_suites
python -m harness.freeze

python -m harness.plan --provider deepseek          # paid
python -m harness.agent --provider deepseek         # paid
python -m harness.evaluate --provider deepseek --snapshot final
python -m harness.live_run --provider deepseek

python -m harness.plan --provider ergo              # paid
python -m harness.agent --provider ergo             # paid
python -m harness.evaluate --provider ergo --snapshot final
python -m harness.live_run --provider ergo

python -m harness.compare_report --charts
```
