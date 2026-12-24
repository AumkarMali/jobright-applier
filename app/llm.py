"""LLM client for any OpenAI-compatible chat-completions API.

Works with NVIDIA NIM, OpenAI, OpenRouter, Groq, Google Gemini (OpenAI mode),
Together, Mistral, Ollama and anything else that speaks
POST {base_url}/chat/completions with a Bearer key.

- Simple retry with exponential backoff on 429/5xx/timeouts.
- Self-adjusting: providers and models disagree on a few request fields
  (reasoning_effort, max_tokens vs max_completion_tokens, temperature, the
  system role). If a request is rejected with a 400 that names one of them,
  the field is adjusted once and the call is retried automatically.
- The key is only sent as a header and is never logged.

Tailoring rule enforced in the prompt: never invent experience, skills or
dates that are not in the base resume - only reword and reorder.
"""
from __future__ import annotations

import base64
import json
import logging
import random
import time
from typing import Any
from urllib.parse import urlparse

import requests

from app import watch

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


class LLMError(Exception):
    pass


def is_local_url(base_url: str) -> bool:
    return (urlparse(base_url).hostname or "").lower() in LOCAL_HOSTS


class LLMClient:
    blind_models: set[str] = set()      # models that refused a screenshot
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: int = 120,
        max_retries: int = 4,
        backoff_base: float = 2.0,
        reasoning_effort: str | None = None,
    ) -> None:
        if not base_url:
            raise LLMError("No AI service address (base URL) is set.")
        if not model:
            raise LLMError("No AI model is set.")
        if not api_key and not is_local_url(base_url):
            raise LLMError(
                "No AI API key is set. Add it on the Home page (Your AI) or "
                "put LLM_API_KEY=... in your .env file."
            )
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        # None = automatic, "" = never send, otherwise send this value.
        # Automatic only sends "low" to NVIDIA, where reasoning models such as
        # z-ai/glm-5.3-flash otherwise think at max effort, burn the whole
        # token budget and return nothing.
        self._effort = reasoning_effort
        self._omit: set[str] = set()
        self._token_param = "max_tokens"
        self._merge_system = False
        self._session = requests.Session()

    # -- request building ----------------------------------------------------
    def _effective_effort(self) -> str:
        if self._effort is not None:
            return self._effort
        host = (urlparse(self.base_url).hostname or "").lower()
        return "low" if host.endswith("nvidia.com") else ""

    def _build_payload(self, system: str, user: str, temperature: float) -> dict[str, Any]:
        if self._merge_system:
            messages = [{"role": "user", "content": f"{system}\n\n{user}"}]
        else:
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]
        payload: dict[str, Any] = {"model": self.model, "messages": messages,
                                   self._token_param: 4096}
        if "temperature" not in self._omit:
            payload["temperature"] = temperature
        effort = self._effective_effort()
        if effort and "reasoning_effort" not in self._omit:
            payload["reasoning_effort"] = effort
        return payload

    def _adapt(self, body: str) -> bool:
        """React to a 400 that names an unsupported field. True = retry."""
        b = body.lower()
        if "reasoning_effort" in b and "reasoning_effort" not in self._omit:
            self._omit.add("reasoning_effort")
        elif "max_completion_tokens" in b and self._token_param == "max_tokens":
            self._token_param = "max_completion_tokens"
        elif "max_tokens" in b and self._token_param == "max_completion_tokens":
            self._token_param = "max_tokens"
        elif "temperature" in b and "temperature" not in self._omit:
            self._omit.add("temperature")
        elif ("system" in b or "developer" in b) and "role" in b and not self._merge_system:
            self._merge_system = True
        else:
            return False
        log.info("Adjusting LLM request after HTTP 400 and retrying.")
        return True

    @staticmethod
    def _http_error(status: int, body: str) -> LLMError:
        snippet = " ".join((body or "").split())[:300]
        if status in (401, 403):
            hint = "The provider rejected the API key. Check that the key belongs to this provider."
        elif status == 404:
            hint = "Not found. Check the model name and the service address (base URL)."
        elif status == 402:
            hint = "The provider says this account has no credit for that model."
        elif status == 429:
            hint = "Rate limited or out of quota. Wait a bit or pick another model."
        else:
            hint = "The provider refused the request."
        return LLMError(f"{hint} (HTTP {status}: {snippet})")

    # -- calling -------------------------------------------------------------
    def chat(self, system: str, user: str, temperature: float = 0.2,
             image: bytes | None = None) -> str:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = f"{self.base_url}/chat/completions"

        last_error = "unknown error"
        began, attempt = time.monotonic(), 0
        while True:
            payload = self._build_payload(system, user, temperature)
            seeing = image is not None and self.model not in LLMClient.blind_models
            if seeing:
                message = payload["messages"][-1]
                message["content"] = [
                    {"type": "text", "text": message["content"]},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}}]
            status = None
            try:
                response = self._session.post(
                    url, headers=headers, json=payload, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError,
                    requests.exceptions.ChunkedEncodingError) as exc:
                last_error = f"network error: {exc.__class__.__name__}"
                log.warning("LLM attempt %d failed: %s", attempt + 1, last_error)
            else:
                status = response.status_code
                if status == 200:
                    text = self._extract_text(response)
                    watch.note("ai", task=" ".join(system.split())[:80], asked=user.rpartition("QUESTIONS:\n")[2][-9000:], reply=text,
                               seconds=round(time.monotonic() - began, 1), tokens=response.json().get("usage"))
                    return text
                body = response.text or ""
                if status in RETRYABLE_STATUS:
                    last_error = f"HTTP {status}"
                    log.warning("LLM attempt %d failed: HTTP %s (retryable)",
                                attempt + 1, status)
                elif seeing and status in (400, 413, 415, 422):
                    log.info("%s cannot take screenshots; using page text only.", self.model)
                    LLMClient.blind_models.add(self.model)
                    continue
                elif status in (400, 422) and self._adapt(body):
                    continue  # adjusted the request; does not use up a retry
                else:
                    raise self._http_error(status, body)

            if attempt >= self.max_retries:
                break
            delay = (self.backoff_base ** attempt) + random.uniform(0.0, 0.5)
            log.info("Retrying LLM in %.1fs (attempt %d/%d)...",
                     delay, attempt + 1, self.max_retries)
            time.sleep(delay)
            attempt += 1

        if status == 429:
            raise self._http_error(429, "")
        raise LLMError(f"AI request failed after {self.max_retries + 1} attempts: {last_error}")

    @staticmethod
    def _extract_text(response: requests.Response) -> str:
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise LLMError("The AI service returned something that is not JSON. "
                           "Check the service address (base URL).") from exc
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError(f"Unexpected AI response shape: {str(data)[:300]}") from exc
        if not content.strip():
            raise LLMError(
                "The model returned no text "
                f"(finish_reason={choice.get('finish_reason')}). If it is a "
                "'thinking' model it may have used its whole budget thinking: "
                "set REASONING_EFFORT=low in .env, or pick a different model."
            )
        return content


