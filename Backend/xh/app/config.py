from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

XH_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    app_env: str = "dev"
    agent_mode: Literal["template", "llm"] = "template"
    data_file: Path = XH_DIR / "app" / "data" / "mock" / "academic.json"
    academic_excel_dir: Path = XH_DIR.parent.parent / "data" / "academic"
    academic_data_mode: Literal["auto", "mock"] = "auto"
    mock_identity_file: Path = XH_DIR.parent.parent / "data" / "mock" / "identity.json"
    var_dir: Path = XH_DIR / "var"
    academic_rules_file: Path = XH_DIR / "app" / "domain" / "academic" / "rules" / "academic_rules.json"
    profile_decay_factor: float = 0.6
    profile_max_history_terms: int = 6
    adapter_timeout_seconds: float = 3.0
    wendian_mode: str = "mock"
    fenghuo_mode: Literal["local", "mock"] = "local"  # Legacy alias for the built-in rule engine.
    fenghuo_rules_file: Path = XH_DIR / "app" / "domain" / "fenghuo_rules.json"
    fenghuo_extraction_mode: Literal["mock", "llm"] = "mock"
    fenghuo_mock_identity_file: Path = XH_DIR / "app" / "data" / "mock" / "fenghuo_identity.json"
    llm_provider: str = "deepseek"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 1
    agent_recursion_limit: int = 10
    max_suggestions: int = 3

    model_config = SettingsConfigDict(
        env_file=(XH_DIR / ".env",), env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def settings() -> Settings:
    current = Settings()
    current.var_dir.mkdir(parents=True, exist_ok=True)
    return current
