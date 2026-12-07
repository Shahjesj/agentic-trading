"""LLM Decision Engine — the LLM makes the trading call, with guardrails.

Every decision cycle builds ONE structured packet (news + sentiment,
indicators, price + source/freshness, positions, cash, risk state) and asks
the configured LLM provider (Gemini / Claude / OpenAI, or any key the user
added) to decide BUY / SELL / HOLD as STRICT JSON.

The LLM never trades unchecked:
  - the symbol must be in the user's whitelist, else the decision is rejected
  - confidence below the threshold (default 0.55) is downgraded to HOLD
  - a decision that flatly contradicts the indicators (BUY while RSI > 80
    overbought + negative news, SELL while RSI < 20 oversold + positive
    news) is downgraded to HOLD and the disagreement is logged
  - the suggested position size is clamped to the Risk Agent caps
    (paper 10% / live 5% of equity)
  - any LLM error, timeout (>15 s), empty or malformed output falls back to
    the existing rule-based analyst, and the fallback is logged
  - the Risk Agent still vets every approved signal afterwards — the LLM
    never bypasses risk, in paper or live mode.

Speed: news + market fetches run in parallel, the LLM call has a 15 s
timeout, identical decision packets are cached for 60 s, and every cycle
logs its latency. Target: a full cycle under 10 s when data is fresh.
"""
from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor

from .providers import BaseProvider, get_provider, parse_json_safely, redact

DECISION_TIMEOUT_S = 15.0
CACHE_TTL_S = 60.0
DEFAULT_CONFIDENCE_THRESHOLD = 0.55
MIN_CONFIDENCE_THRESHOLD = 0.5
MAX_CONFIDENCE_THRESHOLD = 0.9

DECISIONS = ("BUY", "SELL", "HOLD")

SYSTEM_PROMPT = (
    "You are the decision engine of a multi-agent trading system. "
    "You decide whether to BUY, SELL or HOLD one stock, from the data packet "
    "below. Be conservative: when the evidence is mixed or weak, say HOLD. "
    "You must reply with STRICT JSON only — no prose, no markdown fences "
    "around anything else — matching this exact shape:\n"
    '{"decision": "BUY"|"SELL"|"HOLD", "confidence": 0.0-1.0, '
    '"reasoning": "2-3 sentences, plain English", '
    '"suggested_size_pct": 0.0-10.0 (percent of equity for a new position), '
    '"risk_notes": "what could go wrong", '
    '"key_factors": ["short factor 1", "short factor 2"]}'
)


def build_packet(symbol: str, closes: list[float], volumes: list[float] | None,
                 headlines: list[dict], quote, positions: dict, cash: float,
                 equity: float, risk_state: dict, technicals: dict) -> dict:
    """Assemble everything the LLM needs for one decision, in one packet."""
    return {
        "symbol": symbol,
        "price": round(quote.price, 2) if quote is not None else None,
        "price_source": getattr(quote, "source", "unknown") if quote is not None else "unknown",
        "price_freshness": getattr(quote, "label", "unknown") if quote is not None else "unknown",
        "price_live": bool(getattr(quote, "live", False)) if quote is not None else False,
        "price_change_pct": (round(quote.change_pct, 2)
                             if quote is not None and quote.change_pct is not None else None),
        "technicals": {
            "trend": technicals.get("trend"),
            "rsi14": (round(technicals["rsi14"], 1)
                      if technicals.get("rsi14") is not None else None),
            "macd_histogram": (round(technicals["macd"]["histogram"], 3)
                               if technicals.get("macd") else None),
            "sma20": (round(technicals["sma20"], 2)
                      if technicals.get("sma20") is not None else None),
            "sma50": (round(technicals["sma50"], 2)
                      if technicals.get("sma50") is not None else None),
            "volume_ratio": (round(technicals["volume_ratio"], 2)
                             if technicals.get("volume_ratio") is not None else None),
        },
        "news": [
            {"headline": h.get("headline", ""), "sentiment": h.get("sentiment"),
             "source": h.get("source", ""), "engine": h.get("engine", "")}
            for h in (headlines or [])[:5]
        ],
        "news_sentiment": (round(sum(h.get("sentiment", 0.0) for h in (headlines or []))
                                  / max(len(headlines or []), 1), 3)
                           if headlines else 0.0),
        "positions": positions,
        "cash": round(cash, 2),
        "equity": round(equity, 2),
        "risk_state": risk_state,
        "closes_tail": [round(c, 2) for c in (closes or [])[-10:]],
    }


