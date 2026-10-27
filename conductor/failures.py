"""Failure metadata for current and legacy native mailbox reports."""
import re
import math
import time


INFRA_FAILURES = {"model_busy", "rate_limited", "transport", "configuration"}
CLASSIFIER_REVISION = "2026-10-27.1"
MANUAL_RECOVERY_FAILURES = {"upstream_request_rejected"}


def classify_failure(message: str, *, now: float | None = None) -> dict:
    text = str(message)
    lowered = text.lower()
    flattened = lowered.replace('\\"', '"')
    primary = re.search(r'(?:^|\b(?:llmerror|httperror|http))\s*:?\s*([45]\d{2})(?=[:\s]|$)', flattened)
    status = primary.group(1) if primary else None
    rejected = ("invalid_request_error" in flattened and "request illegal" in flattened
                and re.search(r'upstream_code["\s:=]+11140(?!\d)', flattened))
    if any(s in lowered for s in ("qoder_model_busy", "model_busy", "model busy", "model is busy")):
        category = "model_busy"
    elif status == "403":
        category = "upstream_request_rejected" if rejected else "upstream_denied"
    elif re.search(r'(?<!\d)429(?!\d)', lowered) or any(s in lowered for s in ("rate_limit", "call_count_limit")):
        category = "rate_limited"
    elif (re.match(r'^\s*(?:llmerror\s*:\s*)?no adapter registered for provider\s+["\'][^"\']+["\'](?:\s|$)', flattened)
          or any(s in lowered for s in ("does not support reasoning", "unsupported reasoning", "reasoningeffort", "exact provider and model", "has no configured model"))):
        category = "configuration"
    elif re.search(r'(?<!\d)(?:503|502|504)(?!\d)', lowered) or any(s in lowered for s in ("econnreset", "etimedout", "connection reset", "service unavailable")):
        category = "transport"
    elif re.search(r"(?<!\d)403(?!\d)", flattened) and rejected:
        category = "upstream_request_rejected"
    elif re.search(r"(?<!\d)403(?!\d)", flattened):
        category = "upstream_denied"
    else:
        category = "executor"
    flattened = text.replace('\\"', '"')
    match = re.search(r'retryAfterSeconds["\s:=]+(\d+)', flattened, re.I)
    result = {"failure_class": category, "classifier_revision": CLASSIFIER_REVISION,
            "retry_after": min(3600, int(match.group(1))) if match else (30 if category in {"model_busy", "rate_limited"} else 0)}
    reset = re.search(r'\breset_at["\s:=]+(\d+)', flattened, re.I)
    if category == "rate_limited" and reset:
        stamp = int(reset.group(1))
        deadline = stamp / 1000 if stamp >= 1_000_000_000_000 else stamp
        current = time.time() if now is None else now
        if deadline > current:
            result["retry_at"] = max(deadline, current + result["retry_after"])
            result["retry_after"] = math.ceil(result["retry_at"] - current)
    return result
