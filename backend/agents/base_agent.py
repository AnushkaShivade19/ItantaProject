"""
BaseAgent — shared contract + dynamic LLM helper (via litellm).

Concrete agents inherit from this and call ``self.call_groq_json(...)``
to get JSON-structured responses from any provider using litellm.
"""

from __future__ import annotations

import json
import os
import re
import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any

from core.guardrails import Guardrails
from core.logger import event
from core.state_manager import StateManager
import litellm

litellm.suppress_debug_info = True


class BaseAgent(ABC):
    """All agents inherit from this class."""

    name: str = "base"

    def __init__(self, config: dict[str, Any], state: StateManager) -> None:
        """
        Initialize the base agent with configuration and state.

        Args:
            config (dict[str, Any]): The full framework configuration.
            state (StateManager): The application state manager instance.
        """
        self.config = config
        self.state = state
        agent_cfg = config["agents"].get(self.name, {})
        self.agent_cfg: dict[str, Any] = agent_cfg
        self.model: str = agent_cfg.get("model", config["llm"]["default_model"])
        self.fallback_models: list[str] = [
            m for m in agent_cfg.get("fallback_models", config["llm"].get("fallback_models", [])) or []
            if m and m != self.model
        ]
        self.rate_limit_retries: int = int(config["llm"].get("rate_limit_retries", 6))
        self.temperature: float = agent_cfg.get(
            "temperature", config["llm"]["temperature"]
        )
        self.max_tokens: int = int(agent_cfg.get("max_tokens", config["llm"].get("max_tokens", 4096)))
        self.timeout_seconds: int = int(config["llm"].get("timeout_seconds", 90))
        self._api_key: str | None = os.environ.get(
            f"{self.name.upper()}_API_KEY"
        ) or os.environ.get("GROQ_API_KEY")
        self.guardrails = Guardrails(config)
        from core.rate_limiter import limiter

        limiter.configure(config)

    # ---------------- abstract ----------------
    @abstractmethod
    async def execute(self, run_id: str, **kwargs: Any) -> dict[str, Any]:
        """Run the agent for a given run_id and return its output."""

    # ---------------- helpers ----------------
    def log(self, run_id: str, message: str, level: str = "info", **extra: Any) -> None:
        """
        Log an event for this agent.

        Args:
            run_id (str): The run ID.
            message (str): The log message.
            level (str): The log level (e.g., 'info', 'warn', 'error').
            **extra: Additional structured data to log.
        """
        event(run_id, level, self.name, message, **extra)

    def require_key(self, run_id: str) -> str:
        """
        Ensure an API key is available for the LLM call.

        Args:
            run_id (str): The run ID (used for logging on failure).

        Returns:
            str: The API key.

        Raises:
            RuntimeError: If no suitable API key is configured.
        """
        if not self._api_key:
            self.log(
                run_id,
                f"{self.name.upper()}_API_KEY or GROQ_API_KEY missing — add it to backend/.env",
                level="error",
            )
            raise RuntimeError(
                f"{self.name.upper()}_API_KEY and GROQ_API_KEY are not configured."
            )
        return self._api_key

    def coding_standards(self) -> list[str]:
        """Project coding standards from config (FR-08), injected into prompts."""
        return list(self.config.get("coding_standards", []) or [])

    def spec_context(self, run: Any) -> dict[str, Any]:
        """Compact view of the structured specification for code prompts."""
        spec = run.specification or {}
        return {
            "project_name": spec.get("project_name"),
            "description": spec.get("description"),
            "tech_stack": spec.get("tech_stack"),
            "constraints": spec.get("constraints"),
            "acceptance_criteria": spec.get("acceptance_criteria"),
        }

    # ---------------- LLM call helpers ----------------
    def _build_messages(
        self,
        system_prompt: str,
        user_prompt: str,
        extra_messages: list[dict[str, str]] | None,
    ) -> list[dict[str, str]]:
        """
        Construct the message array for the LLM.

        Args:
            system_prompt (str): The system prompt.
            user_prompt (str): The primary user prompt.
            extra_messages (list[dict[str, str]] | None): Any additional messages.

        Returns:
            list[dict[str, str]]: The compiled list of messages.
        """
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if extra_messages:
            messages.extend(extra_messages)
        return messages

    def _parse_json_or_raise(self, run_id: str, content: str) -> dict[str, Any]:
        """
        Safely extract and parse JSON from the LLM's response.

        Args:
            run_id (str): The run ID.
            content (str): The raw text response from the LLM.

        Returns:
            dict[str, Any]: The parsed JSON object.

        Raises:
            RuntimeError: If the content cannot be parsed as JSON.
        """
        try:
            # Strip markdown code blocks if present
            clean_content = re.sub(
                r"^```(?:json)?\s*(.*?)\s*```$", r"\1", content.strip(), flags=re.DOTALL
            )
            return json.loads(clean_content)
        except json.JSONDecodeError as exc:
            self.log(
                run_id,
                f"llm returned invalid JSON: {exc}",
                level="error",
                raw_preview=content[:200],
            )
            raise RuntimeError(f"invalid JSON from {self.model}: {exc}") from exc

    def _log_usage(self, run_id: str, response: Any) -> None:
        """
        Log token usage from an LLM response.

        Args:
            run_id (str): The run ID.
            response (Any): The LiteLLM response object.
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        self.log(
            run_id,
            "llm ok",
            prompt_tokens=getattr(usage, "prompt_tokens", 0),
            completion_tokens=getattr(usage, "completion_tokens", 0),
        )

    def _route(self, model: str) -> str:
        """Prefix the model with its LiteLLM provider based on the API key type."""
        key = self._api_key or ""
        if key.startswith("AIzaSy") and not model.startswith("gemini/"):
            return f"gemini/{model}"
        if key.startswith("gsk_") and not model.startswith("groq/"):
            return f"groq/{model}"
        return model

    def _extra_params(self, model: str) -> dict[str, Any]:
        """Provider-specific knobs — reasoning effort for gpt-oss reasoning models."""
        effort = self.agent_cfg.get("reasoning_effort", self.config["llm"].get("reasoning_effort"))
        if effort and "gpt-oss" in model:
            return {"reasoning_effort": effort}
        return {}

    async def call_groq_json(
        self,
        run_id: str,
        system_prompt: str,
        user_prompt: str,
        extra_messages: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """
        Call the LLM enforcing a JSON output, then parse and return it.

        Free-tier protection (see ``core.rate_limiter``): the call first
        reserves ``prompt + max_tokens`` in the model's per-minute budget and
        waits for capacity (or moves to a fallback model with its own quota).
        Rate-limit errors are retried *inside* this call so a 429 never
        restarts the whole agent step.

        Args:
            run_id (str): The run ID.
            system_prompt (str): The system instruction prompt.
            user_prompt (str): The user instruction prompt.
            extra_messages (list[dict[str, str]] | None): Additional conversation context.

        Returns:
            dict[str, Any]: The parsed JSON response.
        """
        from core.rate_limiter import estimate_tokens, limiter

        self.require_key(run_id)
        candidates = [self._route(m) for m in [self.model, *self.fallback_models]]
        prompt_tokens = estimate_tokens(system_prompt, user_prompt,
                                        *(m["content"] for m in extra_messages or []))
        budget = limiter.budget(candidates[0])
        if prompt_tokens + 600 > budget:  # last resort: keep head + tail of an oversized payload
            keep = int((budget - 600 - estimate_tokens(system_prompt)) * 3.2)
            marker = "\n…(context truncated to fit rate limit)…\n"
            user_prompt = user_prompt[: keep // 2] + marker + user_prompt[-keep // 2:]
            prompt_tokens = estimate_tokens(system_prompt, user_prompt)
            self.log(run_id, "prompt truncated to fit the per-minute token budget", level="warn")
        messages = self._build_messages(system_prompt, user_prompt, extra_messages)

        last_exc: Exception | None = None
        want_tokens = self.max_tokens
        for attempt in range(1, self.rate_limit_retries + 1):
            max_tokens = limiter.fit_max_tokens(candidates[0], prompt_tokens, want_tokens)
            ticket = await limiter.acquire(candidates, prompt_tokens + max_tokens)
            model = ticket.model
            if ticket.waited_s >= 1:
                self.log(run_id, f"throttle · waited {ticket.waited_s:.1f}s for {model} budget")
                self.state.bump_metric(run_id, "throttle_wait_s", int(round(ticket.waited_s)))
            self.log(run_id, f"llm call · model={model} temp={self.temperature} max_tokens={max_tokens}")
            started = time.monotonic()
            try:
                response = await litellm.acompletion(
                    model=model,
                    messages=messages,
                    temperature=self.temperature,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                    api_key=self._api_key,
                    timeout=self.timeout_seconds,
                    **self._extra_params(model),
                )
            except Exception as exc:
                latency = int((time.monotonic() - started) * 1000)
                self.state.record_llm_call(run_id, self.name, ok=False, model=model,
                                           latency_ms=latency, error=str(exc))
                text = str(exc)
                if "429" in text or "rate_limit" in text.lower() or "ResourceExhausted" in text:
                    wait = limiter.penalize(model, text)
                    self.log(run_id, f"llm 429 on {model} · blocked {wait:.1f}s · retry "
                                     f"{attempt}/{self.rate_limit_retries}", level="warn")
                    last_exc = exc
                    continue
                if "json_validate_failed" in text and "max completion tokens" in text and attempt < 3:
                    # answer was cut off: retry once or twice with a bigger cap (still within budget)
                    want_tokens = int(max_tokens * 1.6)
                    self.log(run_id, f"answer truncated at max_tokens={max_tokens} on {model} · "
                                     f"retrying with {limiter.fit_max_tokens(model, prompt_tokens, want_tokens)}",
                             level="warn")
                    last_exc = exc
                    continue
                if "503" in text or "ServiceUnavailableError" in text or "UNAVAILABLE" in text:
                    await asyncio.sleep(10.0)
                raise

            usage = getattr(response, "usage", None)
            p_tok = getattr(usage, "prompt_tokens", 0) or 0
            c_tok = getattr(usage, "completion_tokens", 0) or 0
            limiter.settle(ticket, (p_tok + c_tok) or None)
            self.state.record_llm_call(run_id, self.name, ok=True, prompt_tokens=p_tok,
                                       completion_tokens=c_tok, model=model,
                                       latency_ms=int((time.monotonic() - started) * 1000))
            content = response.choices[0].message.content or "{}"
            parsed = self._parse_json_or_raise(run_id, content)
            self._log_usage(run_id, response)
            return parsed
        raise last_exc or RuntimeError("rate limit retries exhausted")
