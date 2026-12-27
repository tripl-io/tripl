from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode

from tripl.alerting_validation import validate_sender_address

_HTTP_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


def validate_http_token(value: str) -> str:
    if not _HTTP_TOKEN.fullmatch(value):
        raise ValueError("must be a valid HTTP token")
    return value


def validate_csp(value: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Content Security Policy must not contain control characters")
    return value


_IMAGE_MIME = re.compile(r"^image/[a-z0-9][a-z0-9.+-]*$")


def refused_photo_mime(items: list[str]) -> list[str]:
    """Return allow-list entries that are not raster image MIME types.

    Uploads are served from the app's own origin with their stored MIME type, so
    non-image types and SVG or XML images (which can run script) are refused.
    Entries are compared stripped and lowercased.
    """
    refused: list[str] = []
    for item in items:
        normalized = item.strip().lower()
        if not normalized:
            continue
        if (
            not _IMAGE_MIME.fullmatch(normalized)
            or "svg" in normalized
            or normalized.endswith("+xml")
        ):
            refused.append(normalized)
    return refused


def validate_photo_mime_list(value: str) -> str:
    refused = refused_photo_mime(value.split(","))
    if refused:
        msg = (
            "photo_allowed_mime accepts raster image types only (no SVG, HTML or "
            f"non-image types); refused: {', '.join(refused)}"
        )
        raise ValueError(msg)
    return value


# Credential fragments shipped in the dev-default connection URLs. If any of
# these survive into a non-debug deploy, the operator forgot to set real
# secrets — refuse to start. See the `*_url` defaults below.
_DEV_CREDENTIAL_MARKERS = ("tripl:tripl", "guest:guest")

# Self-service registration modes for ``Settings.registration_mode``.
# "open": anyone may register. Self-hosted joins the default org as member
# (sees member roster, can create projects, sees no existing projects unless
# added or default_project_role is raised). Hosted creates an org per sign-up.
# "disabled": POST /auth/register returns 403 except first-owner bootstrap.
REGISTRATION_OPEN = "open"
REGISTRATION_DISABLED = "disabled"
REGISTRATION_MODES = (REGISTRATION_OPEN, REGISTRATION_DISABLED)

# Env-only tenancy mode (never editable via app_settings).
# "self_hosted": one team in the default organization. Its first account is a platform admin.
# A URL that names no organization uses the default one.
# "hosted": multi-tenant. Owning an organization never makes a platform admin: the flag comes
# from a verified PLATFORM_ADMIN_EMAILS address, ``tripl-admin`` or another platform admin.
# A URL that names no organization uses the user's only active one, or is refused.
DeploymentMode = Literal["self_hosted", "hosted"]
DEPLOYMENT_SELF_HOSTED: DeploymentMode = "self_hosted"
DEPLOYMENT_HOSTED: DeploymentMode = "hosted"
# Env-only fallback for orgs without own AI/SMTP/embeddings config: "all" uses
# operator settings; "none" disables those features for those orgs.
OrgSettingsOperatorFallback = Literal["all", "none"]

# SMTP transport security modes (distinct protocols):
# "none": plaintext (safe only for localhost or a trusted network).
# "starttls": plaintext greeting then STARTTLS upgrade (port 587).
# "implicit_tls": TLS wraps the socket before the greeting (port 465).
# Do not use "none" or "starttls" on an implicit-TLS port: the client waits for a
# plaintext greeting that never comes and blocks until its timeout.
SMTP_SECURITY_NONE = "none"
SMTP_SECURITY_STARTTLS = "starttls"
SMTP_SECURITY_IMPLICIT_TLS = "implicit_tls"
SMTP_SECURITY_MODES = (
    SMTP_SECURITY_NONE,
    SMTP_SECURITY_STARTTLS,
    SMTP_SECURITY_IMPLICIT_TLS,
)


def encryption_key_problem(key: str) -> str | None:
    """Return the problem message if ``key`` is empty or not a valid Fernet key, else ``None``."""
    if not key:
        return (
            "ENCRYPTION_KEY is empty: data-source and alert-destination secrets "
            "would be stored as plaintext. Generate one with "
            "`python -c 'from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())'`."
        )
    from cryptography.fernet import Fernet

    try:
        Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        return f"ENCRYPTION_KEY is not a valid Fernet key: {exc}"
    return None


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://tripl:tripl@localhost:5432/tripl"
    sync_database_url: str = "postgresql+psycopg://tripl:tripl@localhost:5432/tripl"
    # Empty string disables caching — every read falls through to DB.
    redis_url: str = ""
    # Background worker supervisor settings (PostgreSQL-backed queue).
    worker_concurrency: int = 4
    worker_fast_reserved: int = 1
    worker_max_warehouse_per_org: int = 2
    worker_db_pool_size: int = 2
    worker_db_max_overflow: int = 2
    worker_paused: bool = False
    encryption_key: str = ""  # Fernet key for encrypting data source secrets
    # Application secret used to key HMAC over session tokens (see
    # auth_utils.hash_session_token). Required in production; rotating it
    # invalidates all existing sessions (users re-login once).
    secret_key: str = ""
    app_base_url: str = ""
    session_cookie_name: str = "tripl_session"
    session_ttl_hours: int = 24 * 7
    session_cookie_secure: bool = False
    debug: bool = False

    # CORS. Comma-separated explicit origin list. Empty means: derive from
    # app_base_url in production, or permissive ("*") in debug.
    cors_allow_origins: str = ""

    # Security headers and HSTS.
    security_headers_enabled: bool = True
    # HSTS is opt-in; only safe behind HTTPS with secure cookies.
    hsts_enabled: bool = False
    hsts_max_age_seconds: int = 31_536_000  # 1 year
    # Optional Content-Security-Policy. Empty omits the header unless
    # serve_frontend is true, in which case SecurityHeadersMiddleware applies a
    # default SPA policy. Control characters are rejected.
    content_security_policy: str = ""

    # Frontend serving. When serve_frontend is true the API also serves the built
    # SPA from frontend_dist_dir via app.frontend() (FastAPI 0.138+; API path
    # operations are checked first, SPA files are the low-priority fallback), so
    # production can run a single container instead of api + a separate static
    # tier. Off by default: in development the Vite dev server serves the SPA with
    # HMR and proxies /api to the backend.
    serve_frontend: bool = False
    frontend_dist_dir: str = ""

    # Rate limiting for auth endpoints. Counts are per (ip, route).
    # 0 disables rate limiting on that route. The token buckets live in Redis
    # when redis_url is set (one quota across workers), in memory per worker
    # otherwise.
    rate_limit_enabled: bool = True
    rate_limit_login_per_minute: int = 5
    rate_limit_register_per_hour: int = 3
    # Signing in through a provider (instance Google / OIDC sign-in, and an
    # extension's own provider sign-in): ``/start`` and ``/callback`` share one
    # bucket. Generous because the round trip is two requests and a crowd behind
    # one NAT (conference Wi-Fi, an office) signs in at once; the provider does
    # the credential check, so this only caps automated churn. Env-only (not an
    # admin-UI setting), read once at startup.
    rate_limit_sso_per_minute: int = 100
    # Event attachment uploads, per signed-in USER (not per IP, so colleagues
    # behind one NAT never share a quota). Six full events' worth of
    # screenshots an hour (MAX_ATTACHMENTS_PER_EVENT is 50), so dropping a
    # folder of images is never refused; a script looping on the upload route
    # is. 0 disables. Env-only (not an admin-UI setting), read once at startup.
    rate_limit_photo_upload_per_hour: int = Field(default=300, ge=0)
    # Trust proxy headers for rate-limit IP bucketing (rate_limit_client_ip_header,
    # then X-Real-IP, then rightmost X-Forwarded-For). Default false uses the
    # direct socket peer. Enable only when a trusted proxy overwrites those
    # headers: on a directly exposed API, callers can spoof headers to bypass
    # rate limits.
    rate_limit_trust_forwarded_for: bool = False
    # Single-value proxy IP header (e.g. "CF-Connecting-IP"), checked first when
    # rate_limit_trust_forwarded_for is true and ignored when false. Uses the
    # last comma-separated value. Env-only: set only when every request passes
    # through a proxy that overwrites it, or direct clients can forge it.
    rate_limit_client_ip_header: str = ""

    # Self-service registration ("open" or "disabled"). "open" lets anyone sign up and
    # (self-hosted) read the default organization's member names and emails. Close it on
    # public instances with REGISTRATION_MODE or in Settings, Platform, Security & access.
    # Owner invitations still work while it is disabled, and they need no SMTP.
    registration_mode: str = REGISTRATION_OPEN

    # Organizations. See the comment on DeploymentMode above. DEPLOYMENT_MODE
    # and PLATFORM_ADMIN_EMAILS are also read by the organization migration to
    # decide who becomes a platform admin: every instance owner when
    # self-hosted, only these addresses when hosted. PLATFORM_ADMIN_EMAILS is
    # comma-separated.
    deployment_mode: DeploymentMode = DEPLOYMENT_SELF_HOSTED
    # Every request the server makes on a URL or host someone configured
    # (warehouses, webhooks, identity providers, AI and embedding endpoints)
    # must reach a public address, resolved once and pinned. Off by default: a
    # self-hosted operator may point at an internal warehouse on purpose. A
    # hosted instance has it on whatever this says (``public_hosts_only``).
    outbound_public_hosts_only: bool = False
    platform_admin_emails: Annotated[list[str], NoDecode] = Field(default_factory=list)
    org_settings_operator_fallback: OrgSettingsOperatorFallback = "all"

    # Event photo uploads. Backend can be "local" (filesystem) or "gcs"
    # (Google Cloud Storage). Local files are served through an authenticated
    # API endpoint; GCS uses time-limited signed URLs unless gcs_photo_public
    # is true.
    photo_storage_backend: str = "local"
    photo_local_dir: str = "./var/photos"
    photo_max_size_mb: int = 10
    # The most attachment bytes one organization may hold, summed over its
    # stored photos (a blob shared by branch twins counts once). The per-file
    # and per-event caps alone let one editor script uploads until the shared
    # volume or bucket is full. 0 means unlimited. Env-only (not an admin-UI or
    # organization setting).
    photo_org_quota_mb: int = Field(default=5120, ge=0)
    max_request_body_mb: int = Field(default=2, ge=1, le=100)
    # Daily retention of operational history. Active scans are never pruned.
    scan_job_retention_days: int = Field(default=90, ge=1)
    distribution_drift_retention_days: int = Field(default=90, ge=1)
    distribution_drift_minor_retention_days: int = Field(default=30, ge=1)
    # Scan previews and dry runs (scan_preview_jobs, scan_dry_run_jobs): an
    # answer the scan form polls for once, so a week is generous.
    scan_preview_retention_days: int = Field(default=7, ge=1)
    # Uploaded tripl check runs (check_runs): every run but the latest
    # default-branch run of each repository, which "used in code" shows.
    check_run_retention_days: int = Field(default=90, ge=1)
    # Raster image types only (validate_photo_mime_list): uploads are served
    # from the app's own origin, so a scriptable type would run there.
    photo_allowed_mime: str = "image/jpeg,image/png,image/gif,image/webp"
    gcs_photo_bucket: str = ""
    # Path to a service-account JSON. Empty falls back to Application Default
    # Credentials (e.g. GOOGLE_APPLICATION_CREDENTIALS or workload identity).
    gcs_photo_credentials_path: str = ""
    gcs_photo_public: bool = False
    gcs_photo_signed_url_ttl_seconds: int = 3600
    # Daily sweep of photo blobs no event_photos row references. A blob younger
    # than this is left alone, because an upload writes its blob before the row
    # commits. The age is the blob's write time, not its last
    # reference, so it does not cover a branch creation copying an OLD key in a
    # transaction the sweep cannot see while the last committed row holding that
    # key is deleted: that narrow window can still lose the blob.
    photo_orphan_sweep_grace_hours: int = Field(default=24, ge=1)

    # Request ID and structured logging.
    request_id_header: str = "X-Request-ID"
    log_level: str = "INFO"
    # When true, logs are emitted as one-line JSON. Default is plain text for
    # interactive dev; compose / k8s manifests should enable this.
    log_json: bool = False

    # Prometheus `/metrics` endpoint + worker task instrumentation. Off by
    # default so dev runs stay quiet; production / staging should turn it on
    # behind an internal-only ingress path.
    prometheus_metrics_enabled: bool = False
    # Optional bearer token for `/metrics`. Empty keeps the endpoint open (for
    # an internal-only ingress path); when set, a scrape must send
    # `Authorization: Bearer <token>`.
    prometheus_metrics_token: str = ""

    # Hybrid knowledge search. Lexical/fuzzy search is local to PostgreSQL;
    # embeddings are opt-in because indexed text may include internal tracking
    # plan content sent to the configured provider.
    search_embeddings_enabled: bool = False
    search_embedding_provider: str = "openai"
    search_embedding_model: str = "text-embedding-3-small"
    search_embedding_dimensions: int = 1536
    search_embedding_api_key: str = ""
    # Base URL of the operator's OpenAI-compatible embeddings API, without "/embeddings"
    # (like ai_base_url). The operator's value is env-only; an organization may set its own.
    # Vectors made with another endpoint are not compared (``embedding_provenance``):
    # after a change, search uses keyword results until the corpus is re-embedded.
    search_embedding_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    # A public demo (Enterprise's PUBLIC_DEMO) drops every AI credential, since
    # each call a visitor triggers runs on the operator's key. This keeps the
    # search embeddings alone: a query costs a few tokens and the operator can
    # cap the key's budget at the provider. Generative AI stays off regardless.
    public_demo_search_embeddings: bool = False

    # OpenTelemetry tracing. Setting `otel_exporter_otlp_endpoint` to a non-
    # empty string opts the API + worker into FastAPI/SQLAlchemy/worker auto-
    # instrumentation with an OTLP exporter. No-op when the env is blank.
    # Shipped images include the optional OpenTelemetry dependency group.
    otel_exporter_otlp_endpoint: str = ""
    otel_service_name: str = "tripl"

    # SMTP for the email alert delivery channel. Optional — leaving smtp_host
    # blank disables email destinations (creation still works; sends fail with
    # a friendly error pointing at this config). Worker reads these at send time
    # so config changes take effect without re-creating destinations.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    # Deprecated fallback for smtp_security when smtp_security is empty
    # (true maps to starttls, false to none). Cannot express implicit_tls; read
    # resolved_smtp_security() instead.
    smtp_use_tls: bool = True
    # Empty means "derive from smtp_use_tls" — see ``resolved_smtp_security``.
    # Set SMTP_SECURITY explicitly to pick a mode; it wins over SMTP_USE_TLS.
    smtp_security: str = ""
    # Default From: address used when a destination doesn't override it.
    smtp_from_address: str = ""

    # Warehouse query row caps used by scan/replay when scan-config specific
    # overrides are not set.
    scan_row_limit_default: int = 50_000
    metrics_row_limit_default: int = 100_000

    # Kill switch for demo provisioning. When false, ``POST /projects/demo`` and
    # ``POST /projects/demo/{slug}/reset`` return 403. Cancelling or deleting a demo
    # still works, and real projects are unaffected.
    demo_enabled: bool = True

    # Controls scheduled collection for active demo scans (subject to idle pause
    # and demo cooldown). When false, demos keep only provisioned data while
    # manual Run now and Replay still work. Real projects are unaffected.
    demo_runtime_enabled: bool = True

    # Demo warehouse writer DSN (empty derives ``<name>_demo`` from
    # SYNC_DATABASE_URL).
    demo_warehouse_url: str = ""
    # Password of the reader role, named ``<warehouse database>_reader``. Set it only for a
    # role created by hand: ``migrate`` then does not create or change the role.
    # Empty derives the password from SECRET_KEY and lets ``migrate`` manage the role.
    demo_warehouse_reader_password: str = ""
    # ``auto`` uses Postgres when ready and in-memory otherwise; ``postgres`` or
    # ``memory`` forces one.
    demo_warehouse_mode: Literal["auto", "postgres", "memory"] = "auto"
    # Days of rows kept; older day partitions are dropped. The size cap is a
    # backstop: over it, the oldest days beyond 23 are dropped and an error logged.
    demo_warehouse_retention_days: int = Field(default=30, ge=23, le=365)
    # Days of warehouse history a new demo replays. 23 gives 21 days for the
    # hour-of-week baseline plus 2 days to score. A lower value gives a baseline
    # without seasonality. A value above demo_warehouse_retention_days stops startup:
    # a demo build would replay days the warehouse has already dropped.
    demo_history_days: int = Field(default=23, ge=2, le=30)
    demo_warehouse_max_mb: int = Field(default=1024, ge=64)

    # Instance-wide "Sign in with Google", unlike an organization's own SSO. The id and secret
    # turn the button on. Register ``{APP_BASE_URL}/api/v1/auth/google/callback`` at Google.
    # A first sign-in creates the account only where sign-up is open (REGISTRATION_MODE=open).
    # GOOGLE_ALLOWED_DOMAINS limits every Google sign-in to those domains, existing accounts
    # included. Only platform admins may sign in from outside them. Empty allows any domain.
    google_client_id: str = ""
    google_client_secret: str = ""
    google_allowed_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Instance-wide OIDC provider (requires issuer, client_id, client_secret).
    # Register ``{APP_BASE_URL}/api/v1/auth/oidc/callback`` at the provider.
    # Verified email matches an existing account; oidc_allowed_domains restricts
    # all sign-ins (including platform admins); oidc_auto_create_users=false
    # allows existing accounts only.
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid email profile"
    oidc_button_label: str = "Sign in with OpenID Connect"
    oidc_allowed_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)
    oidc_auto_create_users: bool = True
    # Anonymous usage telemetry (services/settings/telemetry_service.py): one small JSON
    # ping a day — instance id, version, edition, warehouse engines, bucketed
    # counts — and never names, emails, hosts, queries or data.
    # website/docs/run/telemetry.md lists every field. Unset means the
    # edition's default: on in Community, off in Enterprise. DO_NOT_TRACK
    # (the cross-tool opt-out) turns it off whatever this says.
    telemetry_enabled: bool | None = None
    do_not_track: bool = False
    # Only where the ping goes, never whether: an empty TELEMETRY_ENDPOINT is
    # unset (env_ignore_empty, below) and means this default, because
    # compose.yaml passes the variable as `${TELEMETRY_ENDPOINT:-}`, so an
    # operator who never set it arrives as "". The two switches above are the
    # only ways to turn it off.
    telemetry_endpoint: str = "https://telemetry.tripl.io/v1/ping"

    # AI features (LLM-powered descriptions, Q&A). Disabled by default because
    # plan content — event names, descriptions, field names — is sent to the
    # configured provider when enabled.
    ai_enabled: bool = False
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"
    ai_api_key: str = ""
    ai_timeout_seconds: int = 30
    ai_max_output_tokens: int = 700

    # ``env_ignore_empty`` is required because compose.yaml passes optional vars
    # as ``${VAR:-}``, which expands to ``""`` when unset. Without it, Pydantic
    # fails to parse ``""`` as bool/int/enum at import time and startup crashes.
    model_config = {"env_file": ".env", "extra": "ignore", "env_ignore_empty": True}

    @field_validator("debug", mode="before")
    @classmethod
    def _normalize_debug(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"release", "prod", "production"}:
                return False
            if normalized in {"dev", "development"}:
                return True
        return value

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        normalized = value.upper().strip()
        if normalized not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError("log_level must be a standard uppercase logging level")
        return normalized

    @field_validator("request_id_header", "session_cookie_name")
    @classmethod
    def _validate_header_or_cookie_name(cls, value: str) -> str:
        return validate_http_token(value)

    @field_validator("content_security_policy")
    @classmethod
    def _validate_content_security_policy(cls, value: str) -> str:
        return validate_csp(value)

    @field_validator("photo_allowed_mime")
    @classmethod
    def _validate_photo_allowed_mime(cls, value: str) -> str:
        return validate_photo_mime_list(value)

    @field_validator("smtp_from_address")
    @classmethod
    def _validate_smtp_sender(cls, value: str) -> str:
        if value:
            validate_sender_address(value)
        return value

    @field_validator("registration_mode")
    @classmethod
    def _normalize_registration_mode(cls, value: str) -> str:
        # Fail fast on a typo'd REGISTRATION_MODE rather than silently treating
        # an unknown value as one mode or the other.
        normalized = value.strip().lower()
        if normalized not in REGISTRATION_MODES:
            msg = f"registration_mode must be one of {', '.join(REGISTRATION_MODES)}"
            raise ValueError(msg)
        return normalized

    @field_validator("deployment_mode", "org_settings_operator_fallback", mode="before")
    @classmethod
    def _normalize_org_modes(cls, value: object) -> object:
        # The Literal type does the refusing; this only forgives case and
        # surrounding whitespace, as registration_mode does.
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator(
        "platform_admin_emails", "google_allowed_domains", "oidc_allowed_domains", mode="before"
    )
    @classmethod
    def _split_platform_admin_emails(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.split(",")
        if isinstance(value, list | tuple):
            # Normalized as stored (auth_utils.normalize_email), so a lookup by
            # users.email matches however the operator capitalised it.
            return [str(item).strip().lower() for item in value if str(item).strip()]
        return value

    @field_validator("oidc_issuer")
    @classmethod
    def _oidc_issuer_is_https(cls, value: str) -> str:
        value = value.strip()
        if value and not value.lower().startswith("https://"):
            # Discovery, keys and tokens are fetched over https only (idp_http).
            msg = "OIDC_ISSUER must be an https:// URL"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _demo_history_within_retention(self) -> Settings:
        if self.demo_history_days > self.demo_warehouse_retention_days:
            msg = (
                f"DEMO_HISTORY_DAYS={self.demo_history_days} exceeds "
                f"DEMO_WAREHOUSE_RETENTION_DAYS={self.demo_warehouse_retention_days}: a demo "
                "build would replay days the warehouse no longer holds"
            )
            raise ValueError(msg)
        return self

    @field_validator("oidc_scopes")
    @classmethod
    def _oidc_scopes_include_openid(cls, value: str) -> str:
        scopes = value.split()
        # The id_token, and the email in it, are what sign the user in.
        missing = [scope for scope in ("openid", "email") if scope not in scopes]
        if missing:
            msg = f"OIDC_SCOPES must include {' and '.join(missing)}"
            raise ValueError(msg)
        return " ".join(scopes)

    @field_validator("search_embedding_dimensions")
    @classmethod
    def _fixed_search_embedding_dimensions(cls, value: int) -> int:
        if value != 1536:
            raise ValueError(
                "SEARCH_EMBEDDING_DIMENSIONS must be 1536: "
                "search_documents.embedding is vector(1536)"
            )
        return value

    @field_validator("smtp_security")
    @classmethod
    def _normalize_smtp_security(cls, value: str) -> str:
        # Empty is legal and means "fall back to the deprecated smtp_use_tls".
        # A typo is not: silently treating SMTP_SECURITY="ssl" as plaintext
        # would downgrade a connection the operator asked to encrypt.
        normalized = value.strip().lower()
        if normalized and normalized not in SMTP_SECURITY_MODES:
            msg = f"smtp_security must be one of {', '.join(SMTP_SECURITY_MODES)}"
            raise ValueError(msg)
        return normalized

    @property
    def public_hosts_only(self) -> bool:
        """Whether outbound requests must reach public addresses only."""
        return self.outbound_public_hosts_only or self.deployment_mode == DEPLOYMENT_HOSTED

    def cors_origins(self) -> list[str]:
        """Resolve effective CORS origin allow-list.

        Precedence: ``cors_allow_origins``, then ``*`` in debug mode, then
        ``app_base_url``, else empty (deny all).
        """
        if self.cors_allow_origins:
            return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]
        if self.debug:
            return ["*"]
        if self.app_base_url:
            return [self.app_base_url.rstrip("/")]
        return []

    def assert_production_ready(self) -> None:
        """Refuse to start in non-debug mode without required secrets.

        Called from the FastAPI lifespan; tests and CLI tools that import the
        Settings object directly are not blocked.
        """
        problems = self.production_problems()
        if problems:
            raise RuntimeError("Production startup checks failed:\n  - " + "\n  - ".join(problems))

    def production_problems(self) -> list[str]:
        """Everything that would make ``assert_production_ready`` refuse to boot.

        Split out so a caller can ask "would THIS change break startup?" by
        diffing two settings objects, instead of inheriting every unrelated
        complaint the ambient environment already carries.
        """
        if self.debug:
            return []

        problems: list[str] = []

        key_problem = encryption_key_problem(self.encryption_key)
        if key_problem is not None:
            problems.append(key_problem)

        if not self.session_cookie_secure:
            problems.append(
                "SESSION_COOKIE_SECURE=false in production: session cookies will be "
                "sent over HTTP. Set SESSION_COOKIE_SECURE=true when serving over HTTPS."
            )

        if not self.secret_key:
            problems.append(
                "SECRET_KEY is empty: session token hashes would be unkeyed and "
                "guessable. Set SECRET_KEY to a long random value (e.g. "
                "`python -c 'import secrets; print(secrets.token_urlsafe(32))'`)."
            )

        resolved_cors = self.cors_origins()
        if not resolved_cors:
            problems.append(
                "CORS origins are empty: no browser can call the API. Set "
                "CORS_ALLOW_ORIGINS or APP_BASE_URL to your frontend origin."
            )
        elif "*" in resolved_cors:
            problems.append(
                "CORS origins resolve to the wildcard '*' in production: browsers "
                "reject credentialed (cookie) requests against a wildcard origin, "
                "so session auth would break. Set CORS_ALLOW_ORIGINS or "
                "APP_BASE_URL to an explicit frontend origin."
            )

        for label, url in (
            ("DATABASE_URL", self.database_url),
            ("SYNC_DATABASE_URL", self.sync_database_url),
        ):
            if any(marker in url for marker in _DEV_CREDENTIAL_MARKERS):
                problems.append(
                    f"{label} still uses the dev-default credentials "
                    f"({' / '.join(_DEV_CREDENTIAL_MARKERS)}): set a real "
                    "connection string before deploying."
                )

        return problems

    def resolved_search_embedding_api_key(self) -> str:
        return self.search_embedding_api_key or self.openai_api_key

    def resolved_ai_api_key(self) -> str:
        return self.ai_api_key or self.openai_api_key

    def resolved_smtp_security(self) -> str:
        """Return SMTP transport security, falling back to ``smtp_use_tls``.

        When ``smtp_security`` is unset, ``smtp_use_tls=True`` maps to
        ``starttls`` and ``False`` maps to ``none``.
        """
        if self.smtp_security:
            return self.smtp_security
        return SMTP_SECURITY_STARTTLS if self.smtp_use_tls else SMTP_SECURITY_NONE


settings = Settings()
