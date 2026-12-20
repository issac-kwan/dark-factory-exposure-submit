"""OpenRouter API client with structured telemetry envelopes.

Every completion returns a :class:`CallEnvelope` carrying tokens, cost, latency,
status and failure mode. The envelope is appended to the trace through the
``telemetry`` store so the band can audit model spend and failure modes without
re-parsing provider logs.

The client reads the key from ``OPENROUTER_API_KEY`` and never stores it in a
file. If no key is present and ``dry_run`` is true, it returns a synthetic
envelope so routing/accounting logic can be exercised offline (e.g. in tests).
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from factory.config import api_key_from_env

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class MissingApiKey(RuntimeError):
    pass


@dataclass
class CallEnvelope:
    request_id: str
    task_id: str
    stage: str
    seat_role: str
    tier: str
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: float
    status: str            # ok | error | timeout | rate_limited | escalation
    error: str | None = None
    failure_mode: str | None = None
    score: float | None = None
    ts: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "task_id": self.task_id,
            "stage": self.stage,
            "seat_role": self.seat_role,
            "tier": self.tier,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "latency_ms": round(self.latency_ms, 2),
            "status": self.status,
            "error": self.error,
            "failure_mode": self.failure_mode,
            "score": self.score,
            "ts": self.ts,
            "meta": self.meta,
        }


class OpenRouterClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        config=None,
        dry_run: bool = False,
        telemetry=None,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.config = config
        self.dry_run = dry_run or not self.api_key
        self.telemetry = telemetry
        self._spend = 0.0
        self.budget_cap = getattr(config, "budget_cap_usd", None)

    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        task_id: str = "",
        stage: str = "",
        seat_role: str = "",
        tier: str = "",
        prompt_version: str = "v0",
        temperature: float = 0.2,
        max_tokens: int | None = None,
        expect_status: str = "ok",
        failure_mode: str | None = None,
    ) -> CallEnvelope:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens

        started = time.time()
        envelope = CallEnvelope(
            request_id=f"req-{int(started * 1000)}",
            task_id=task_id,
            stage=stage,
            seat_role=seat_role,
            tier=tier,
            model=model,
            prompt_version=prompt_version,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            latency_ms=0.0,
            status=expect_status,
            error=None,
            failure_mode=failure_mode,
        )

        if self.budget_cap is not None and self._spend >= self.budget_cap:
            envelope.status = "budget_exceeded"
            envelope.failure_mode = "budget"
            envelope.error = f"budget cap reached (${self._spend:.2f} >= ${self.budget_cap:.2f})"
            envelope.latency_ms = (time.time() - started) * 1000.0
            if self.telemetry is not None:
                self.telemetry.record(envelope)
            return envelope

        try:
            if self.dry_run:
                self._dry_run_fill(envelope, messages)
            else:
                self._perform(envelope, payload)
        except MissingApiKey:
            envelope.status = "error"
            envelope.error = "OPENROUTER_API_KEY not set"
            envelope.failure_mode = "missing_key"
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                envelope.status = "rate_limited"
                envelope.error = "rate limited"
                envelope.failure_mode = "rate_limited"
            else:
                envelope.status = "error"
                envelope.error = f"HTTP {exc.code}: {exc.reason}"
                envelope.failure_mode = "http_error"
        except urllib.error.URLError as exc:
            envelope.status = "error"
            envelope.error = f"URL error: {exc.reason}"
            envelope.failure_mode = "network"
        except TimeoutError:
            envelope.status = "timeout"
            envelope.error = "request timed out"
            envelope.failure_mode = "timeout"

        envelope.latency_ms = (time.time() - started) * 1000.0
        if self.config and envelope.model:
            envelope.cost_usd = self.config.cost_of(
                envelope.model, envelope.tokens_in, envelope.tokens_out
            )
        self._spend += envelope.cost_usd
        if self.telemetry is not None:
            self.telemetry.record(envelope)
        return envelope

    # -- internals ---------------------------------------------------------
    def _perform(self, envelope: CallEnvelope, payload: dict[str, Any]) -> None:
        if not self.api_key:
            raise MissingApiKey("OPENROUTER_API_KEY is not set")
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/issac-kwan/dark-factory-exposure",
                "X-Title": "Dark Factory Exposure",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120, context=_ssl_context()) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
        choice = data["choices"][0]
        usage = data.get("usage", {})
        envelope.tokens_in = int(usage.get("prompt_tokens", 0))
        envelope.tokens_out = int(usage.get("completion_tokens", 0))
        envelope.meta["finish_reason"] = choice.get("finish_reason")
        envelope.meta["model"] = data.get("model", "")
        content = choice.get("message", {}).get("content", "")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        envelope.meta["output"] = content

    def _dry_run_fill(self, envelope: CallEnvelope, messages: list[dict[str, Any]]) -> None:
        # Synthesize a deterministic token estimate so offline tests can verify
        # accounting and routing without spending money.
        text = _flatten_text(messages)
        envelope.tokens_in = max(1, len(text) // 4)
        envelope.tokens_out = max(8, (len(text) % 400) or 40)
        envelope.meta["dry_run"] = True
        envelope.meta["output"] = f"<dry-run response for: {text[:40]}>"


def _ssl_context() -> ssl.SSLContext:
    """Return an SSL context that pins a CA bundle.

    macOS ``python.org`` builds do not load the system keychain by default, so
    ``urllib`` fails certificate verification unless a CA bundle is supplied.
    Prefer ``certifi``'s bundle when installed; otherwise fall back to the
    default context (which reads ``SSL_CERT_FILE``/``SSL_CERT_DIR``).
    """
    context = ssl.create_default_context()
    try:
        import certifi  # type: ignore

        context.load_verify_locations(certifi.where())
    except Exception:
        pass
    return context


def _flatten_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in messages:
        c = m.get("content", "")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts.append(" ".join(str(x.get("text", "")) for x in c if isinstance(x, dict)))
    return " ".join(parts)
