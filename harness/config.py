"""Multi-provider experiment settings. Frozen before Request #1."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"
WORKSPACE_ROOT = ROOT / "workspace"

PROVIDERS = {
    "ergo": {
        "display_name": "Amazon Ergo 1.0",
        "region": "us-west-2",
        "base_url": "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1",
        "model": "global.amazon.ergo-1.0",
        "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
        "reasoning_effort": "medium",
        "max_tokens_param": "max_completion_tokens",
        "max_output_tokens": 131_072,
        "preserve_reasoning_content": False,
        "extra_body": None,
        # Global CRIS Standard rates, USD per 1M tokens (AWS pricing page)
        "pricing": {"input": 1.00, "output": 3.00, "cache_read": 0.03, "cache_write": 1.25},
    },
    "deepseek": {
        "display_name": "DeepSeek V4.1 Flash (1214)",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "api_key_env": "DEEPSEEK_API_KEY",
        "reasoning_effort": "high",
        "max_tokens_param": "max_tokens",
        "max_output_tokens": 65_536,
        "preserve_reasoning_content": True,
        "extra_body": {"thinking": {"type": "enabled"}},
        # Official DeepSeek API rates, USD per 1M tokens (api-docs.deepseek.com/quick_start/pricing)
        # Peak: Mon-Fri 01:00-04:00 & 06:00-10:00 UTC (excl. Chinese public holidays).
        # Off-Peak: all other hours (50% of peak).
        "pricing_peak": {"input": 0.30, "output": 1.20, "cache_read": 0.006, "cache_write": 0.0},
        "pricing_offpeak": {"input": 0.15, "output": 0.60, "cache_read": 0.003, "cache_write": 0.0},
    },
}

# Shared execution limits (identical for both models)
MAX_TURNS_BUILD = 30
MAX_TURNS_REFINE = 40
MAX_FEEDBACK_ROUNDS = 3
SPEND_CAP_USD = 5.00
TOOL_TIMEOUT_S = 120
API_MAX_ATTEMPTS = 4
API_BACKOFF_S = (5, 15, 45)

# What the agent may read in each stage (paths relative to provider workspace)
READABLE_BUILD = ("docs/", "requirements_spec.md", "plan.md", "connector/")
READABLE_REFINE = READABLE_BUILD + ("tests_visible/", "mock_api/")
WRITABLE = "connector/"


def get_provider(name: str) -> dict:
    if name not in PROVIDERS:
        raise ValueError(f"Unknown provider '{name}'. Choose from: {', '.join(PROVIDERS)}")
    return PROVIDERS[name]


def provider_artifacts(name: str) -> Path:
    return ARTIFACTS / name


def provider_logs(name: str) -> Path:
    return provider_artifacts(name) / "logs"


def provider_workspace(name: str) -> Path:
    return WORKSPACE_ROOT / name


def provider_runs(name: str) -> Path:
    return provider_workspace(name) / ".runs"
