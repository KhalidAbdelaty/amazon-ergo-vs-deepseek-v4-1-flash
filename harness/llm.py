"""Provider-aware OpenAI-compatible client, logging, and cost accounting."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import openai
from dotenv import find_dotenv, load_dotenv
from openai import OpenAI

from harness import config

load_dotenv(find_dotenv(usecwd=True))  # reads keys from .env; never printed

_clients: dict[str, OpenAI] = {}
RETRYABLE = (
    openai.RateLimitError,
    openai.InternalServerError,
    openai.APIConnectionError,
    openai.APITimeoutError,
)


def client(provider: str) -> OpenAI:
    if provider not in _clients:
        spec = config.get_provider(provider)
        api_key = os.environ.get(spec["api_key_env"])
        if not api_key:
            raise RuntimeError(f"Missing environment variable {spec['api_key_env']} for provider '{provider}'")
        _clients[provider] = OpenAI(
            base_url=spec["base_url"],
            api_key=api_key,
            max_retries=0,
            timeout=600,
        )
    return _clients[provider]


def is_deepseek_peak(dt_utc: datetime) -> bool:
    """DeepSeek Peak: Mon-Fri 01:00-04:00 and 06:00-10:00 UTC."""
    if dt_utc.weekday() >= 5:
        return False
    h = dt_utc.hour
    return (1 <= h < 4) or (6 <= h < 10)


def _calc(uncached: int, cached: int, written: int, output: int, rates: dict) -> float:
    return (
        uncached * rates["input"]
        + cached * rates["cache_read"]
        + written * rates["cache_write"]
        + output * rates["output"]
    ) / 1_000_000


def usage_cost(provider: str, usage: dict | None, dt_utc: datetime) -> dict:
    """Compute token buckets and USD cost for one response."""
    spec = config.get_provider(provider)
    usage = usage or {}
    details = usage.get("prompt_tokens_details") or {}
    comp_details = usage.get("completion_tokens_details") or {}
    prompt = usage.get("prompt_tokens") or 0
    output = usage.get("completion_tokens") or 0
    reasoning = comp_details.get("reasoning_tokens")

    if provider == "deepseek":
        hit = usage.get("prompt_cache_hit_tokens")
        miss = usage.get("prompt_cache_miss_tokens")
        if hit is not None or miss is not None:
            cached = hit or 0
            uncached = miss if miss is not None else max(0, prompt - cached)
        else:
            cached = details.get("cached_tokens") or 0
            uncached = max(0, prompt - cached)
        written = 0
        peak_window = is_deepseek_peak(dt_utc)
        cost_peak = _calc(uncached, cached, written, output, spec["pricing_peak"])
        cost_offpeak = _calc(uncached, cached, written, output, spec["pricing_offpeak"])
        actual_cost = cost_peak if peak_window else cost_offpeak
        return {
            "uncached_input": uncached,
            "cache_read": cached,
            "cache_write": written,
            "output": output,
            "reasoning_tokens": reasoning,
            "pricing_window": "peak" if peak_window else "off_peak",
            "cost_usd": actual_cost,
            "cost_peak_usd": cost_peak,
            "cost_offpeak_usd": cost_offpeak,
        }

    cached = details.get("cached_tokens") or 0
    written = details.get("cache_write_tokens") or details.get("cache_creation_tokens") or 0
    uncached = max(0, prompt - cached - written)
    cost = _calc(uncached, cached, written, output, spec["pricing"])
    return {
        "uncached_input": uncached,
        "cache_read": cached,
        "cache_write": written,
        "output": output,
        "reasoning_tokens": reasoning,
        "pricing_window": "global",
        "cost_usd": cost,
    }


def _log(provider: str, entry: dict) -> None:
    logs = config.provider_logs(provider)
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "requests.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")


def logged_requests(provider: str) -> list[dict]:
    path = config.provider_logs(provider) / "requests.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def spent_usd(provider: str) -> float:
    return sum(r.get("cost", {}).get("cost_usd", 0.0) for r in logged_requests(provider) if r.get("ok"))


def extract_reasoning_content(msg) -> str | None:
    rc = getattr(msg, "reasoning_content", None)
    if rc is None:
        extra = getattr(msg, "model_extra", None) or {}
        rc = extra.get("reasoning_content")
    return rc


def assistant_message(provider: str, msg) -> dict:
    """Assistant message to append to history, honoring provider reasoning-history protocol."""
    spec = config.get_provider(provider)
    out: dict = {"role": "assistant", "content": msg.content or ""}
    if spec["preserve_reasoning_content"]:
        rc = extract_reasoning_content(msg)
        out["reasoning_content"] = rc if rc is not None else ""
    if msg.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.function.name, "arguments": c.function.arguments},
            }
            for c in msg.tool_calls
        ]
    return out


def chat(provider: str, messages: list[dict], *, stage: str, turn: int, tools=None):
    """One logical request to the chosen provider, with measured retries."""
    spec = config.get_provider(provider)
    request_no = len({r["request_no"] for r in logged_requests(provider)}) + 1
    kwargs: dict = {
        "model": spec["model"],
        "messages": messages,
        "reasoning_effort": spec["reasoning_effort"],
        spec["max_tokens_param"]: spec["max_output_tokens"],
    }
    if spec.get("extra_body"):
        kwargs["extra_body"] = spec["extra_body"]
    if tools:
        kwargs["tools"] = tools

    retry_delay = 0.0
    for attempt in range(1, config.API_MAX_ATTEMPTS + 1):
        started = time.perf_counter()
        dt_utc = datetime.now(timezone.utc)
        stamp = dt_utc.isoformat(timespec="seconds")
        try:
            resp = client(provider).chat.completions.create(**kwargs)
        except RETRYABLE as exc:
            duration = time.perf_counter() - started
            _log(
                provider,
                {
                    "provider": provider,
                    "request_no": request_no,
                    "attempt": attempt,
                    "stage": stage,
                    "turn": turn,
                    "started_utc": stamp,
                    "latency_s": round(duration, 3),
                    "ok": False,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                },
            )
            if attempt == config.API_MAX_ATTEMPTS:
                raise
            delay = config.API_BACKOFF_S[min(attempt - 1, len(config.API_BACKOFF_S) - 1)]
            time.sleep(delay)
            retry_delay += delay
            continue

        duration = time.perf_counter() - started
        usage = resp.usage.model_dump() if resp.usage else None
        choice = resp.choices[0]
        msg = choice.message
        rc = extract_reasoning_content(msg)
        tool_names = [c.function.name for c in (msg.tool_calls or [])]
        _log(
            provider,
            {
                "provider": provider,
                "request_no": request_no,
                "attempt": attempt,
                "stage": stage,
                "turn": turn,
                "started_utc": stamp,
                "latency_s": round(duration, 3),
                "retry_delay_s": retry_delay,
                "ok": True,
                "id": resp.id,
                "model": resp.model,
                "finish_reason": choice.finish_reason,
                "usage": usage,
                "cost": usage_cost(provider, usage, dt_utc),
                "tool_calls": tool_names,
                "tool_call_batch_size": len(tool_names),
                "content_chars": len(msg.content or ""),
                "reasoning_chars": len(rc or ""),
                "message_fields": sorted(msg.model_dump(exclude_none=True).keys()),
            },
        )
        return resp
    raise RuntimeError("unreachable")
