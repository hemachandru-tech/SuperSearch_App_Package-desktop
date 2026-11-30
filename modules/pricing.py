"""
Gemini cost per file, in US dollars and Indian rupees.

Prices are USD per 1,000,000 tokens (standard tier). Output price includes the model's
"thinking" tokens. Verified source: https://ai.google.dev/gemini-api/docs/pricing

Change them in .env without touching code:
    GEMINI_PRICE_IN_USD_PER_M=0.30     # input  USD per 1M tokens
    GEMINI_PRICE_OUT_USD_PER_M=2.50    # output USD per 1M tokens
    USD_TO_INR=96.5                    # exchange rate (set the current one; this is approximate)
"""
import os

# model -> (input USD per 1M, output USD per 1M)
PRICES_USD_PER_M = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
}
DEFAULT_USD_TO_INR = 96.5   # approximate (latest dated rate found, July 2026) — override with USD_TO_INR


def _price(model):
    env_in = os.getenv("GEMINI_PRICE_IN_USD_PER_M")
    env_out = os.getenv("GEMINI_PRICE_OUT_USD_PER_M")
    if env_in and env_out:
        try:
            return float(env_in), float(env_out)
        except ValueError:
            pass
    return PRICES_USD_PER_M.get((model or "").strip())


def usd_to_inr():
    try:
        return float(os.getenv("USD_TO_INR") or DEFAULT_USD_TO_INR)
    except ValueError:
        return DEFAULT_USD_TO_INR


def cost(model, input_tokens, output_tokens):
    """Returns {'usd': float, 'inr': float} or None when the model's price is unknown."""
    p = _price(model)
    if not p:
        return None
    usd = (input_tokens or 0) / 1e6 * p[0] + (output_tokens or 0) / 1e6 * p[1]
    return {"usd": round(usd, 6), "inr": round(usd * usd_to_inr(), 4)}