def build_prompt(packet: dict) -> str:
    """The exact prompt sent to the LLM: packet + strict JSON contract."""
    return (
        "Decide whether to BUY, SELL or HOLD this stock. Reply with STRICT "
        "JSON only, exactly this shape:\n"
        '{"decision": "BUY"|"SELL"|"HOLD", "confidence": 0.0-1.0, '
        '"reasoning": "2-3 sentences", "suggested_size_pct": 0.0-10.0, '
        '"risk_notes": "what could go wrong", '
        '"key_factors": ["factor 1", "factor 2"]}\n\n'
        f"DECISION PACKET:\n{json.dumps(packet, indent=2)}\n\n"
        "Rules: prefer HOLD when the evidence is mixed. Never invent prices "
        "or headlines — use only the packet above. suggested_size_pct is a "
        "percent of total equity for a NEW position, 0 for HOLD."
    )


def extract_decision_json(text: str) -> dict | None:
    """Pull a JSON object out of an LLM reply (tolerates ```json fences)."""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # strip a markdown fence: ```json ... ``` or ``` ... ```
        cleaned = cleaned.lstrip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.rstrip("`").strip()
    return parse_json_safely(cleaned)


def validate_decision(raw: object) -> tuple[dict | None, str]:
    """Check the parsed JSON against the decision schema.

    Returns (decision, error). ``error`` is empty when valid.
    """
    if not isinstance(raw, dict):
        return None, "LLM reply is not a JSON object"
    decision = raw.get("decision")
    if decision not in DECISIONS:
        return None, f"invalid decision: {decision!r} (want BUY, SELL or HOLD)"
    try:
        confidence = float(raw.get("confidence"))
    except (TypeError, ValueError):
        return None, "confidence is missing or not a number"
    if not 0.0 <= confidence <= 1.0:
        return None, f"confidence {confidence} out of range 0-1"
    try:
        size_pct = float(raw.get("suggested_size_pct", 0.0))
    except (TypeError, ValueError):
        return None, "suggested_size_pct is not a number"
    reasoning = raw.get("reasoning")
    if not isinstance(reasoning, str) or not reasoning.strip():
        return None, "reasoning is missing or empty"
    factors = raw.get("key_factors", [])
    if not isinstance(factors, list) or not all(isinstance(f, str) for f in factors):
        return None, "key_factors must be a list of strings"
    risk_notes = raw.get("risk_notes", "")
    if not isinstance(risk_notes, str):
        return None, "risk_notes must be a string"
    return {
        "decision": decision,
        "confidence": round(confidence, 2),
        "reasoning": reasoning.strip(),
        "suggested_size_pct": round(size_pct, 2),
        "risk_notes": risk_notes.strip(),
        "key_factors": [f.strip() for f in factors if f.strip()],
    }, ""


def disagreement(technicals: dict, sentiment: float, action: str) -> str | None:
    """Strong contradiction between the LLM call and the hard numbers.

    Returns a human-readable reason, or None when there is no strong
    contradiction. A downgrade to HOLD is the safe response.
    """
    rsi = technicals.get("rsi14")
    if action == "BUY":
        if rsi is not None and rsi > 80:
            return f"LLM said BUY but RSI {rsi:.0f} is deeply overbought"
        if sentiment < -0.5:
            return f"LLM said BUY but news sentiment is strongly negative ({sentiment:+.2f})"
    if action == "SELL":
        if rsi is not None and rsi < 20:
            return f"LLM said SELL but RSI {rsi:.0f} is deeply oversold"
        if sentiment > 0.5:
            return f"LLM said SELL but news sentiment is strongly positive ({sentiment:+.2f})"
    return None


