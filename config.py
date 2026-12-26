"""应用配置：只从环境变量、.env 或 Streamlit secrets 读取敏感信息。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)


def persist_env(updates: dict[str, str]) -> None:
    """把配置写入项目根目录 .env（空字符串表示移除该项），并同步当前进程环境变量。"""
    lines: list[str] = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    pending = {key: str(value).strip() for key, value in updates.items()}
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        matched = None
        for key in pending:
            if stripped.startswith(f"{key}=") or stripped == key:
                matched = key
                break
        if matched is None:
            out.append(line)
        else:
            value = pending.pop(matched)
            if value:
                out.append(f"{matched}={value}")
    for key, value in pending.items():
        if value:
            out.append(f"{key}={value}")
    text = "\n".join(out).strip("\n")
    ENV_PATH.write_text((text + "\n") if text else "", encoding="utf-8")
    for key, value in updates.items():
        value = str(value).strip()
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)


def _setting(name: str, default: str = "") -> str:
    """优先级：进程环境变量 / .env > Streamlit secrets。"""
    value = os.getenv(name, "").strip()
    if value:
        return value
    try:
        import streamlit as st

        return str(st.secrets.get(name, default) or "").strip()
    except Exception:
        # 本地非 Streamlit 环境或未创建 secrets.toml 时静默回退
        return default


@dataclass(frozen=True)
class Settings:
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_timeout: float = 25.0
    auto_seed: bool = False
    db_path: Path = BASE_DIR / "data" / "app.db"

    @property
    def deepseek_enabled(self) -> bool:
        return bool(self.deepseek_api_key and self.deepseek_base_url and self.deepseek_model)


def _timeout() -> float:
    try:
        return min(60.0, max(8.0, float(os.getenv("AI_TIMEOUT", "25"))))
    except ValueError:
        return 25.0


def get_settings() -> Settings:
    """每次读取配置，便于测试时通过环境变量覆盖；repr 不包含密钥。"""
    return Settings(
        deepseek_api_key=_setting("DEEPSEEK_API_KEY"),
        deepseek_base_url=_setting("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
        deepseek_model=_setting("DEEPSEEK_MODEL", "deepseek-chat"),
        deepseek_timeout=_timeout(),
        auto_seed=_setting("AUTO_SEED", "false").lower() in {"1", "true", "yes", "on"},
    )
