"""All runtime settings, read once from environment variables.

Every knob that changes behaviour lives here so it can be switched by
configuration (Docker env, .env file, Azure app settings) without code changes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw not in (None, "") else default


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "./data")).resolve())

    # --- Pluggable components -------------------------------------------------
    retriever: str = field(default_factory=lambda: os.getenv("RETRIEVER", "fts5"))  # fts5 | bm25
    answerer: str = field(default_factory=lambda: os.getenv("ANSWERER", "extractive"))  # extractive | llm

    # --- Support gate (decided in code, never by a model) ---------------------
    # Share of the question's key terms (IDF-weighted) a passage must contain.
    min_coverage: float = field(default_factory=lambda: _float("MIN_COVERAGE", 0.6))
    # Minimum number of distinct question terms found in the quoted sentence itself.
    min_matched_terms: int = field(default_factory=lambda: _int("MIN_MATCHED_TERMS", 2))
    max_citations: int = field(default_factory=lambda: _int("MAX_CITATIONS", 3))
    retrieve_k: int = field(default_factory=lambda: _int("RETRIEVE_K", 12))

    # --- Optional LLM answerer (OpenAI-compatible chat completions API) -------
    llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", "http://localhost:11434/v1"))
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "llama3.1"))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
    llm_timeout_s: float = field(default_factory=lambda: _float("LLM_TIMEOUT_SECONDS", 8.0))

    # --- Worker / job queue ---------------------------------------------------
    job_lease_s: float = field(default_factory=lambda: _float("JOB_LEASE_SECONDS", 30.0))
    job_max_attempts: int = field(default_factory=lambda: _int("JOB_MAX_ATTEMPTS", 3))
    worker_poll_s: float = field(default_factory=lambda: _float("WORKER_POLL_SECONDS", 0.5))

    # --- Uploads --------------------------------------------------------------
    seed_samples: bool = field(default_factory=lambda: _bool("SEED_SAMPLES", False))
    max_upload_mb: int = field(default_factory=lambda: _int("MAX_UPLOAD_MB", 25))

    # --- Basic login ----------------------------------------------------------
    auth_enabled: bool = field(default_factory=lambda: _bool("AUTH_ENABLED", True))
    auth_username: str = field(default_factory=lambda: os.getenv("AUTH_USERNAME", "admin"))
    auth_password: str = field(default_factory=lambda: os.getenv("AUTH_PASSWORD", "admin"))
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", "dev-only-change-me"))
    session_hours: int = field(default_factory=lambda: _int("SESSION_HOURS", 12))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "docqa.sqlite3"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"


def get_settings() -> Settings:
    """Fresh read each call so tests can tweak os.environ."""
    return Settings()
