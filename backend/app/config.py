"""Central configuration and constants for PLUTO vProctor.

All thresholds, weights, model parameters, and storage paths MUST live here
to prevent magic numbers in business logic.
"""

import os
import secrets
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_EPHEMERAL_DEV_SECRET: str = secrets.token_urlsafe(48)
_IN_CATALYST_APPSAIL: bool = bool(os.environ.get("X_ZOHO_CATALYST_LISTEN_PORT")) and not bool(
    os.environ.get("PYTEST_CURRENT_TEST")
)


class Settings(BaseSettings):
    """Application-wide settings and thresholds."""

    # Project Information
    APP_NAME: str = "PLUTO vProctor"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: Literal["local", "development", "test", "staging", "production"] = "development"
    DEBUG: bool = True

    @field_validator("ENVIRONMENT", mode="before")
    @classmethod
    def _normalize_environment(cls, value: Any) -> str:
        """Canonicalize blank/alias environment names while rejecting unknown typos."""
        if value is None:
            return "development"
        raw = str(value).strip().lower()
        if not raw or raw == "dev":
            return "development"
        if raw in {"local"}:
            return "local"
        if raw in {"prod", "production"}:
            return "production"
        if raw in {"testing", "test"}:
            return "test"
        return raw

    @field_validator("DEBUG", mode="before")
    @classmethod
    def _coerce_debug_flag(cls, value: Any) -> bool:
        """Tolerate non-boolean host env values (e.g. DEBUG=WARN from IDE/Electron shells)."""
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on", "y"}:
                return True
            if normalized in {"0", "false", "no", "off", "n", ""}:
                return False
            return False
        return False

    # Base Paths (Self-resolving for both monorepo root and isolated AppSail container)
    APP_DIR: Path = Path(__file__).resolve().parent
    BASE_DIR: Path = (
        Path(__file__).resolve().parent.parent.parent
        if (Path(__file__).resolve().parent.parent.parent / "backend").exists()
        else Path(__file__).resolve().parent.parent
    )
    DATASETS_DIR: Path = BASE_DIR / "datasets"
    DATASET_DATA_DIR: Path = DATASETS_DIR / "data"
    DATASET_DATA1_DIR: Path = DATASETS_DIR / "data1"
    STORAGE_DIR: Path = Path("/tmp/pluto_storage") if _IN_CATALYST_APPSAIL else (BASE_DIR / "storage")
    PROCESSED_DATA_DIR: Path = Path(__file__).resolve().parent / "data" / "processed"

    # Observability & Infrastructure
    LOG_LEVEL: str = "INFO"
    REDIS_URL: str = ""
    RETENTION_DAYS: int = 30
    SENTRY_DSN: str = ""  # Optional; never commit a real DSN
    METRICS_TOKEN: str = ""  # Optional bearer token for /metrics scraping (admin JWT also accepted)

    # Upload Caps, Streaming & Retention (P2 — measured from real recordings: ~10.8-11.5 MB/min standard; 1.2 Mbps cap => ~95 MB/10 min)
    MAX_VIDEO_UPLOAD_BYTES: int = 200 * 1024 * 1024       # 200 MB hard cap
    MAX_RESUME_UPLOAD_BYTES: int = 10 * 1024 * 1024       # 10 MB hard cap
    UPLOAD_CHUNK_BYTES: int = 1024 * 1024                 # 1 MB server streaming chunk
    CHUNKED_PART_SIZE_BYTES: int = 5 * 1024 * 1024        # 5 MB client upload part size
    MAX_UPLOAD_PARTS: int = 64                            # Up to 320 MB ceiling
    UPLOAD_MIN_FREE_DISK_RATIO: float = 2.0               # Refuse with 503 if free disk < 2x expected size
    RECORDING_RETENTION_DAYS: int = Field(default=30, ge=1, le=3650)

    # Durable Processing Queue & External Worker Configuration (P3)
    PROCESSING_MODE: Literal["inline", "worker"] = "worker" if _IN_CATALYST_APPSAIL else "inline"
    WORKER_CONCURRENCY: int = Field(default=1, ge=1, le=16)
    WORKER_POLL_INTERVAL_SEC: float = Field(default=2.0, gt=0.1, le=60.0)
    WORKER_HEARTBEAT_INTERVAL_SEC: int = Field(default=30, ge=5, le=300)
    WORKER_HEARTBEAT_TIMEOUT_SEC: int = Field(default=120, ge=15, le=600)
    WORKER_LOCK_TIMEOUT_SEC: int = Field(default=1200, ge=60, le=7200)
    WORKER_JOB_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    WORKER_API_TOKEN_SECRET: str = ""
    WORKER_API_TOKEN_SECRET_PREVIOUS: str = ""  # Optional secondary secret during zero-downtime key rotation
    WORKER_API_BASE_URL: str = ""
    WORKER_TOKEN_TTL_SECONDS: int = Field(default=1800, ge=60, le=7200)
    WORKER_RANGE_CHUNK_BYTES: int = 5 * 1024 * 1024       # 5 MB chunks stay safely inside AppSail's 30s HTTP timeout

    # API Server Configuration
    API_HOST: str = "127.0.0.1"
    API_PORT: int = Field(default=8000, ge=1, le=65535)
    CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    # Feature Flags & v2 Rollout Boundaries
    AUTH_ENABLED: bool = _IN_CATALYST_APPSAIL
    HOSTED_ROOMS_ENABLED: bool = _IN_CATALYST_APPSAIL
    LIVE_MEDIA_ENABLED: bool = _IN_CATALYST_APPSAIL
    MEDIA_TRANSPORT_MODE: Literal["none", "p2p", "sfu"] = "p2p"
    SFU_URL: str = ""
    SERVE_SPA: bool = _IN_CATALYST_APPSAIL
    AUTO_SEED_DB: bool = True

    # Optional Environment-Driven Admin Bootstrap (never hardcode secrets in repo)
    BOOTSTRAP_ADMIN_EMAIL: str = ""
    BOOTSTRAP_ADMIN_PASSWORD: str = ""
    BOOTSTRAP_ADMIN_NAME: str = "PLUTO Administrator"
    # Optional demo passwords used ONLY when ENVIRONMENT=local
    DEMO_ADMIN_PASSWORD: str = ""
    DEMO_CANDIDATE_PASSWORD: str = ""
    # Pluggable rate limiter backend: "memory" | "redis" | "postgres"
    RATE_LIMIT_BACKEND: Literal["memory", "redis", "postgres"] = "memory"

    # Auth, Token & Cookie Configuration
    SECRET_KEY: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1, le=1440)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1, le=90)
    AUTH_TOKEN_STORAGE: Literal["memory", "local"] = "memory"  # Rollback flag: set 'local' to restore localStorage tokens
    COOKIE_SECURE: bool = _IN_CATALYST_APPSAIL
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    REFRESH_COOKIE_NAME: str = "pluto_refresh_token"
    CSRF_COOKIE_NAME: str = "pluto_csrf_token"
    PASSWORD_RESET_EXPIRE_MINUTES: int = Field(default=30, ge=5, le=1440)
    EMAIL_VERIFY_EXPIRE_HOURS: int = Field(default=24, ge=1, le=168)
    MAX_FAILED_LOGIN_ATTEMPTS: int = Field(default=5, ge=3, le=20)
    LOCKOUT_MINUTES: int = Field(default=15, ge=1, le=240)

    # WebRTC P2P / NAT Traversal (STUN & TURN) Configuration
    STUN_SERVERS: List[str] = ["stun:stun.l.google.com:19302"]
    TURN_SERVER_URLS: List[str] = []
    TURN_USERNAME: str = ""
    TURN_CREDENTIAL: str = ""
    TURN_SHARED_SECRET: str = ""  # coturn REST API static-auth-secret for short-lived HMAC credentials
    TURN_CREDENTIAL_TTL_SECONDS: int = Field(default=3600, ge=60, le=86400)

    # Database Configuration
    DATABASE_URL: str = (
        "sqlite:////tmp/pluto.db"
        if _IN_CATALYST_APPSAIL
        else f"sqlite:///{Path(__file__).resolve().parent / 'pluto.db'}"
    )
    DB_POOL_SIZE: int = Field(default=10, ge=1, le=100)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0, le=100)
    DB_POOL_RECYCLE: int = Field(default=1800, ge=60, le=86400)
    # SQLite snapshot sync & Catalyst Data Store mirror are opt-in on PostgreSQL (off by default on PG).
    ENABLE_SQLITE_STRATUS_SYNC: bool = True
    ENABLE_DATASTORE_MIRROR: Optional[bool] = None

    @property
    def is_sqlite(self) -> bool:
        return (self.DATABASE_URL or "").strip().lower().startswith("sqlite")

    @property
    def sqlite_stratus_sync_enabled(self) -> bool:
        return self.is_sqlite and bool(self.ENABLE_SQLITE_STRATUS_SYNC)

    @property
    def datastore_mirror_enabled(self) -> bool:
        if self.ENABLE_DATASTORE_MIRROR is not None:
            return bool(self.ENABLE_DATASTORE_MIRROR)
        return self.is_sqlite

    # LLM Settings (Ollama - Local Offline Inference / Cloud OpenAI-Compatible)
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    LLM_NUM_CTX: int = 4096
    LLM_KEEP_ALIVE: str = "30s"
    LLM_TEMPERATURE: float = 0.2
    LLM_TIMEOUT_SECONDS: float = Field(default=45.0, gt=0.0, le=600.0)
    LLM_MAX_RETRIES: int = 1
    # Cloud LLM resilience, circuit breaker, and daily caps (P4 / No-Paid-Spend Pivot)
    LLM_MAX_CONCURRENCY: int = Field(default=1, ge=1, le=64)  # Free-tier Groq Qwen: 10 RPM / 100 RPD org-wide
    LLM_CLOUD_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=6)
    LLM_CB_FAILURE_THRESHOLD: int = Field(default=5, ge=1, le=50)
    LLM_CB_WINDOW_SECONDS: int = Field(default=60, ge=10, le=600)
    LLM_CB_COOLDOWN_SECONDS: int = Field(default=60, ge=5, le=600)
    FOLLOWUP_LLM_TIMEOUT_SEC: float = Field(default=3.0, gt=0.2, le=30.0)
    LLM_PROVIDER_ORDER: str = "groq"  # Comma-separated: e.g. "quickml,groq" once QuickML billing/balance confirmed
    LLM_BATCHED_MODE: bool = True  # Option B: 1 batched rubric+summary LLM call per interview
    LLM_ANSWER_MAX_CHARS: int = Field(default=1800, ge=200, le=8000)  # ~450 tokens (covers 60-120s spoken answer)
    LLM_LIVE_FOLLOWUP_ENABLED: bool = False  # Deterministic unused spoken dataset question by default (0 live LLM calls)
    GROQ_FREE_RPM_LIMIT: int = Field(default=10, ge=1, le=1000)
    GROQ_FREE_RPD_LIMIT: int = Field(default=100, ge=1, le=100000)
    GROQ_FREE_TPM_LIMIT: int = Field(default=8000, ge=100, le=10000000)
    GROQ_FREE_TPD_LIMIT: int = Field(default=200000, ge=1000, le=100000000)
    LLM_QUOTA_MAX_DEFERRALS: int = Field(default=60, ge=1, le=500)
    LLM_QUOTA_MAX_DEFERRAL_SECONDS: int = Field(default=7200, ge=60, le=86400)  # 2h ceiling -> Layer-3 fallback
    REQUIRE_LLM_READY: bool = False
    EMBEDDING_BACKEND: Literal["auto", "torch", "onnx", "tfidf"] = "auto"
    MAX_INTERVIEWS_PER_USER_PER_DAY: int = Field(default=10, ge=0, le=500)
    DAILY_INTERVIEW_CAP_ALLOWLIST: str = ""  # Comma-separated user IDs or emails exempt from daily cap

    # Cloud LLM Adapters (Zoho QuickML SDK/REST, or OpenAI-compatible Groq/Together/OpenAI)
    QUICKML_ENDPOINT: str = ""
    QUICKML_ENDPOINT_KEY: str = ""
    QUICKML_API_KEY: str = ""
    QUICKML_MODEL: str = ""
    QUICKML_AUTH_SCHEME: Literal["auto", "bearer", "zoho"] = "auto"
    LLM_API_KEY: str = ""
    LLM_ENDPOINT: str = "https://api.groq.com/openai/v1" if _IN_CATALYST_APPSAIL else ""
    LLM_MODEL: str = "qwen/qwen3.8-27b" if _IN_CATALYST_APPSAIL else "qwen2.5:3b"
    STRATUS_ENDPOINT: str = ""
    STRATUS_BUCKET: str = "pluto-storage" if _IN_CATALYST_APPSAIL else ""
    STRATUS_ACCESS_KEY: str = ""
    STRATUS_SECRET_KEY: str = ""
    STRATUS_REGION: str = "ap-south-1"
    CATALYST_MAIL_FROM: str = "sarthak.b.1204@gmail.com" if _IN_CATALYST_APPSAIL else ""
    APP_PUBLIC_URL: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""

    # Embedding Settings (CPU-only to protect 6 GB VRAM)
    EMBEDDING_MODEL_NAME: str = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_DEVICE: str = "cpu"

    # Speech-to-Text Settings (ASR)
    ASR_PROVIDER: str = "auto"  # "auto", "deepgram", "groq", "zoho_quickml", "assemblyai", "faster_whisper"
    ASR_PROVIDER_ORDER: str = "deepgram,faster_whisper"  # Ordered failover chain; groq/quickml off unless enabled
    GROQ_WHISPER_ENABLED: bool = False
    GROQ_API_KEY: str = ""
    GROQ_WHISPER_MODEL: str = "whisper-large-v3-turbo"
    DEEPGRAM_API_KEY: str = ""
    DEEPGRAM_MODEL: str = "nova-2"  # Configurable: "nova-2" or "nova-3" ($0.0043/min monolingual PAYG)
    DEEPGRAM_PRICE_PER_MIN: float = Field(default=0.0043, ge=0.0, le=1.0)
    DEEPGRAM_BUDGET_USD: float = Field(default=200.0, ge=0.0, le=100000.0)
    DEEPGRAM_WARN_PCT_1: float = Field(default=50.0, ge=1.0, le=100.0)
    DEEPGRAM_WARN_PCT_2: float = Field(default=80.0, ge=1.0, le=100.0)
    ASSEMBLYAI_API_KEY: str = ""
    # Zoho QuickML Zia Speech-to-Text (uses QML_ prefix to avoid Catalyst reserved ZOHO_/CATALYST_ env prefixes)
    QML_PROJECT_ID: str = "73453000000046001" if _IN_CATALYST_APPSAIL else ""
    QML_ORG_ID: str = "60088200944" if _IN_CATALYST_APPSAIL else ""
    QML_STT_BASE_URL: str = "https://api.catalyst.zoho.in"
    QML_STT_ACCESS_TOKEN: str = ""
    QML_OAUTH_REFRESH_TOKEN: str = ""
    QML_OAUTH_CLIENT_ID: str = ""
    QML_OAUTH_CLIENT_SECRET: str = ""
    QML_ACCOUNTS_URL: str = "https://accounts.zoho.in"
    WHISPER_MODEL_SIZE: str = "base.en"  # Optional "small.en" for higher technical accuracy
    WHISPER_DEVICE: str = "cpu"        # "cuda" or "cpu"; default CPU while LLM is loaded
    WHISPER_COMPUTE_TYPE: str = "int8"
    WHISPER_BEAM_SIZE: int = 2         # Beam size 2 improves accuracy with minimal CPU cost

    # Proctoring Video Thresholds (MediaPipe Face Mesh / Pose)
    MIN_FACE_DETECTION_CONFIDENCE: float = 0.5
    MIN_TRACKING_CONFIDENCE: float = 0.5
    GAZE_CENTER_TOLERANCE_X: float = 0.15   # Normalized eye offset horizontal
    GAZE_CENTER_TOLERANCE_Y: float = 0.12   # Normalized eye offset vertical
    HEAD_YAW_THRESHOLD_DEG: float = 25.0    # Degrees turning left/right
    HEAD_PITCH_THRESHOLD_DEG: float = 20.0  # Degrees tilting up/down
    HEAD_ROLL_THRESHOLD_DEG: float = 20.0   # Degrees tilting sideways
    MULTIPLE_FACES_PENALTY_PER_SEC: float = 2.0
    NO_FACE_PENALTY_PER_SEC: float = 1.0

    # Audio & Speech Pace Thresholds
    SPEECH_PACE_MIN_WPM: int = 90           # Words per minute lower bound
    SPEECH_PACE_MAX_WPM: int = 180          # Words per minute upper bound
    SPEECH_PAUSE_THRESHOLD_SEC: float = 3.5 # Unusually long pause threshold
    FILLER_WORD_PENALTY: float = 0.5        # Deduction per excessive filler word

    # Scoring Weights (Total 100)
    SCORING_WEIGHTS: Dict[str, float] = {
        "technical_depth": 0.35,     # Correctness & depth of answer vs dataset ground truth
        "communication": 0.25,       # Fluency, vocabulary, structure, pace
        "proctoring_integrity": 0.25,# Eye contact, posture, environment consistency
        "resume_relevance": 0.15,    # Match to claimed skills and experience
    }

    # Real Job-Market Ingestion Settings (P6)
    ADZUNA_PUBLISHING_ENABLED: bool = False
    ADZUNA_APP_ID: str = ""
    ADZUNA_APP_KEY: str = ""
    ADZUNA_BASE_URL: str = "https://api.adzuna.com/v1/api"
    ADZUNA_COUNTRY: str = "in"
    ADZUNA_DAILY_CALL_BUDGET: int = Field(default=1, ge=1, le=50000)
    ADZUNA_MAX_QUERIES_PER_RUN: int = Field(default=1, ge=1, le=100)
    ADZUNA_MIN_INTERVAL_HOURS: int = Field(default=168, ge=0, le=720)
    ADZUNA_RESULTS_PER_PAGE: int = Field(default=50, ge=1, le=50)
    JOOBLE_KEY: str = ""
    MARKET_INGEST_ENABLED: bool = True
    MARKET_INGEST_INTERVAL_HOURS: int = Field(default=168, ge=1, le=168)
    MARKET_STALE_HOURS: int = Field(default=24, ge=1, le=720)
    MARKET_POSTING_EXPIRY_DAYS: int = Field(default=30, ge=1, le=365)
    MARKET_MISSED_RUNS_LIMIT: int = Field(default=2, ge=1, le=20)
    MARKET_API_TIMEOUT_SEC: float = Field(default=10.0, gt=0.5, le=30.0)
    ROLE_MAPPER_MIN_SCORE: float = Field(default=6.0, ge=1.0, le=50.0)
    ROLE_MAPPER_MIN_MARGIN: float = Field(default=2.0, ge=0.0, le=20.0)
    ROLE_COVERAGE_MIN_QUESTIONS: int = Field(default=40, ge=1, le=1000)
    ROLE_COVERAGE_MIN_DOMAINS: int = Field(default=2, ge=1, le=10)

    # Algorithm Parameters
    BM25_K1: float = 1.5
    BM25_B: float = 0.75
    MINHASH_NUM_PERMUTATIONS: int = 128
    MINHASH_JACCARD_THRESHOLD: float = 0.80
    MMR_LAMBDA: float = 0.7                  # Relevance vs diversity trade-off

    @field_validator("STUN_SERVERS", "TURN_SERVER_URLS", mode="before")
    @classmethod
    def _parse_url_list(cls, value: Any) -> List[str]:
        """Accept either Python lists or comma-separated strings from environment variables."""
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                import json
                parsed = json.loads(raw)
                return [str(v).strip() for v in parsed if str(v).strip()]
            return [part.strip() for part in raw.split(",") if part.strip()]
        return [str(value).strip()]

    @field_validator("SCORING_WEIGHTS")
    @classmethod
    def _validate_scoring_weights(cls, value: Dict[str, float]) -> Dict[str, float]:
        """Ensure scoring weights stay non-negative and sum close to 1.0."""
        if not value or any(v < 0.0 for v in value.values()):
            raise ValueError("SCORING_WEIGHTS values must be non-negative.")
        total = sum(value.values())
        if not (0.95 <= total <= 1.05):
            raise ValueError(f"SCORING_WEIGHTS must sum to ~1.0 (got {total:.3f}).")
        return value

    def get_signing_secret(self) -> str:
        """Return configured signing secret, or ephemeral secret in non-production."""
        secret = self.SECRET_KEY.strip()
        if secret:
            return secret
        if self.ENVIRONMENT.strip().lower() == "production":
            raise RuntimeError("Unsafe production config: SECRET_KEY must be configured.")
        return _EPHEMERAL_DEV_SECRET

    def validate_runtime_safety(self) -> None:
        """Fail fast when production or staging settings enable auth/SFU without required security config."""
        env_name = self.ENVIRONMENT.strip().lower()
        if env_name not in {"production", "staging"}:
            return
        if self.AUTH_ENABLED:
            secret = self.SECRET_KEY.strip()
            lowered = secret.lower()
            weak_markers = ("change-me", "changeme", "placeholder", "default", "dev-secret", "ephemeral")
            if len(secret) < 32 or any(marker in lowered for marker in weak_markers):
                raise RuntimeError(
                    "Unsafe runtime config: SECRET_KEY must be at least 32 non-placeholder characters when AUTH_ENABLED=True."
                )
            if not self.COOKIE_SECURE:
                raise RuntimeError(
                    f"Unsafe runtime config: COOKIE_SECURE must be True in {env_name} when AUTH_ENABLED=True."
                )
        if self.HOSTED_ROOMS_ENABLED and self.MEDIA_TRANSPORT_MODE == "sfu" and not self.SFU_URL.strip():
            raise RuntimeError(
                "Unsafe runtime config: SFU_URL is required when MEDIA_TRANSPORT_MODE='sfu'."
            )

    model_config = SettingsConfigDict(env_file=".env", extra="allow")


settings = Settings()
