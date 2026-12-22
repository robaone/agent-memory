import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Union

from db_init import resolve_config_path

API_URL_ENV_VAR = "AGENT_MEMORY_API_URL"
API_URL_CONFIG_KEY = "api_url"
REQUEST_TIMEOUT_SECONDS = 30


class RemoteApiError(RuntimeError):
    pass


def resolve_api_url(config_path: Optional[Union[str, Path]] = None) -> Optional[str]:
    env_url = os.getenv(API_URL_ENV_VAR, "").strip()
    if env_url:
        return env_url.rstrip("/")

    resolved_config_path = resolve_config_path(config_path)
    if not resolved_config_path.exists():
        return None

    try:
        config = json.loads(resolved_config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None

    if not isinstance(config, dict):
        return None

    configured_url = config.get(API_URL_CONFIG_KEY)
    if isinstance(configured_url, str) and configured_url.strip():
        return configured_url.strip().rstrip("/")
    return None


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
    request = urllib.request.Request(
        f"{api_url}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with _direct_opener().open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = _error_detail(err)
        if 400 <= err.code < 500:
            raise ValueError(detail) from err
        raise RemoteApiError(f"{api_url}{path} returned HTTP {err.code}: {detail}") from err
    except urllib.error.URLError as err:
        raise RemoteApiError(f"Could not reach agent memory API at {api_url}: {err.reason}") from err


def drop_unset(body: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in body.items() if value is not None}