class LLMDecisionEngine:
    """Asks the configured LLM to decide, then guards the answer.

    ``fallback_fn`` is the rule-based analyst: it receives the packet and
    returns a signal dict with ``action`` / ``confidence`` / ``reasoning``.
    """

    def __init__(self, provider: BaseProvider | None = None,
                 provider_name: str = "openai", mode: str = "llm",
                 confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
                 max_position_pct: float = 10.0,
                 symbols: list[str] | None = None,
                 timeout_s: float = DECISION_TIMEOUT_S,
                 cache_ttl_s: float = CACHE_TTL_S):
        self.provider = provider or get_provider(provider_name)
        self.requested_provider = provider_name
        self.mode = mode if mode in ("llm", "rules") else "llm"
        self.confidence_threshold = max(MIN_CONFIDENCE_THRESHOLD,
                                        min(MAX_CONFIDENCE_THRESHOLD, confidence_threshold))
        self.max_position_pct = max_position_pct
        self.symbols = [s.upper() for s in (symbols or [])]
        self.timeout_s = timeout_s
        self.cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, dict]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm-decision")
        self.last_decision: dict | None = None
        self.last_latency_ms: float | None = None
        self.decisions: list[dict] = []

    # -- configuration ----------------------------------------------------
    @property
    def enabled(self) -> bool:
        """True only when LLM mode is on AND a real provider key exists."""
        return self.mode == "llm" and self.provider.name != "local"

    @property
    def provider_name(self) -> str:
        return self.provider.name

    def set_mode(self, mode: str) -> bool:
        if mode not in ("llm", "rules"):
            return False
        self.mode = mode
        return True

    def set_confidence_threshold(self, value: float) -> bool:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return False
        if not MIN_CONFIDENCE_THRESHOLD <= value <= MAX_CONFIDENCE_THRESHOLD:
            return False
        self.confidence_threshold = value
        return True

    def set_provider(self, provider: BaseProvider) -> None:
        self.provider = provider

    # -- cache ------------------------------------------------------------
    def _cache_key(self, packet: dict) -> str:
        key_material = {
            "symbol": packet.get("symbol"),
            "price": packet.get("price"),
            "rsi": packet.get("technicals", {}).get("rsi14"),
            "sentiment": packet.get("news_sentiment"),
            "positions": packet.get("positions"),
            "cash": packet.get("cash"),
            "equity": packet.get("equity"),
            "mode": self.mode,
        }
        return hashlib.sha256(
            json.dumps(key_material, sort_keys=True, default=str).encode()).hexdigest()

    # -- main entry point -------------------------------------------------
    def decide(self, packet: dict, fallback_fn) -> dict:
        """Return a guarded decision dict for one symbol.

        ``fallback_fn(packet)`` must return a rule-based signal dict with
        ``action`` / ``confidence`` / ``reasoning`` keys.
        """
        t0 = time.monotonic()
        symbol = (packet.get("symbol") or "").upper()
        notes: list[str] = []

        def _finish(decision: dict, source: str, fallback_used: bool) -> dict:
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            decision = {
                **decision,
                "symbol": symbol,
                "source": source,
                "provider": self.provider.name,
                "latency_ms": latency_ms,
                "guardrail_notes": notes,
                "fallback_used": fallback_used,
            }
            self.last_decision = decision
            self.last_latency_ms = latency_ms
            self.decisions.append(decision)
            return decision

        def _fallback(reason: str) -> dict:
            notes.append(reason)
            rule = fallback_fn(packet)
            action = rule.get("action", "HOLD")
            return _finish({
                "decision": action if action in DECISIONS else "HOLD",
                "confidence": round(float(rule.get("confidence", 0.5)), 2),
                "reasoning": rule.get("reasoning", "rule-based fallback"),
                "suggested_size_pct": (self.max_position_pct if action == "BUY" else 0.0),
                "risk_notes": "rule-based fallback — no LLM decision used",
                "key_factors": ["rule-based fallback"],
            }, "rules-fallback", True)

        # Guardrail 1: symbol whitelist.
        if self.symbols and symbol not in self.symbols:
            return _fallback(f"symbol {symbol} is not in the trading whitelist — rejected")

        # Cache: identical packet within the TTL reuses the last decision.
        if self.enabled:
            key = self._cache_key(packet)
            cached = self._cache.get(key)
            if cached and time.monotonic() - cached[0] < self.cache_ttl_s:
                decision = dict(cached[1])
                decision["source"] = "cache"
                decision["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                decision["guardrail_notes"] = ["served from 60s decision cache"]
                self.last_decision = decision
                self.last_latency_ms = decision["latency_ms"]
                self.decisions.append(decision)
                return decision

        # LLM mode off, or no key: rules decide.
        if not self.enabled:
            reason = ("decision engine is in rules-only mode" if self.mode == "rules"
                      else f"no {self.requested_provider} key configured — rules decide")
            return _fallback(reason)

        # Call the LLM with a hard timeout; anything that goes wrong
        # (timeout, network error, empty reply) falls back to the rules.
        try:
            prompt = build_prompt(packet)
            future = self._executor.submit(
                self.provider.complete, prompt, SYSTEM_PROMPT)
            result = future.result(timeout=self.timeout_s)
            raw_text = (result.text or "").strip()
        except Exception as exc:  # noqa: BLE001 — timeout, network, provider error
            return _fallback(f"LLM call failed ({type(exc).__name__}) — rules decide")
        if not raw_text:
            return _fallback("LLM returned an empty reply — rules decide")

        parsed = extract_decision_json(raw_text)
        decision, error = validate_decision(parsed)
        if decision is None:
            return _fallback(f"LLM reply failed validation ({error}) — rules decide")

        # Guardrail 2: low confidence -> HOLD.
        if decision["decision"] in ("BUY", "SELL") and decision["confidence"] < self.confidence_threshold:
            notes.append(
                f"confidence {decision['confidence']:.2f} below threshold "
                f"{self.confidence_threshold:.2f} — downgraded to HOLD")
            decision["decision"] = "HOLD"
            decision["suggested_size_pct"] = 0.0

        # Guardrail 3: flat contradiction with the indicators -> HOLD.
        clash = disagreement(packet.get("technicals", {}),
                             packet.get("news_sentiment", 0.0), decision["decision"])
        if clash:
            notes.append(f"{clash} — downgraded to HOLD")
            decision["decision"] = "HOLD"
            decision["suggested_size_pct"] = 0.0

        # Guardrail 4: clamp the suggested size to the Risk Agent caps.
        size = max(0.0, min(float(decision["suggested_size_pct"]), self.max_position_pct))
        if size != float(decision["suggested_size_pct"]):
            notes.append(
                f"suggested size {decision['suggested_size_pct']}% clamped to "
                f"{self.max_position_pct}% position cap")
        decision["suggested_size_pct"] = round(size, 2)
        if decision["decision"] == "HOLD":
            decision["suggested_size_pct"] = 0.0

        # Cache the guarded decision so an identical packet replays fast.
        key = self._cache_key(packet)
        guarded = _finish(decision, "llm", False)
        self._cache[key] = (time.monotonic(), dict(guarded))
        return guarded

    def status(self) -> dict:
        """Dashboard view of the engine: settings + last decision."""
        return {
            "mode": self.mode,
            "enabled": self.enabled,
            "provider_requested": self.requested_provider,
            "provider_actual": self.provider.name,
            "confidence_threshold": self.confidence_threshold,
            "max_position_pct": self.max_position_pct,
            "timeout_s": self.timeout_s,
            "cache_ttl_s": self.cache_ttl_s,
            "last_decision": self.last_decision,
            "last_latency_ms": self.last_latency_ms,
            "decisions_made": len(self.decisions),
        }
