"""Configuration for the shared backend. Keep existing local state in place."""

import json
from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
LEGACY_DIR = ROOT / "Backend" / "changfeng"


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("配置中有重复字段")
    return obj


def read_policy_json(path: Path) -> dict:
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict):
        raise ValueError("授权配置须为对象")
    return data


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHANGFENG_",
        env_file=(ROOT / ".env", LEGACY_DIR / ".env"),
        env_file_encoding="utf-8",
        hide_input_in_errors=True,
        extra="ignore",
    )

    env: Literal["dev", "prod"] = "dev"
    db_path: Path = LEGACY_DIR / "var" / "chat.sqlite3"
    retention_seconds: int | None = Field(default=None, ge=1)
    data_source: Literal["mock", "mysql", "yiban"] = "mock"
    yiban_source_config: Path = ROOT / "config/database.local.ini"
    yiban_access_file: Path = ROOT / "config/yiban.local.json"
    yiban_test_allow_plaintext: bool = False
    application_config: Path = ROOT / "config/changfeng.local.ini"
    mysql_test_tokens: dict[str, SecretStr] = Field(default_factory=dict)
    campus_actors: list[str] = Field(default_factory=list)
    auth_mode: Literal["mock", "dev_token", "campus", "yiban_test"] = "mock"
    model_policy_file: Path = LEGACY_DIR / "var" / "model_policy.json"
    mock_identity_file: Path = Path(__file__).with_name("mock_identity.json")
    login_ttl_seconds: int = Field(default=3600, ge=1, le=86400)
    dev_tokens: dict[str, SecretStr] = Field(default_factory=dict)
    demo_reply: bool = False
    intent_preview: bool = False
    intent_model_enabled: bool = False
    intent_routing_version: Literal["v1", "v2"] = "v2"
    intent_model_first: bool = False
    intent_model_timeout_seconds: float = Field(default=12, gt=0, le=45)
    reply_model_enabled: bool = False
    reply_model_timeout_seconds: float = Field(default=12, gt=0, le=45)
    text_model: str | None = None
    text_model_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    ollama_text_num_ctx: int | None = Field(default=None, ge=4096, le=262144)
    ollama_keep_alive_seconds: int = Field(default=0, ge=0, le=1800)
    academic_base_url: AnyHttpUrl | None = None
    academic_harness_token: SecretStr = SecretStr("")
    academic_counselor_map: dict[str, str] = Field(default_factory=dict)
    academic_timeout_seconds: float = Field(default=3, gt=0, le=15)
    academic_concurrency: int = Field(default=4, ge=1, le=16)
    fenghuo_scan_interval_seconds: int = Field(default=900, ge=60, le=86400)
    career_base_url: AnyHttpUrl | None = None
    career_harness_token: SecretStr = SecretStr("")
    career_counselor_map: dict[str, str] = Field(default_factory=dict)
    career_timeout_seconds: float = Field(default=4, gt=0, le=15)
    career_concurrency: int = Field(default=4, ge=1, le=16)
    record_timeout_seconds: float = Field(default=3, gt=0, le=15)
    turn_timeout_seconds: float = Field(default=30, gt=0, le=120)
    review_timeout_seconds: float = Field(default=5, gt=0, le=30)
    review_provider: Literal["rules-only", "local", "ollama", "volcengine"] = "local"
    review_ollama_base_url: AnyHttpUrl | None = None
    review_ollama_model: str = "qwen3guard:0.6b"
    review_volcengine_region: str = Field(default="", pattern=r"^(?:[a-z][a-z0-9]*(?:-[a-z0-9]+)+)?$")
    review_volcengine_app_id: str = ""
    review_volcengine_access_key: SecretStr = SecretStr("")
    review_volcengine_secret_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def review_mode(self) -> "Settings":
        if "review_provider" not in self.model_fields_set and self.env == "dev" and self.auth_mode == "mock":
            self.review_provider = "rules-only"
        self.validate_review_environment()
        return self

    def validate_review_environment(self) -> None:
        if self.review_provider == "rules-only" and (self.env != "dev" or self.auth_mode != "mock"):
            raise ValueError("rules-only 仅允许在开发环境使用 Mock 身份")
