"""Discover available Codex models, providers, and profiles from CODEX_HOME.

Supports official Codex `models_cache.json`, third-party injected `model_catalog_json`
(e.g., Magpie or custom model relays), `config.toml` defaults/providers/profiles,
`$CODEX_HOME/<name>.config.toml` v2 profiles, and optional on-demand `/models` queries.
"""

from __future__ import annotations

import json
import os
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_SECRET_KEYS = frozenset({
    "api_key",
    "bearer_token",
    "experimental_bearer_token",
    "http_headers",
    "env_http_headers",
    "token",
    "secret",
})


def resolve_codex_home(codex_home: Path | str | None = None) -> Path:
    if codex_home is not None:
        return Path(codex_home).expanduser().resolve()
    env = os.environ.get("CODEX_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            return {}
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return {}


def _read_json(path: Path) -> Any:
    try:
        if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            return None
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _extract_reasoning_levels(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    levels: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            val = item.strip()
        elif isinstance(item, dict):
            val = str(item.get("effort") or item.get("level") or item.get("name") or "").strip()
        else:
            val = ""
        if val and val not in levels:
            levels.append(val)
    return levels


def _extract_catalog_entries(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        items = payload.get("models")
        if items is None:
            items = payload.get("data")
    elif isinstance(payload, list):
        items = payload
    else:
        return []
    if not isinstance(items, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            slug = item.strip()
            entries.append({
                "slug": slug,
                "display_name": slug,
                "visibility": "list",
                "default_reasoning_level": "",
                "supported_reasoning_levels": [],
                "provider": "",
            })
        elif isinstance(item, dict):
            slug = str(item.get("slug") or item.get("id") or item.get("model") or "").strip()
            if not slug:
                continue
            display_name = str(item.get("display_name") or item.get("name") or slug).strip()
            visibility = str(item.get("visibility") or "list").strip() or "list"
            default_effort = str(
                item.get("default_reasoning_level")
                or item.get("default_reasoning_effort")
                or ""
            ).strip()
            levels = _extract_reasoning_levels(item.get("supported_reasoning_levels"))
            provider = str(item.get("provider") or item.get("owned_by") or "").strip()
            entries.append({
                "slug": slug,
                "display_name": display_name,
                "visibility": visibility,
                "default_reasoning_level": default_effort,
                "supported_reasoning_levels": levels,
                "provider": provider,
            })
    return entries


def _fetch_remote_models(
    base_url: str,
    *,
    api_key: str = "",
    extra_headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> tuple[list[dict[str, Any]], str | None]:
    url = base_url.rstrip("/")
    if not url.startswith(("http://", "https://")):
        return [], f"无效的 provider base_url: {base_url}"
    models_url = url if url.endswith("/models") else f"{url}/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            if isinstance(k, str) and isinstance(v, str):
                headers[k] = v
    req = urllib.request.Request(models_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4 * 1024 * 1024)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        return _extract_catalog_entries(payload), None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return [], f"拉取远端模型列表失败 ({models_url}): {exc}"


def _resolve_provider_token(provider_cfg: dict[str, Any], codex_home: Path) -> str:
    env_key = provider_cfg.get("env_key")
    if isinstance(env_key, str) and env_key.strip():
        val = os.environ.get(env_key.strip(), "").strip()
        if val:
            return val
    token = provider_cfg.get("experimental_bearer_token") or provider_cfg.get("bearer_token") or provider_cfg.get("api_key")
    if isinstance(token, str) and token.strip():
        return token.strip()
    auth = _read_json(codex_home / "auth.json")
    if isinstance(auth, dict):
        for key in ("OPENAI_API_KEY", "api_key"):
            val = auth.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _sanitize_provider(provider_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": provider_id,
        "name": str(cfg.get("name") or provider_id),
        "base_url": str(cfg.get("base_url") or ""),
        "wire_api": str(cfg.get("wire_api") or ""),
        "env_key": str(cfg.get("env_key") or ""),
        "requires_openai_auth": bool(cfg.get("requires_openai_auth", False)),
    }
    return out


def discover_codex_models(
    *,
    codex_home: Path | str | None = None,
    include_hidden: bool = False,
    fetch_remote: bool = False,
    provider_filter: str = "",
    config=None,
) -> dict[str, Any]:
    """Return available Codex models, providers, and profiles.

    Merges models from:
    1. `model_catalog_json` in `config.toml` (third-party injected model lists such as Magpie)
    2. `models_cache.json` in `CODEX_HOME`
    3. `config.toml` default `model`, `[profiles.*]`, and `<name>.config.toml` v2 profiles
    4. Optional live `GET {base_url}/models` when `fetch_remote=True`
    """
    home = resolve_codex_home(codex_home)
    warnings: list[str] = []
    cfg = _read_toml(home / "config.toml") if home.is_dir() else {}
    if not home.is_dir():
        warnings.append(f"未找到 CODEX_HOME 目录: {home}")

    active_model = str(cfg.get("model") or "").strip()
    active_provider = str(cfg.get("model_provider") or "").strip()
    active_effort = str(cfg.get("model_reasoning_effort") or "").strip()
    openai_base_url = str(cfg.get("openai_base_url") or "").strip()
    catalog_setting = str(cfg.get("model_catalog_json") or "").strip()

    raw_providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    providers: list[dict[str, Any]] = []
    for pid, pcfg in raw_providers.items():
        if isinstance(pid, str) and isinstance(pcfg, dict):
            providers.append(_sanitize_provider(pid, pcfg))

    profiles: list[dict[str, Any]] = []
    raw_profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    for pname, pcfg in raw_profiles.items():
        if isinstance(pname, str) and isinstance(pcfg, dict):
            profiles.append({
                "name": pname,
                "source": "config.toml",
                "model": str(pcfg.get("model") or "").strip(),
                "provider": str(pcfg.get("model_provider") or "").strip(),
                "reasoning_effort": str(pcfg.get("model_reasoning_effort") or "").strip(),
            })

    # Codex v2 profiles: $CODEX_HOME/<name>.config.toml
    if home.is_dir():
        try:
            for extra_cfg in sorted(home.glob("*.config.toml")):
                if extra_cfg.name == "config.toml":
                    continue
                pname = extra_cfg.name[: -len(".config.toml")]
                pdata = _read_toml(extra_cfg)
                if pdata:
                    profiles.append({
                        "name": pname,
                        "source": extra_cfg.name,
                        "model": str(pdata.get("model") or "").strip(),
                        "provider": str(pdata.get("model_provider") or "").strip(),
                        "reasoning_effort": str(pdata.get("model_reasoning_effort") or "").strip(),
                    })
        except OSError:
            pass

    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def _upsert(entry: dict[str, Any], source: str) -> None:
        slug = entry["slug"]
        if slug not in merged:
            order.append(slug)
            merged[slug] = {
                "slug": slug,
                "display_name": entry.get("display_name") or slug,
                "source": source,
                "sources": [source],
                "visibility": entry.get("visibility") or "list",
                "default_reasoning_level": entry.get("default_reasoning_level") or "",
                "supported_reasoning_levels": list(entry.get("supported_reasoning_levels") or []),
                "provider": entry.get("provider") or "",
                "is_default": slug == active_model,
            }
            return
        existing = merged[slug]
        if source not in existing["sources"]:
            existing["sources"].append(source)
        if existing["display_name"] == slug and entry.get("display_name") and entry["display_name"] != slug:
            existing["display_name"] = entry["display_name"]
        if entry.get("visibility") == "list" and existing["visibility"] != "list":
            existing["visibility"] = "list"
        if not existing["default_reasoning_level"] and entry.get("default_reasoning_level"):
            existing["default_reasoning_level"] = entry["default_reasoning_level"]
        for lvl in entry.get("supported_reasoning_levels") or []:
            if lvl not in existing["supported_reasoning_levels"]:
                existing["supported_reasoning_levels"].append(lvl)
        if not existing["provider"] and entry.get("provider"):
            existing["provider"] = entry["provider"]

    # 1. Third-party / custom model_catalog_json (highest priority)
    resolved_catalog_path = ""
    if catalog_setting:
        cat_path = Path(catalog_setting)
        if not cat_path.is_absolute():
            cat_path = home / cat_path
        resolved_catalog_path = str(cat_path)
        cat_data = _read_json(cat_path)
        if cat_data is None:
            warnings.append(f"无法读取 model_catalog_json: {cat_path}")
        else:
            for item in _extract_catalog_entries(cat_data):
                _upsert(item, "model_catalog_json")

    # 2. Official Codex models_cache.json
    cache_path = home / "models_cache.json"
    if cache_path.is_file():
        cache_data = _read_json(cache_path)
        if cache_data is not None:
            for item in _extract_catalog_entries(cache_data):
                _upsert(item, "models_cache")

    # 3. Configured default model and profile models
    if active_model:
        _upsert(
            {
                "slug": active_model,
                "display_name": active_model,
                "visibility": "list",
                "default_reasoning_level": active_effort,
                "supported_reasoning_levels": [active_effort] if active_effort else [],
                "provider": active_provider,
            },
            "config_default",
        )

    for prof in profiles:
        if prof["model"]:
            _upsert(
                {
                    "slug": prof["model"],
                    "display_name": prof["model"],
                    "visibility": "list",
                    "default_reasoning_level": prof["reasoning_effort"],
                    "supported_reasoning_levels": [prof["reasoning_effort"]] if prof["reasoning_effort"] else [],
                    "provider": prof["provider"],
                },
                f"profile:{prof['name']}",
            )

    # 4. Optional live remote `/models` discovery from configured providers / openai_base_url
    if fetch_remote:
        targets: list[tuple[str, str, dict[str, Any]]] = []
        if provider_filter:
            pcfg = raw_providers.get(provider_filter)
            if isinstance(pcfg, dict) and pcfg.get("base_url"):
                targets.append((provider_filter, str(pcfg["base_url"]), pcfg))
            else:
                warnings.append(f"未在 config.toml 中找到 provider '{provider_filter}' 或其 base_url")
        else:
            for pid, pcfg in raw_providers.items():
                if isinstance(pid, str) and isinstance(pcfg, dict) and pcfg.get("base_url"):
                    targets.append((pid, str(pcfg["base_url"]), pcfg))
            if not targets and openai_base_url:
                targets.append(("openai_base_url", openai_base_url, {}))

        seen_urls: set[str] = set()
        for pid, base_url, pcfg in targets:
            norm_url = base_url.rstrip("/")
            if norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)
            token = _resolve_provider_token(pcfg, home)
            extra_headers = pcfg.get("http_headers") if isinstance(pcfg.get("http_headers"), dict) else None
            remote_items, err = _fetch_remote_models(base_url, api_key=token, extra_headers=extra_headers)
            if err:
                warnings.append(err)
            for item in remote_items:
                if not item.get("provider"):
                    item["provider"] = pid
                _upsert(item, f"remote:{pid}")

    models: list[dict[str, Any]] = []
    for slug in order:
        item = merged[slug]
        if not include_hidden and item["visibility"] == "hide" and not item["is_default"]:
            continue
        models.append(item)

    result: dict[str, Any] = {
        "codex_home": str(home),
        "active_model": active_model,
        "active_provider": active_provider,
        "active_reasoning_effort": active_effort,
        "openai_base_url": openai_base_url,
        "model_catalog_json": resolved_catalog_path,
        "providers": providers,
        "profiles": profiles,
        "models": models,
        "warnings": warnings,
    }
    if config is not None:
        result["project_codex_route"] = {
            "default_model": getattr(config, "codex_default_model", ""),
            "default_provider": getattr(config, "codex_default_provider", ""),
            "reasoning_effort": getattr(config, "codex_reasoning_effort", ""),
            "exec_mode": getattr(config, "codex_exec_mode", "auto"),
            "sandbox": getattr(config, "codex_sandbox", "workspace-write"),
        }
    return result