SYSTEM_PROMPT = """You are an expert resume writer helping a candidate tailor \
their resume to one specific job posting.

Hard rules you must never break:
- NEVER invent, exaggerate or imply experience, skills, employers, job titles, \
education, certifications, dates, metrics or numbers that are not present in \
the BASE RESUME.
- Never change or move dates. Keep every employer name and date exactly as written.
- Only reword, reorder, reformat and re-emphasize content that already exists.
- You may mirror keywords from the job description ONLY when the base resume \
genuinely already demonstrates them.

Output format: a single markdown resume. Start with the candidate name as an \
h1, then contact info on one line, then sections (## Summary, ## Skills, \
## Experience, ## Education). Keep it concise and ATS-friendly (no tables, \
no columns). Output ONLY the markdown, no commentary."""


def tailor_resume(
    client: LLMClient, base_resume_md: str, job_title: str, job_company: str,
    job_description: str,
) -> str:
    user_prompt = f"""BASE RESUME (the only source of truth):
---
{base_resume_md}
---

JOB TO TAILOR FOR:
Title: {job_title}
Company: {job_company}
Description:
{job_description[:12000]}

Rewrite the base resume, tailored to this job. Remember: reorder and reword \
only; never invent anything; keep every date and employer exactly."""
    text = client.chat(SYSTEM_PROMPT, user_prompt)
    # Strip markdown code fences if the model added them.
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("markdown"):
            text = text[len("markdown"):]
    return text.strip() + "\n"
