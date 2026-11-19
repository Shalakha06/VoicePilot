"""
Centralized Configuration Loader with Pydantic Validation for VoicePilot.
Merges settings from config/settings.json with environment variables from .env.
Ensures secrets are never logged or exposed.
"""
import json
import logging
import os
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# Base directories
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"
SCREENSHOTS_DIR = PROJECT_ROOT / "screenshots"

# Ensure runtime directories exist
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

# Load environment variables
load_dotenv(PROJECT_ROOT / ".env", override=True)


class SystemConfig(BaseModel):
    offline_only: bool = Field(default=False)
    dry_run: bool = Field(default=False)
    dashboard_host: str = Field(default="127.0.0.1")
    dashboard_port: int = Field(default=8000)


class SpeechConfig(BaseModel):
    stt_model_size: str = Field(default="base.en")
    dictation_model_size: str = Field(default="small.en")
    stt_device: str = Field(default="cpu")
    stt_compute_type: str = Field(default="int8")
    sample_rate: int = Field(default=16000)
    mic_device_index: Optional[int] = Field(default=None)
    wakeword_model: str = Field(default="hey_jarvis")
    wakeword_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    tts_rate: int = Field(default=180, ge=50, le=350)
    tts_volume: float = Field(default=1.0, ge=0.0, le=1.0)


class LLMConfig(BaseModel):
    llm_base_url: str = Field(default="https://api.groq.com/openai/v1")
    llm_api_key: str = Field(default="")
    llm_model: str = Field(default="llama-3.3-70b-versatile")
    ollama_url: str = Field(default="http://127.0.0.1:11434")
    ollama_model: str = Field(default="qwen2.5:3b")
    vision_model: str = Field(default="llama-3.2-11b-vision-preview")
    timeout_seconds: float = Field(default=4.0, ge=1.0, le=30.0)

    def is_api_key_valid(self) -> bool:
        """Checks if a valid, non-placeholder API key is present."""
        k = self.llm_api_key.strip()
        return bool(k and "your_api_key_here" not in k and len(k) > 10)


class AppConfig(BaseModel):
    system: SystemConfig = Field(default_factory=SystemConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)


def load_config() -> AppConfig:
    """Loads and validates configuration from JSON and environment variables."""
    data = {}
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.warning(f"[Config] Could not parse settings.json: {e}. Using defaults.")

    config = AppConfig(**data)

    # Environment variable overrides
    env_base_url = os.getenv("LLM_BASE_URL")
    if env_base_url:
        config.llm.llm_base_url = env_base_url.rstrip("/")

    env_api_key = os.getenv("LLM_API_KEY")
    if env_api_key:
        config.llm.llm_api_key = env_api_key.strip()

    env_model = os.getenv("LLM_MODEL")
    if env_model:
        config.llm.llm_model = env_model.strip()

    env_ollama_url = os.getenv("OLLAMA_URL")
    if env_ollama_url:
        config.llm.ollama_url = env_ollama_url.rstrip("/")

    env_ollama_model = os.getenv("OLLAMA_MODEL")
    if env_ollama_model:
        config.llm.ollama_model = env_ollama_model.strip()

    env_vision_model = os.getenv("VISION_MODEL")
    if env_vision_model:
        config.llm.vision_model = env_vision_model.strip()

    env_wakeword_thresh = os.getenv("WAKEWORD_THRESHOLD")
    if env_wakeword_thresh:
        try:
            config.speech.wakeword_threshold = float(env_wakeword_thresh)
        except ValueError:
            pass

    return config


# Global configuration instance
_app_config: Optional[AppConfig] = None


def get_config() -> AppConfig:
    """Returns the cached singleton application configuration."""
    global _app_config
    if _app_config is None:
        _app_config = load_config()
    return _app_config
