import os
import re
import time
from pathlib import Path
from typing import Any, TypedDict, cast

import yaml
from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT: Path = Path(__file__).parent.parent
CONFIG_PATH: Path = PROJECT_ROOT / "config.yaml"
ENV_PATH: Path = PROJECT_ROOT / ".env"
SYSTEM_PROMPT_PATH: Path = PROJECT_ROOT / ".system_prompt"
PERSONAS_DIR: Path = PROJECT_ROOT / "personas"
CONFIG_STAT_TTL_SECONDS: float = 5.0
_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ProviderApiConfig(TypedDict):
    """Resolved connection settings for an OpenAI-compatible provider."""
    key: str
    base_url: str
    account_id: str


class ModelConfig(TypedDict, total=False):
    """The model metadata consumed by provider selection and the UI."""
    id: str
    api_id: str
    name: str
    icon: str
    tier: str
    description: str
    reasoning: str
    stats: dict[str, int]
    context_window_tokens: int


ConfigData = dict[str, Any]

_config_cache: ConfigData = {}
_config_mtime: float = 0.0
_config_checked: float = 0.0
_yaml_nim_key: str = ""   # YAML fallback key
# _yaml_ollama_key: str = ""  # Legacy: Ollama Cloud disabled (no longer free)
_yaml_cloudflare_key: str = ""
# model_id -> (provider, model_entry) for O(1) lookups
_model_index: dict[str, tuple[str, ModelConfig]] = {}

PROVIDERS: tuple[str, ...] = ("nim", "cloudflare")  # Legacy: "ollama" disabled
ENV_KEY_BY_PROVIDER: dict[str, str] = {
    "nim": "NVIDIA_API_KEY",
    # "ollama": "OLLAMA_API_KEY",  # Legacy: Ollama Cloud disabled
    "cloudflare": "CLOUDFLARE_API_KEY",
}


def resolve_api_model(model_id: str | None) -> str:
    """Strip any `::Display Name` UI suffix to return the upstream provider model ID."""
    if not model_id:
        return ""
    return str(model_id).split("::", 1)[0]


def _normalize_model_list(raw_list: Any) -> list[ModelConfig]:
    """Disambiguate duplicate model IDs within a list via `<api_id>::<name>`."""
    if not isinstance(raw_list, list):
        return []
    counts: dict[str, int] = {}
    for item in raw_list:
        if isinstance(item, dict) and item.get("id"):
            base_id = resolve_api_model(str(item["id"]))
            counts[base_id] = counts.get(base_id, 0) + 1
    normalized: list[ModelConfig] = []
    seen_keys: set[str] = set()
    for idx_num, item in enumerate(raw_list):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        base_id = resolve_api_model(str(item["id"]))
        entry: ModelConfig = cast(ModelConfig, dict(item))
        entry["api_id"] = base_id
        if counts.get(base_id, 0) > 1:
            suffix = str(item.get("name") or idx_num).strip()
            ui_id = f"{base_id}::{suffix}"
            if ui_id in seen_keys:
                ui_id = f"{ui_id}#{idx_num}"
            entry["id"] = ui_id
        else:
            entry["id"] = base_id
        seen_keys.add(entry["id"])
        normalized.append(entry)
    return normalized


