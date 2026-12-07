"""Analyst Agent — listens to price ticks + news events, computes technicals,
produces a signal (BUY / SELL / HOLD + confidence + reasoning).

Reasoning: LLM (if the agent's provider has a key) or a transparent rule
summary. The score itself is always computed from indicators + sentiment in
code, so the signal is reproducible even without a key.
"""
from __future__ import annotations

from .bus import Agent, MessageBus
from .indicators import analyse
from .llm_decision import LLMDecisionEngine
from .providers import BaseProvider, get_provider


class AnalystAgent(Agent):
    name = "analyst"

    def __init__(self, bus: MessageBus, provider_name: str = "openai",
                 provider: BaseProvider | None = None):
        super().__init__(bus)
        self.provider = provider or get_provider(provider_name)
        self.engine = self.provider.name
        self.news_sentiment: dict[str, float] = {}
        self._sentiment_samples: dict[str, list[float]] = {}
        # The LLM Decision Engine (set by the Coordinator). None = rules only.
        self.decision_engine: LLMDecisionEngine | None = None
        bus.subscribe("news_event", self._on_news)
        bus.subscribe("price_tick", self._on_tick)

    def _on_news(self, event) -> None:
        symbol = event.payload["symbol"]
        self._sentiment_samples.setdefault(symbol, []).append(event.payload["sentiment"])
        samples = self._sentiment_samples[symbol]
        # average across all headlines seen for the symbol, not just the last
        self.news_sentiment[symbol] = round(sum(samples) / len(samples), 3)

    def _on_tick(self, event) -> None:
        pass  # ticks are pulled by the coordinator; kept for the bus log

    def signal(self, symbol: str, closes: list[float], volumes: list[float] | None = None,
               packet: dict | None = None) -> dict:
        """Produce a trading signal.

        ``packet`` is the full decision packet built by the Coordinator
        (news + indicators + price + positions + risk state). When the LLM
        Decision Engine is attached and a packet is given, the LLM decides
        and the rule-based score below is only the fallback. Without a
        packet (or with no engine), the rules decide directly.
        """
        rule = self._rule_signal(symbol, closes, volumes)
        if self.decision_engine is not None and packet is not None:
            decision = self.decision_engine.decide(
                packet, fallback_fn=lambda _p: rule)
            result = {
                "symbol": symbol,
                "action": decision["decision"],
                "confidence": decision["confidence"],
                "score": rule["score"],
                "reasoning": decision["reasoning"],
                "engine": (f"llm:{decision['provider']}" if decision["source"] in ("llm", "cache")
                           else self.provider.name),
                "technicals": rule["technicals"],
                "sentiment": rule["sentiment"],
                "llm_decision": decision,
                "decision_source": decision["source"],
            }
        else:
            result = rule
        self.send("analyst_signal", result)
        self.say(f"📊 {symbol}: {result['action']} (conf {result['confidence']:.2f}, "
                 f"score {result['score']:+.1f}, via {result.get('decision_source', 'rules')})"
                 f" — {result['reasoning'][:110]}",
                 symbol=symbol, action=result["action"])
        return result

    def _rule_signal(self, symbol: str, closes: list[float],
                     volumes: list[float] | None = None) -> dict:
        """The transparent rule-based signal — the LLM's fallback, and the
        decision when no LLM is configured. Score is always computed in
        code, so it is reproducible even without a key."""
        tech = analyse(closes, volumes)
        sentiment = self.news_sentiment.get(symbol, 0.0)

        score = 0.0
        reasons: list[str] = []
        if tech["trend"] == "up":
            score += 1.0
            reasons.append(f"price above 50-day average (trend up)")
        elif tech["trend"] == "down":
            score -= 1.0
            reasons.append("price below 50-day average (trend down)")
        rsi = tech["rsi14"]
        if rsi is not None:
            if rsi < 30:
                score += 1.0
                reasons.append(f"RSI {rsi:.0f} — oversold, bounce likely")
            elif rsi > 70:
                score -= 1.0
                reasons.append(f"RSI {rsi:.0f} — overbought, pullback likely")
            else:
                reasons.append(f"RSI {rsi:.0f} — neutral")
        macd = tech["macd"]
        if macd:
            if macd["histogram"] > 0:
                score += 0.5
                reasons.append("MACD histogram positive (momentum up)")
            else:
                score -= 0.5
                reasons.append("MACD histogram negative (momentum down)")
        if sentiment > 0.2:
            score += 0.5
            reasons.append(f"news sentiment positive ({sentiment:+.2f})")
        elif sentiment < -0.2:
            score -= 0.5
            reasons.append(f"news sentiment negative ({sentiment:+.2f})")

        if score >= 1.5:
            action, confidence = "BUY", min(0.95, 0.55 + score * 0.1)
        elif score <= -1.5:
            action, confidence = "SELL", min(0.95, 0.55 + abs(score) * 0.1)
        else:
            action, confidence = "HOLD", 0.5

        reasoning = "; ".join(reasons)
        # Only ask the LLM for prose when the Decision Engine is NOT attached:
        # with the engine, the LLM already decided (one call per symbol, not two).
        if self.provider.name != "local" and self.decision_engine is None:
            llm_reason = self._llm_reasoning(symbol, action, tech, sentiment, reasons)
            if llm_reason:
                reasoning = llm_reason

        return {
            "symbol": symbol,
            "action": action,
            "confidence": round(confidence, 2),
            "score": round(score, 2),
            "reasoning": reasoning,
            "engine": self.provider.name,
            "technicals": tech,
            "sentiment": sentiment,
            "decision_source": "rules",
        }

    def _llm_reasoning(self, symbol, action, tech, sentiment, reasons) -> str | None:
        prompt = (
            f"Stock {symbol}. Proposed action: {action}. Technicals: trend={tech['trend']}, "
            f"RSI={tech['rsi14']}, MACD histogram={tech['macd']['histogram'] if tech['macd'] else None}, "
            f"news sentiment={sentiment:+.2f}. Rule-based reasons: {'; '.join(reasons)}. "
            "In 2 sentences, explain whether you agree with this action and why, for a trader."
        )
        try:
            result = self.provider.complete(prompt, system="You are a senior equity analyst.")
            return result.text.strip() or None
        except Exception:
            return None
