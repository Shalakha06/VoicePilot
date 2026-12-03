"""
LLM Client bridge for VoicePilot.
Uses raw HTTP via requests for complete independence from external vendor SDKs.
Supports non-fatal offline initialization when API key is missing or invalid.
"""
import json
import logging
import os
import requests
from dotenv import load_dotenv
from agent.brain.prompts import build_system_prompt
from agent.brain.schemas import Plan

logger = logging.getLogger(__name__)

# Load environment variables from .env
load_dotenv(override=True)

BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
API_KEY = os.getenv("LLM_API_KEY", "").strip()
MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-20b").strip()


class LLMBrain:
    """Natural language planner connecting to Groq / OpenAI compatible endpoints."""

    def __init__(self):
        self.base_url = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
        self.api_key = os.getenv("LLM_API_KEY", "").strip()
        self.model = os.getenv("LLM_MODEL", "openai/gpt-oss-20b").strip()

        # Non-fatal initialization: if key is invalid/missing, start in offline mode
        if not self.api_key or "your_api_key_here" in self.api_key or len(self.api_key) < 10:
            logger.warning("[LLM] Valid LLM_API_KEY not found in .env. Initializing in OFFLINE mode.")
            self.mode = "offline"
            self.endpoint = ""
            self.headers = {}
        else:
            self.mode = "online"
            self.endpoint = f"{self.base_url}/chat/completions"
            self.headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }

    def plan(self, user_command: str, context: str = "") -> Plan:
        """
        Sends user command and conversation context to LLM and validates output schema.
        Falls back cleanly if in offline mode or if network fails.
        """
        if self.mode == "offline":
            return Plan(
                thought="System running in offline mode. VoicePilot planner is standing by.",
                steps=[],
                spoken_response="I am currently running in offline mode."
            )

        system_content = build_system_prompt(context)

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": user_command}
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"}
        }

        try:
            response = requests.post(
                self.endpoint,
                headers=self.headers,
                json=payload,
                timeout=15
            )

            logger.info(f"[LLM] Status Code: {response.status_code}")

            if response.status_code != 200:
                logger.error(f"[LLM] Server returned HTTP {response.status_code}")
                response.raise_for_status()

            raw_content = response.json()["choices"][0]["message"]["content"]
            parsed_json = json.loads(raw_content)
            validated_plan = Plan(**parsed_json)
            return validated_plan

        except requests.exceptions.RequestException as e:
            logger.error(f"[LLM] Network failure: {e}")
            raise RuntimeError(f"[LLM] Network or API failure: {str(e)}")
        except (json.JSONDecodeError, Exception) as e:
            logger.error(f"[LLM] Response parse failure: {e}")
            raise ValueError(f"[LLM] Validation failed on response: {str(e)}")
