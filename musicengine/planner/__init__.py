"""Planner adapters, selected by the PLANNER_PROVIDER setting.

  rules   - offline keyword planner (default, no API key)        -> planner/rules.py
  mock    - same as rules; name used in tests
  gemini  - Google Gemini reads the prompt, returns structured hints; rules planner builds the plan
  openai  - same with an OpenAI chat model

LLM planners only return *hints* (style, mode, tempo feel, arc, translation, flags).
They never write notes, so the LLM output cannot copy a song. If the provider fails
or times out, the rules planner is used and a PLANNER_FALLBACK warning is recorded.
"""
from __future__ import annotations

import json
import logging

import httpx

from ..styles import STYLES
from .rules import plan_from_request

log = logging.getLogger("musicengine.planner")

SYSTEM = (
    "You plan instrumental background music for videos. Read the user's prompt (any language) and reply with "
    "ONLY a JSON object with these keys: "
    '"language" (ISO code), "english_prompt" (English translation, or the prompt itself), '
    f'"style" (one of {sorted(STYLES)}), "mode" ("major" or "minor"), "tempo_feel" ("slow","medium","fast"), '
    '"arc" ("build","flat","arc"), "mentions_real_work" (true if it names a real song, film score or artist), '
    '"real_work" (the name or ""), "asks_for_vocals" (bool), "contradictory" (bool), '
    '"interpretation" (one short sentence).'
)


class PlannerError(RuntimeError):
    pass


def _gemini(prompt: str, settings) -> dict:
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/{settings.planner_model}:generateContent"
           f"?key={settings.gemini_api_key}")
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
    r = httpx.post(url, json=body, timeout=settings.planner_timeout_s)
    r.raise_for_status()
    return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])


def _openai(prompt: str, settings) -> dict:
    r = httpx.post("https://api.openai.com/v1/chat/completions",
                   headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                   json={"model": settings.planner_model, "temperature": 0,
                         "response_format": {"type": "json_object"},
                         "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]},
                   timeout=settings.planner_timeout_s)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


def get_hints(prompt: str, settings, fault: str | None = None) -> tuple[dict, dict]:
    """Return (hints, provenance). Never raises: failures fall back to rules."""
    provider = settings.planner_provider
    prov = {"provider": provider, "model": settings.planner_model if provider in ("gemini", "openai") else "rules-v1"}
    if provider in ("rules", "mock"):
        if fault == "planner_timeout":
            prov.update(fallback=True, error="injected fault: planner timeout (rules planner has no provider)")
        return {}, prov
    try:
        if fault == "planner_timeout":
            raise httpx.ReadTimeout("injected fault: planner timeout")
        hints = _gemini(prompt, settings) if provider == "gemini" else _openai(prompt, settings)
        if hints.get("style") not in STYLES:
            hints.pop("style", None)
        return hints, prov
    except Exception as exc:  # network error, timeout, bad JSON, quota...
        log.warning("planner provider failed, falling back to rules", extra={"error": str(exc)[:200]})
        prov.update(fallback=True, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        return {}, prov


def make_plan(req: dict, settings, fault: str | None = None):
    hints, prov = get_hints(req["prompt"], settings, fault)
    plan = plan_from_request(req, settings.min_section_gap_s, hints)
    if prov.get("fallback"):
        plan.warnings.append({"code": "PLANNER_FALLBACK",
                              "message": f"The {prov['provider']} planner failed ({prov.get('error')}); "
                                         "the offline rules planner was used instead."})
    plan.planner = {**prov, "hints": hints}  # type: ignore[attr-defined]
    return plan
