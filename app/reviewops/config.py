"""Runtime settings, read from environment variables."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_version: str
    prompt_version: str
    llm_backend: str      # "fake" (rule engine, default), "openrouter" (deployed), "groq" or "ollama"
    ollama_url: str
    ollama_model: str
    openrouter_api_key: str
    openrouter_model: str
    openrouter_max_calls_per_min: int   # per-process budget: bounds cost if something floods /review
    groq_api_key: str
    groq_model: str
    groq_max_calls_per_min: int   # per-process budget that protects the free-tier quota
    max_history: int


def get_settings() -> Settings:
    return Settings(
        app_version=os.getenv("APP_VERSION", "0.1.0-dev"),
        prompt_version=os.getenv("PROMPT_VERSION", "v1"),
        llm_backend=os.getenv("LLM_BACKEND", "fake").lower(),
        ollama_url=os.getenv("OLLAMA_URL", "http://localhost:11434"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2:1b"),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "openai/gpt-oss-120b"),
        openrouter_max_calls_per_min=int(os.getenv("OPENROUTER_MAX_CALLS_PER_MIN", "30")),
        groq_api_key=os.getenv("GROQ_API_KEY", ""),
        groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        groq_max_calls_per_min=int(os.getenv("GROQ_MAX_CALLS_PER_MIN", "5")),
        max_history=int(os.getenv("MAX_HISTORY", "50")),
    )
