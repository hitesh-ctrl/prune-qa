"""Receipt extraction and Ed25519 offline signature verification."""

from __future__ import annotations

import base64
import copy
import json
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from prune.verify import ReceiptVerificationError, verify_receipt


@dataclass(frozen=True)
class ReceiptVerificationResult:
    valid: bool
    reason: str
    signature_field: str | None = None


def extract_receipt(body: dict[str, Any]) -> dict[str, Any] | None:
    """Extract the Prune receipt object from a response JSON payload."""
    if not isinstance(body, dict):
        return None
    meta = body.get("prune_metadata")
    if isinstance(meta, dict):
        if isinstance(meta.get("receipt"), dict):
            return meta["receipt"]
        return meta
    if isinstance(body.get("receipt"), dict):
        return body["receipt"]
    return None


def load_ed25519_public_key(pem_text: str) -> Ed25519PublicKey:
    """Load an Ed25519 public key from PEM text returned by /v1/public-key.pem."""
    key = load_pem_public_key(pem_text.encode("utf-8"))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError(f"Expected Ed25519 public key, got {type(key).__name__}")
    return key


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Deterministic RFC-style canonical JSON serialization (sorted keys, no spaces)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _decode_signature(sig_value: str) -> bytes:
    """Decode base64, base64url, or hex-encoded Ed25519 signature bytes."""
    cleaned = sig_value.strip()
    if len(cleaned) == 128 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return bytes.fromhex(cleaned)
    padded = cleaned + "=" * (-len(cleaned) % 4)
    try:
        return base64.urlsafe_b64decode(padded)
    except Exception:
        return base64.b64decode(padded)


def verify_receipt_offline(
    receipt: dict[str, Any],
    public_key_pem: str,
) -> ReceiptVerificationResult:
    """Verify a signed Prune receipt offline using the Ed25519 public key PEM.

    Live receipts carry ``receipt_signature`` and sign only some of their fields, so Prune's own SDK checks those.

    Also handles two generic envelope styles:
    1. ``{"payload": {...}, "signature": "..."}`` (detached payload)
    2. Flat receipt dict with ``signature`` / ``ed25519_signature`` removed before canonicalizing.
    """
    if not isinstance(receipt, dict):
        return ReceiptVerificationResult(False, "receipt is not a JSON object")

    if isinstance(receipt.get("receipt_signature"), str) and receipt["receipt_signature"].strip():
        try:
            key = load_ed25519_public_key(public_key_pem)
            verify_receipt(receipt, public_key_bytes=key.public_bytes_raw())
        except (ReceiptVerificationError, ValueError) as exc:
            return ReceiptVerificationResult(False, f"signature verification failed: {exc}", "receipt_signature")
        return ReceiptVerificationResult(True, "signature verified offline", "receipt_signature")

    sig_field = None
    for candidate in ("signature", "ed25519_signature", "sig"):
        if isinstance(receipt.get(candidate), str) and receipt[candidate].strip():
            sig_field = candidate
            break
    if sig_field is None:
        return ReceiptVerificationResult(False, "receipt has no signature field")

    try:
        pub = load_ed25519_public_key(public_key_pem)
        sig_bytes = _decode_signature(receipt[sig_field])
    except Exception as exc:
        return ReceiptVerificationResult(False, f"failed to decode key or signature: {exc}", sig_field)

    # Candidate message representations: detached payload, or flat dict minus signature metadata.
    candidates: list[bytes] = []
    if isinstance(receipt.get("payload"), dict):
        candidates.append(canonical_json_bytes(receipt["payload"]))
    elif isinstance(receipt.get("payload"), str):
        candidates.append(receipt["payload"].encode("utf-8"))

    stripped = {
        k: v
        for k, v in receipt.items()
        if k not in ("signature", "ed25519_signature", "sig", "signature_algorithm", "key_id")
    }
    candidates.append(canonical_json_bytes(stripped))

    stripped_only_sig = {k: v for k, v in receipt.items() if k != sig_field}
    candidates.append(canonical_json_bytes(stripped_only_sig))

    for msg in candidates:
        try:
            pub.verify(sig_bytes, msg)
            return ReceiptVerificationResult(True, "signature verified offline", sig_field)
        except InvalidSignature:
            continue

    return ReceiptVerificationResult(False, "Ed25519 signature verification failed", sig_field)


def tamper_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a receipt with one signed field mutated to test tamper detection."""
    mutated = copy.deepcopy(receipt)
    target = mutated["payload"] if isinstance(mutated.get("payload"), dict) else mutated
    for numeric_key in ("cost_with_prune_usd", "cost_usd", "total_tokens", "input_tokens", "prompt_tokens", "output_tokens"):
        if isinstance(target.get(numeric_key), (int, float)):
            target[numeric_key] = target[numeric_key] + 1
            return mutated
    for str_key in ("model", "provider", "request_id", "run_id"):
        if isinstance(target.get(str_key), str):
            target[str_key] = target[str_key] + "-tampered"
            return mutated
    target["_tampered"] = True
    return mutated