def load_config() -> ConfigData:
    """Return cached config.yaml, re-reading only when the file's mtime changes."""
    global _config_cache, _config_mtime, _config_checked, _yaml_nim_key, _yaml_cloudflare_key, _model_index
    now = time.monotonic()
    if now - _config_checked >= CONFIG_STAT_TTL_SECONDS:
        _config_checked = now
        mtime = CONFIG_PATH.stat().st_mtime
        if mtime != _config_mtime:
            with CONFIG_PATH.open(encoding="utf-8") as config_file:
                loaded_config = yaml.safe_load(config_file)
            if not isinstance(loaded_config, dict):
                raise ValueError("config.yaml must contain a top-level mapping.")
            mcp_config = loaded_config.get("mcp")
            if isinstance(mcp_config, dict) and isinstance(mcp_config.get("user_email"), str):
                mcp_config["user_email"] = _ENV_REF_RE.sub(
                    lambda match: os.environ.get(match.group(1), ""),
                    mcp_config["user_email"],
                )
            _config_cache = loaded_config
            _config_mtime = mtime
            _yaml_nim_key = _config_cache.get("api_nim", {}).get("key", "")
            # _yaml_ollama_key = _config_cache.get("api_ollama", {}).get("key", "")
            _yaml_cloudflare_key = _config_cache.get("api_cloudflare", {}).get("key", "")
            _config_cache["models_production"] = _normalize_model_list(_config_cache.get("models_production", []))
            for provider in PROVIDERS:
                _config_cache[f"models_{provider}"] = _normalize_model_list(_config_cache.get(f"models_{provider}", []))
            # Rebuild the model index on config reload.
            idx: dict[str, tuple[str, ModelConfig]] = {}
            if bool(_config_cache.get("defaults", {}).get("production", False)):
                for model_entry in _config_cache.get("models_production", []):
                    mid = model_entry.get("id")
                    if mid:
                        idx[mid] = ("nim", model_entry)
                        api_id = model_entry.get("api_id") or resolve_api_model(mid)
                        if api_id and api_id not in idx:
                            idx[api_id] = ("nim", model_entry)
            else:
                for provider in PROVIDERS:
                    for model_entry in _config_cache.get(f"models_{provider}", []):
                        mid = model_entry.get("id")
                        if mid:
                            idx[mid] = (provider, model_entry)
                            api_id = model_entry.get("api_id") or resolve_api_model(mid)
                            if api_id and api_id not in idx:
                                idx[api_id] = (provider, model_entry)
            _model_index = idx
        if SYSTEM_PROMPT_PATH.exists():
            _config_cache.setdefault("defaults", {})["system_prompt"] = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    # Env keys override YAML keys; fall back to YAML if env is unset.
    env_nim = os.environ.get("NVIDIA_API_KEY", "")
    _config_cache.setdefault("api_nim", {})["key"] = env_nim or _yaml_nim_key
    # Legacy: Ollama Cloud disabled
    # env_ollama = os.environ.get("OLLAMA_API_KEY", "")
    # _config_cache.setdefault("api_ollama", {})["key"] = env_ollama or _yaml_ollama_key
    env_cloudflare = os.environ.get("CLOUDFLARE_API_KEY", "")
    _config_cache.setdefault("api_cloudflare", {})["key"] = env_cloudflare or _yaml_cloudflare_key
    env_cf_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    _config_cache.setdefault("api_cloudflare", {})["account_id"] = env_cf_account
    return _config_cache


def provider_api(provider: str) -> ProviderApiConfig:
    """Return resolved credentials and endpoint settings for a provider."""
    cfg = load_config()
    section = cfg.get(f"api_{provider}", {})
    key = section.get("key", "")
    base_url = section.get("base_url", "")
    account_id = section.get("account_id", "")
    
    if provider == "nim":
        env_url = os.environ.get("NVIDIA_BASE_URL")
        if env_url:
            base_url = env_url
    # Legacy: Ollama Cloud disabled
    # elif provider == "ollama":
    #     env_url = os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_HOST")
    #     if env_url:
    #         base_url = env_url
    #         if not base_url.endswith("/v1") and not base_url.endswith("/v1/"):
    #             base_url = base_url.rstrip("/") + "/v1"
    elif provider == "cloudflare":
        env_url = os.environ.get("CLOUDFLARE_BASE_URL")
        env_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
        if env_account:
            account_id = env_account
        if env_url:
            base_url = env_url
        elif account_id:
            base_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
                
    return {"key": key, "base_url": base_url, "account_id": account_id}


def provider_models(provider: str) -> list[ModelConfig]:
    """Return the model list for the given provider."""
    cfg = load_config()
    if bool(cfg.get("defaults", {}).get("production", False)):
        if provider != "nim":
            return []
        prod = cfg.get("models_production", [])
        return list(cast(list[ModelConfig], prod)) if isinstance(prod, list) else []
    models = cfg.get(f"models_{provider}", [])
    return list(cast(list[ModelConfig], models)) if isinstance(models, list) else []


def is_production(cfg: ConfigData | None = None) -> bool:
    """Return True when production mode is enabled in defaults."""
    data = cfg if cfg is not None else load_config()
    return bool(data.get("defaults", {}).get("production", False))


