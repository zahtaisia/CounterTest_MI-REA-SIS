"""Все настройки в одном месте. Меняются через переменные окружения (.env)."""
import os
import shlex

from pathlib import Path
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
except ImportError:
    pass

def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


class Settings:
    # --- LLM ---
    llm_provider = _env("LLM_PROVIDER", "mock")          # mock | openai | anthropic
    llm_api_key = _env("LLM_API_KEY", "")
    team_api_key = _env("TEAM_API_KEY", "")
    llm_model = _env("LLM_MODEL", "")
    llm_base_url = _env("LLM_BASE_URL", "https://api.openai.com/v1")
    # GigaChat (LLM_PROVIDER=gigachat): LLM_API_KEY = «ключ авторизации» из личного кабинета Studio
    gigachat_scope = _env("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")   # PERS | B2B | CORP
    gigachat_auth_url = _env("GIGACHAT_AUTH_URL", "https://ngw.devices.sberbank.ru:9443/api/v2/oauth")
    gigachat_base_url = _env("GIGACHAT_BASE_URL", "https://api.giga.chat/v1")
    gigachat_ca_bundle = _env("GIGACHAT_CA_BUNDLE_FILE", "")      # путь к корневому сертификату Минцифры (PEM)
    gigachat_verify_ssl = _env("GIGACHAT_VERIFY_SSL", "true").lower() not in ("0", "false", "no", "off")
    llm_timeout_s = float(_env("LLM_TIMEOUT_S", "90"))
    llm_retries = int(_env("LLM_RETRIES", "2"))
    checker_float_eps = float(_env("CHECKER_FLOAT_EPS", "1e-6"))

    # --- Песочница ---
    cpp_compiler = _env("CXX", "g++")
    cpp_flags = tuple(shlex.split(_env("CXXFLAGS", "-O2 -std=c++17")))
    run_memory_mb = int(_env("RUN_MEMORY_MB", "256"))
    max_output_bytes = int(_env("MAX_OUTPUT_BYTES", str(16_000_000)))
    compile_timeout_s = float(_env("COMPILE_TIMEOUT_S", "30"))
    reference_timeout_s = float(_env("REFERENCE_TIMEOUT_S", "10"))
    default_time_limit_s = float(_env("DEFAULT_TIME_LIMIT_S", "1.0"))
    min_time_limit_s = float(_env("MIN_TIME_LIMIT_S", "1.0"))
    tle_factor = float(_env("TLE_FACTOR", "2.0"))
    tle_grace_s = float(_env("TLE_GRACE_S", "1.0"))

    # --- Агент ---
    job_timeout_s = float(_env("JOB_TIMEOUT_S", "180"))
    stress_seconds = float(_env("STRESS_SECONDS", "30"))
    stress_max_iters = int(_env("STRESS_MAX_ITERS", "300"))
    max_hypotheses = int(_env("MAX_HYPOTHESES", "8"))
    allow_unvalidated = _env("ALLOW_UNVALIDATED", "false").lower() in ("1", "true", "yes", "on")

    # --- Сервер ---
    storage_dir = Path(_env("STORAGE_DIR", "data/countertest")).expanduser().resolve()
    max_concurrent_jobs = int(_env("MAX_CONCURRENT_JOBS", "1"))
    job_ttl_s = float(_env("JOB_TTL_S", "3600"))
    frontend_dir = _env("FRONTEND_DIR", "")


settings = Settings()
