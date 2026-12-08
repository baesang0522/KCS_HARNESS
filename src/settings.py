import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

CONFIG_PATH = Path(__file__).with_name("config.yml")


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai_compatible", "ninfer", "codex_cli"]
    reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    base_url:str = ""
    model:str

    api_key:str = "not-needed"
    temperature:float = Field(default=0.1, ge=0, le=2)
    timeout_seconds: float = Field(default=120, gt=0)
    max_tokens: int = Field(default=2048, gt=0)
    advice_max_tokens: int = Field(default=8192, gt=0)
    max_retries: int = Field(default=2, ge=0)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: Literal["external-codex", "external", "external-sj", "internal"]
    llm: LLMSettings


def load_settings() -> Settings:
    environment = os.environ.get("KCS_ENV", "").strip().lower()

    if environment not in {"external-codex", "external", "external-sj", "internal"}:
        raise ValueError(
            "KCS_ENV를 external-codex, external, external-sj 또는 internal로 지정하세요."
        )

    with CONFIG_PATH.open(mode="r", encoding="utf-8") as config_file:
        config_data = yaml.safe_load(config_file)

    if not isinstance(config_data, dict):
        raise ValueError(
            "config.yml의 최상위 값은 객체 형식이어야 합니다."
        )

    allowed_keys = {"environments"}
    unknown_keys = set(config_data) - allowed_keys
    if unknown_keys:
        raise ValueError(
            f"config.yml에 알 수 없는 설정이 있습니다: {unknown_keys}"
        )

    environments = config_data.get("environments")
    if not isinstance(environments, dict):
        raise ValueError("environments 설정이 필요합니다.")

    selected = environments.get(environment)
    if not isinstance(selected, dict):
        raise ValueError(
            f"environments.{environment} 설정이 필요합니다."
        )

    if set(selected) != {"llm"}:
        raise ValueError(
            f"environments.{environment}에는 "
            "llm만 지정해야 합니다. 저장소는 API 메모리를 사용합니다."
        )

    merged = {**selected, "environment": environment}

    # Allow secrets and deployment-specific values to be supplied as ${ENV_VAR}.
    llm = merged.get("llm")
    if isinstance(llm, dict):
        llm = dict(llm)
        api_key = llm.get("api_key")
        if isinstance(api_key, str) and api_key.startswith("${") and api_key.endswith("}"):
            env_name = api_key[2:-1]
            llm["api_key"] = os.environ.get(env_name, "")
        merged["llm"] = llm

    settings = Settings.model_validate(merged)

    if not settings.llm.model.strip():
        raise ValueError("llm.model이 비어 있습니다.")

    if (
        settings.llm.provider in {"openai_compatible", "ninfer"}
        and not settings.llm.base_url.strip()
    ):
        raise ValueError(
            f"{settings.llm.provider} 모델에는 llm.base_url이 필요합니다."
        )

    return settings