def production_model_ids(cfg: ConfigData | None = None) -> list[str]:
    """Return ordered distinct upstream API model IDs from models_production."""
    data = cfg if cfg is not None else load_config()
    prod = data.get("models_production", [])
    if not isinstance(prod, list):
        return []
    seen: set[str] = set()
    distinct: list[str] = []
    for m in prod:
        if not isinstance(m, dict):
            continue
        mid = resolve_api_model(m.get("api_id") or m.get("id"))
        if mid and mid not in seen:
            seen.add(mid)
            distinct.append(mid)
    return distinct


def provider_default_model(provider: str) -> str:
    """Return the default model ID for the given provider."""
    cfg = load_config()
    models = provider_models(provider)
    defaults = cfg.get("default_model", {})
    raw_default = defaults.get(provider) if isinstance(defaults, dict) else None
    if raw_default and models:
        for m in models:
            if m.get("id") == raw_default or m.get("api_id") == raw_default:
                return m["id"]
    if raw_default:
        return str(raw_default)
    return (models[0]["id"] if models else "")


def provider_for_model(model_id: str) -> str:
    """Determine which provider a model belongs to. Falls back to 'nim'."""
    load_config()  # ensure index is fresh
    entry = _model_index.get(model_id) or _model_index.get(resolve_api_model(model_id))
    return entry[0] if entry else "nim"


def provider_model_info(model_id: str) -> ModelConfig | None:
    """Return the model entry from config.yaml for the given model id."""
    load_config()  # ensure index is fresh
    entry = _model_index.get(model_id) or _model_index.get(resolve_api_model(model_id))
    return entry[1] if entry else None


def set_env_var(env_var: str, value: str) -> None:
    """Write a specific environment variable to .env and update os.environ in-process."""
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    lines = [l for l in lines if not l.startswith(f"{env_var}=")]
    if value:
        lines.append(f"{env_var}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if value:
        os.environ[env_var] = value
    else:
        os.environ.pop(env_var, None)


def set_env_key(provider: str, key: str) -> None:
    """Write the API key for *provider* to .env and update os.environ in-process."""
    env_var = ENV_KEY_BY_PROVIDER.get(provider)
    if not env_var:
        return
    set_env_var(env_var, key)


def replace_scalar(content: str, section: str, key: str, value: str) -> str:
    """Replace a `key: value` scalar inside a specific top-level section in raw YAML, preserving layout."""
    pattern = rf'(^{section}:\s*\n(?:\s+.*\n)*?^\s+{re.escape(key)}\s*:\s*).*$'
    return re.sub(
        pattern,
        lambda m: m.group(1) + value,
        content,
        flags=re.MULTILINE,
    )


_sys_prompt_cache: str = ""
_sys_prompt_mtime: float = 0.0
_sys_prompt_checked: float = 0.0


def get_common_system_prompt() -> str:
    """Return the base system prompt from the root directory (stat-cached)."""
    global _sys_prompt_cache, _sys_prompt_mtime, _sys_prompt_checked
    path = SYSTEM_PROMPT_PATH
    now = time.monotonic()
    if now - _sys_prompt_checked >= CONFIG_STAT_TTL_SECONDS:
        _sys_prompt_checked = now
        try:
            if path.is_file():
                mtime = path.stat().st_mtime
                if mtime != _sys_prompt_mtime:
                    _sys_prompt_mtime = mtime
                    _sys_prompt_cache = path.read_text(encoding="utf-8").strip()
            else:
                _sys_prompt_cache = ""
        except Exception:
            pass
    return _sys_prompt_cache


_personas_cache: dict[str, str] = {}
_personas_mtime: float = 0.0
_personas_checked: float = 0.0
def get_personas() -> dict[str, str]:
    """Scan the personas directory for .txt files and return a dict of persona -> prompt (stat-cached)."""
    global _personas_cache, _personas_mtime, _personas_checked
    now = time.monotonic()
    if now - _personas_checked >= CONFIG_STAT_TTL_SECONDS:
        _personas_checked = now
        try:
            if PERSONAS_DIR.is_dir():
                # Use the directory's own mtime as the change signal.
                mtime = PERSONAS_DIR.stat().st_mtime
                if mtime != _personas_mtime:
                    _personas_mtime = mtime
                    personas: dict[str, str] = {}
                    for path in PERSONAS_DIR.glob("*.txt"):
                        if not path.is_file():
                            continue
                        try:
                            personas[path.stem] = path.read_text(encoding="utf-8").strip()
                        except Exception:
                            pass
                    _personas_cache = personas
        except Exception:
            pass
    return _personas_cache
