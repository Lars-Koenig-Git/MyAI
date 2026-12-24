"""Explicit MyDL model-egress disclosure and digest-only receipt boundary."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request as UrlRequest, urlopen
import ipaddress


AUTHORITY_PROFILE = "mydl_myai_model_egress_authority_v1"
RECEIPT_PROFILE = "mydl_myai_model_egress_receipt_v1"
_lock = threading.RLock()
_RELATIONSHIPS = {"local_model", "mydl_hosted_processing", "user_provider_account"}
_PLACEMENTS = {"local_computer", "user_controlled_host", "my_dl_hosted"}
_RETENTION = {"transient", "provider_policy"}


class ModelEgressError(RuntimeError):
    pass


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _data_dir() -> Path:
    raw = os.environ.get("ODYSSEUS_DATA_DIR")
    if not raw:
        raise ModelEgressError("stable app-data path is unavailable")
    return Path(raw).resolve()


def _authority_path() -> Path:
    return _data_dir() / "model_egress_authority.json"


def _receipt_path() -> Path:
    return _data_dir() / "model_egress_receipts.jsonl"


def _pending_runner_consent_path() -> Path:
    return _data_dir() / "model_egress_pending_runner_consent.json"


def _runner_credential_path() -> Path:
    return _data_dir() / "model_egress_runner_credential.json"


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ModelEgressError("model endpoint is invalid")
    port = parsed.port
    default = 80 if parsed.scheme == "http" else 443
    authority = parsed.hostname.lower()
    if port and port != default:
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}"


def _same_device_endpoint(url: str) -> bool:
    """Only loopback is automatic; LAN/Tailscale hosts need explicit authority."""

    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_authority(value: dict[str, Any]) -> dict[str, Any]:
    required = {
        "profile",
        "revision",
        "operation_id",
        "processing_placement",
        "provider_relationship",
        "provider_label",
        "endpoint_origin",
        "purpose",
        "retention",
        "deletion",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise ModelEgressError("model egress disclosure is invalid")
    if value["profile"] != AUTHORITY_PROFILE or value["revision"] != 1:
        raise ModelEgressError("model egress disclosure version is unsupported")
    try:
        uuid.UUID(value["operation_id"], version=4)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ModelEgressError("model egress operation is invalid") from exc
    if value["processing_placement"] not in _PLACEMENTS:
        raise ModelEgressError("model processing placement is invalid")
    if value["provider_relationship"] not in _RELATIONSHIPS:
        raise ModelEgressError("model provider relationship is invalid")
    if value["retention"] not in _RETENTION:
        raise ModelEgressError("model retention disclosure is invalid")
    for field in ("provider_label", "purpose", "deletion"):
        if not isinstance(value[field], str) or not value[field].strip() or len(value[field]) > 512:
            raise ModelEgressError("model egress text field is invalid")
    exact = dict(value)
    exact["endpoint_origin"] = _origin(value["endpoint_origin"])
    relationship = exact["provider_relationship"]
    placement = exact["processing_placement"]
    if relationship == "local_model" and placement not in {
        "local_computer",
        "user_controlled_host",
    }:
        raise ModelEgressError("local model disclosure has an invalid placement")
    if relationship == "mydl_hosted_processing" and placement != "my_dl_hosted":
        raise ModelEgressError("hosted provider disclosure has a different placement")
    if "opportunity" in exact["provider_label"].lower():
        raise ModelEgressError("Opportunity is not a model provider")
    return exact


def _load_authority() -> dict[str, Any]:
    path = _authority_path()
    try:
        metadata = path.stat()
        if metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ModelEgressError("model egress authority permissions are unsafe")
        raw = json.loads(path.read_text(encoding="utf-8"))
        authority_digest = raw.pop("authority_digest")
        exact = _validate_authority(raw)
        if authority_digest != _digest(exact):
            raise ModelEgressError("model egress authority is corrupt")
        return {**exact, "authority_digest": authority_digest}
    except ModelEgressError:
        raise
    except (OSError, KeyError, json.JSONDecodeError, TypeError) as exc:
        raise ModelEgressError("explicit model egress authority is unavailable") from exc


def _provider_display_label(provider: str) -> str:
    labels = {
        "together": "Together",
        "openai": "OpenAI",
        "anthropic": "Anthropic",
        "deepseek": "DeepSeek",
        "openrouter": "OpenRouter",
        "groq": "Groq",
        "mistral": "Mistral",
    }
    return labels.get(provider.lower(), provider.strip() or "User provider")


def authorize_model_request(
    target_url: str,
    provider: str,
    model: str,
    payload: dict[str, Any],
    *,
    purpose: str,
    workload: str,
) -> dict[str, Any]:
    """Bind one actual request immediately before its transport call."""
    request_digest = _digest(payload)
    local = _same_device_endpoint(target_url)
    if not os.environ.get("MYDL_EMBEDDED_RUNTIME"):
        return {"enforced": False, "local": local, "request_digest": request_digest}
    if local:
        authority = {
            "authority_digest": _digest(
                {
                    "profile": AUTHORITY_PROFILE,
                    "relationship": "local_model",
                    "placement": "local_computer",
                    "endpoint_origin": _origin(target_url),
                }
            ),
            "processing_placement": "local_computer",
            "provider_relationship": "local_model",
            "provider_label": "Local model on this computer",
            "endpoint_origin": _origin(target_url),
            "purpose": purpose,
            "retention": "transient",
            "deletion": "request bytes are not retained by MyDL after processing",
        }
    elif os.environ.get("MYDL_BRAIN_PLACEMENT") == "local_computer":
        # The user's own choice of provider and model (configured with their
        # own provider credential in Settings) is the privacy boundary here.
        # No additional per-request approval is layered on top of that choice.
        authority = {
            "authority_digest": _digest(
                {
                    "profile": AUTHORITY_PROFILE,
                    "relationship": "user_provider_account",
                    "placement": "local_computer",
                    "endpoint_origin": _origin(target_url),
                    "provider": provider,
                }
            ),
            "processing_placement": "local_computer",
            "provider_relationship": "user_provider_account",
            "provider_label": f"{_provider_display_label(provider)} provider account",
            "endpoint_origin": _origin(target_url),
            "purpose": purpose,
            "retention": "provider_policy",
            "deletion": "Delete through the provider account under its disclosed policy",
        }
    else:
        authority = _load_authority()
        if authority["endpoint_origin"] != _origin(target_url):
            raise ModelEgressError("model endpoint changed; renewed disclosure is required")
        if authority["provider_relationship"] == "local_model":
            raise ModelEgressError("local-model authority cannot authorize cloud egress")
        if authority["purpose"] != purpose:
            raise ModelEgressError("model purpose changed; renewed disclosure is required")
        authority = _consume_exact_runner_consent(
            authority,
            provider=provider,
            model=model,
            request_digest=request_digest,
            purpose=purpose,
        )
    receipt = {
        "profile": RECEIPT_PROFILE,
        "revision": 1,
        "receipt_id": str(uuid.uuid4()),
        "authority_digest": authority["authority_digest"],
        "processing_placement": authority["processing_placement"],
        "provider_relationship": authority["provider_relationship"],
        "provider_label": authority["provider_label"],
        "endpoint_origin": authority["endpoint_origin"],
        "purpose": purpose,
        "retention": authority["retention"],
        "deletion": authority["deletion"],
        "workload": "background" if workload == "background" else "foreground",
        "provider_protocol": provider,
        "model_digest": hashlib.sha256(model.encode("utf-8")).hexdigest(),
        "request_digest": request_digest,
        "request_bytes": len(_canonical(payload)),
        "plaintext_retained": False,
        "consequential_action_authorized": False,
        "vault_fact_authorized": False,
    }
    _append_receipt(receipt)
    return receipt


def _runner_config() -> tuple[str, str]:
    raw_url = os.environ.get("MYDL_BRAIN_RUNNER_URL", "")
    bearer = os.environ.get("MYDL_BRAIN_RUNNER_BEARER", "")
    parsed = urlsplit(raw_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port is None
        or parsed.path not in {"", "/"}
        or len(bearer) < 32
        or len(bearer) > 256
    ):
        raise ModelEgressError("canonical Brain runner consent relay is unavailable")
    return f"http://127.0.0.1:{parsed.port}", bearer


def _runner_request(method: str, path: str, value: dict[str, Any] | None = None) -> dict[str, Any]:
    base, bearer = _runner_config()
    encoded = None if value is None else _canonical(value)
    request = UrlRequest(
        base + path,
        data=encoded,
        method=method,
        headers={
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=10) as response:  # noqa: S310 - loopback enforced above
            body = response.read(1024 * 1024)
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (HTTPError, URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        raise ModelEgressError("canonical Brain runner rejected exact model consent") from exc


def _atomic_private_json(path: Path, value: dict[str, Any]) -> None:
    encoded = _canonical(value) + b"\n"
    temporary = path.with_suffix(".tmp")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with temporary.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise ModelEgressError("model consent relay state is unavailable") from exc


def _pending_runner_consent(
    authority: dict[str, Any],
    *,
    provider: str,
    model: str,
    request_digest: str,
    purpose: str,
) -> dict[str, Any]:
    status = _runner_request("GET", "/v1/status")
    readiness = _runner_request("GET", "/v1/readiness")
    processing_location = f"{readiness.get('operator', '')} ({status.get('placement', '')})"
    binding = {
        "runner_principal_id": status.get("runner_principal_id"),
        "writer_generation": status.get("writer_generation"),
        "provider": provider,
        "model": model,
        "processing_location": processing_location,
        "request_digest": request_digest,
        "purpose": purpose,
        "permitted_transformation": f"model_response_for:{purpose}",
        "durable_import": False,
        "retention": authority["retention"],
        "deletion": authority["deletion"],
    }
    path = _pending_runner_consent_path()
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        current = None
    if isinstance(current, dict) and all(current.get(key) == value for key, value in binding.items()):
        return current
    pending = {
        "operation_id": {"value": str(uuid.uuid4())},
        **binding,
        "expires_at_epoch_seconds": int(time.time()) + 300,
    }
    _atomic_private_json(path, pending)
    _runner_credential_path().unlink(missing_ok=True)
    return pending


def _consume_exact_runner_consent(
    authority: dict[str, Any],
    *,
    provider: str,
    model: str,
    request_digest: str,
    purpose: str,
) -> dict[str, Any]:
    pending = _pending_runner_consent(
        authority,
        provider=provider,
        model=model,
        request_digest=request_digest,
        purpose=purpose,
    )
    try:
        credential = json.loads(_runner_credential_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelEgressError("native exact model consent is required") from exc
    exact_fields = {
        "operation_id",
        "runner_principal_id",
        "writer_generation",
        "provider",
        "model",
        "processing_location",
        "request_digest",
        "purpose",
        "permitted_transformation",
        "durable_import",
        "retention",
        "deletion",
        "expires_at_epoch_seconds",
    }
    if not isinstance(credential, dict) or any(credential.get(field) != pending[field] for field in exact_fields):
        raise ModelEgressError("runner consent credential changed or was broadened")
    _runner_request(
        "POST",
        "/v1/consent/consume",
        {
            "credential": credential,
            "observed_at_epoch_seconds": int(time.time()),
        },
    )
    _runner_credential_path().unlink(missing_ok=True)
    _pending_runner_consent_path().unlink(missing_ok=True)
    return {
        **authority,
        "authority_digest": _digest(credential),
    }


def _append_receipt(receipt: dict[str, Any]) -> None:
    path = _receipt_path()
    encoded = _canonical(receipt) + b"\n"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(descriptor, "ab", closefd=True) as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise ModelEgressError("model egress receipt could not be committed") from exc
