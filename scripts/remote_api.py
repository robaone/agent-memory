import http.client
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Union

from db_init import resolve_config_path

API_URL_ENV_VAR = "AGENT_MEMORY_API_URL"
API_URL_CONFIG_KEY = "api_url"
REQUEST_TIMEOUT_SECONDS = 30
_ALLOWED_API_URL_SCHEMES = {"http", "https"}


class RemoteApiError(RuntimeError):
    pass


def validate_api_url(url: str, source: str = "api_url") -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in _ALLOWED_API_URL_SCHEMES or not parsed.netloc:
        raise ValueError(f"{source} must be an http:// or https:// URL, got: '{url}'.")
    return url.rstrip("/")


def resolve_api_url(config_path: Optional[Union[str, Path]] = None) -> Optional[str]:
    env_url = os.getenv(API_URL_ENV_VAR, "").strip()
    if env_url:
        return validate_api_url(env_url, API_URL_ENV_VAR)

    resolved_config_path = resolve_config_path(config_path)
    if not resolved_config_path.exists():
        return None

    try:
        config = json.loads(resolved_config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None

    if not isinstance(config, dict):
        return None

    if API_URL_CONFIG_KEY not in config or config[API_URL_CONFIG_KEY] is None:
        return None

    configured_url = config[API_URL_CONFIG_KEY]
    if not isinstance(configured_url, str) or not configured_url.strip():
        raise ValueError(
            f"Config key '{API_URL_CONFIG_KEY}' in {resolved_config_path} must be a non-empty string."
        )
    return validate_api_url(
        configured_url.strip(),
        f"Config key '{API_URL_CONFIG_KEY}' in {resolved_config_path}",
    )


def _direct_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _error_detail(err: urllib.error.HTTPError) -> str:
    raw = err.read().decode("utf-8", errors="replace")
    try:
        detail = json.loads(raw).get("detail", raw)
    except (json.JSONDecodeError, AttributeError):
        detail = raw
    return detail if isinstance(detail, str) else json.dumps(detail)


def post_json(api_url: str, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    validated_url = validate_api_url(api_url, "api_url")
    request = urllib.request.Request(
        f"{validated_url}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with _direct_opener().open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            decoded = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = _error_detail(err)
        if 400 <= err.code < 500:
            raise ValueError(detail) from err
        raise RemoteApiError(f"{validated_url}{path} returned HTTP {err.code}: {detail}") from err
    except (
        urllib.error.URLError,
        TimeoutError,
        socket.timeout,
        http.client.HTTPException,
        OSError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ) as err:
        reason = getattr(err, "reason", err)
        raise RemoteApiError(f"Could not reach agent memory API at {validated_url}: {reason}") from err

    if not isinstance(decoded, dict):
        raise RemoteApiError(
            f"{validated_url}{path} returned unexpected JSON payload type: {type(decoded).__name__}"
        )
    return decoded


def drop_unset(body: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in body.items() if value is not None}
