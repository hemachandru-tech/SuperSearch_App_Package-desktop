"""
Gemini key test + plain-language error messages.

test_key()  makes ONE tiny real call to the model (a few tokens), so it finds out whether the
            key is valid AND whether the account still has balance / quota - something a
            free "model info" lookup cannot tell.
classify()  turns Google's raw error text into a code and a message people can act on.
"""


def classify(text):
    """Return (code, message). Codes: invalid, quota, permission, model, network, other."""
    low = (text or "").lower()
    if any(s in low for s in ("api_key_invalid", "api key not valid", "api key expired", "invalid api key")):
        return "invalid", "Gemini API key is INVALID. Google rejected it."
    if any(s in low for s in ("resource_exhausted", "429", "quota", "billing", "depleted", "exceeded your current")):
        return "quota", "Gemini quota / balance is FINISHED (HTTP 429). Add billing or credits, or use another key."
    if "permission_denied" in low or "403" in low or "401" in low:
        return "permission", "This Gemini key is not allowed to use this model / API."
    if "not_found" in low or " 404" in low or "no longer available" in low:
        return "model", "The selected Gemini model is not available to this key. Pick another model."
    if any(s in low for s in ("nodename nor servname", "connecterror", "timed out", "timeout",
                              "name or service", "network is unreachable", "connection")):
        return "network", "Cannot reach Google. Check the internet connection, VPN or DNS."
    return "other", "Gemini error: " + (text or "").strip().replace("\n", " ")[:110]


def friendly(text):
    return classify(text)[1]


def test_key(key, model, timeout_ms=15000):
    """One tiny real call. Returns {"valid": True|False|None, "code": str, "message": str}.
    valid=None means 'could not tell' (no network)."""
    if not key:
        return {"valid": False, "code": "invalid", "message": "No Gemini API key is set."}
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout_ms))
        resp = client.models.generate_content(model=model, contents="Reply with the single word OK")
        used = getattr(getattr(resp, "usage_metadata", None), "total_token_count", 0) or 0
        return {"valid": True, "code": "ok",
                "message": f"Valid. Gemini answered with {model} (key works, balance available; used {used} tokens)."}
    except Exception as e:
        code, msg = classify(str(e))
        valid = None if code == "network" else (True if code == "model" else False)
        if code == "quota":
            msg = "Key is valid, but " + msg[0].lower() + msg[1:]
        return {"valid": valid, "code": code, "message": msg}
