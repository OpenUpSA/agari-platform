"""Base settings shared by every environment.

Configuration is read from environment variables (12-factor) via ``django-environ``.
Anything environment specific lives in ``dev.py`` / ``prod.py`` / ``test.py``.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import environ

from config.jwt_keys import key_id, public_key_from, read_key
from config.version import VERSION  # release version, read from pyproject.toml

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DJANGO_TIME_ZONE=(str, "UTC"),
    SITE_URL=(str, "http://localhost:8000"),
    DB_CONN_MAX_AGE=(int, 60),
    JWT_SIGNING_ALGORITHM=(str, "HS256"),
    JWT_ACCESS_TOKEN_LIFETIME_MINUTES=(int, 60),
    JWT_REFRESH_TOKEN_LIFETIME_DAYS=(int, 7),
    JWT_PRIVATE_KEY_PATH=(str, ""),
    JWT_PUBLIC_KEY_PATH=(str, ""),
    KEYCLOAK_COMPAT_ENABLED=(bool, True),
    KEYCLOAK_CLIENT_ID=(str, "dms"),
    KEYCLOAK_CLIENT_SECRET=(str, ""),
    OBJECT_STORAGE_USE_SSL=(bool, False),
    OBJECT_STORAGE_REGION=(str, "us-east-1"),
    ELASTICSEARCH_REQUEST_TIMEOUT=(int, 30),
    ALLOW_DUPLICATE_ISOLATE_IDS=(bool, True),
    REQUIRE_FASTA_FILE=(bool, False),
    EMAIL_BACKEND=(str, "django.core.mail.backends.console.EmailBackend"),
    EMAIL_HOST=(str, "localhost"),
    EMAIL_PORT=(int, 25),
    EMAIL_HOST_USER=(str, ""),
    EMAIL_USE_TLS=(bool, False),
    EMAIL_USE_SSL=(bool, False),
)

# Read a .env file if present. Values already in the environment win. The test
# settings turn this off so a developer's .env cannot change what the suite sees.
if env.bool("DJANGO_SKIP_DOTENV", default=False) is False:
    environ.Env.read_env(BASE_DIR / ".env")


def env_list(name: str, default: list[str] | None = None) -> list[str]:
    """Read a list setting written either as JSON or as a comma-separated string.

    The Helm chart renders lists with ``toJson`` (``["a","b"]``) because that is
    what a values file naturally holds, while a ``.env`` file is easier to write
    as ``a,b``. ``django-environ``'s ``list`` cast only understands the latter —
    it splits on commas, so a JSON array arrives as ``['["a"', '"b"]']`` — hence
    this helper rather than ``env(name)``.
    """
    raw = env.str(name, default="").strip()
    if not raw:
        return list(default or [])
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in raw.split(",") if item.strip()]


SECRET_KEY = env("DJANGO_SECRET_KEY", default="insecure-development-key-change-me")
DEBUG = env("DJANGO_DEBUG")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", ["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
]

THIRD_PARTY_APPS = [
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "unfold.contrib.inlines",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "django_filters",
    "corsheaders",
    "django_tasks_db",
    "storages",
]

LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.organisations",
    "apps.projects",
    "apps.pathogens",
    "apps.submissions",
    "apps.storage",
    "apps.search",
    "apps.jobs",
    "apps.activity",
    "apps.invites",
]

INSTALLED_APPS = THIRD_PARTY_APPS + DJANGO_APPS + LOCAL_APPS

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.RequestIDMiddleware",
    "apps.core.middleware.SlashCompatMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DATABASES = {
    "default": env.db_url(
        "DATABASE_URL",
        default=(
            f"postgres://{env('DB_USER', default='admin')}:{env('DB_PASSWORD', default='')}"
            f"@{env('DB_HOST', default='localhost')}:{env('DB_PORT', default='5432')}"
            f"/{env('DB_NAME', default='agari')}"
        ),
    )
}
DATABASES["default"]["CONN_MAX_AGE"] = env("DB_CONN_MAX_AGE")
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

# Emails are the login identifier, so they must match case-insensitively.
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.EmailBackend"]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

# ---------------------------------------------------------------------------
# Platform identity
# ---------------------------------------------------------------------------
ENVIRONMENT = env("ENVIRONMENT", default="development")
SITE_URL = env("SITE_URL").rstrip("/")
FRONTEND_URL = env("FRONTEND_URL", default="").rstrip("/")

#: ``X-User-Id`` impersonation header. Off by default: it lets a request act as
#: the named user without a token. Enable only during a migration window, and
#: only on an isolated network.
AGARI_ALLOW_USER_ID_HEADER = env.bool("AGARI_ALLOW_USER_ID_HEADER", default=False)

#: The ``/admin/stats`` and ``/admin/jobs`` JSON endpoints. They are
#: ``system_admin_access``-gated and the React dashboard reads them, so they are
#: on by default; set this to ``False`` to hide them. The Unfold admin at
#: ``/admin/`` is unaffected either way.
AGARI_EXPOSE_ADMIN_API = env.bool("AGARI_EXPOSE_ADMIN_API", default=True)

#: Serve ``/api/schema/``, ``/docs/`` and ``/redoc/`` without a token. Defaults to
#: ``DEBUG``: the Flask app served its Swagger UI unauthenticated, which is fine
#: locally and not fine on the internet.
AGARI_PUBLIC_DOCS = env.bool("AGARI_PUBLIC_DOCS", default=DEBUG)

# ---------------------------------------------------------------------------
# JSON Web Tokens
# ---------------------------------------------------------------------------
JWT_SIGNING_ALGORITHM = env("JWT_SIGNING_ALGORITHM")
JWT_PRIVATE_KEY_PATH = env("JWT_PRIVATE_KEY_PATH")
JWT_PUBLIC_KEY_PATH = env("JWT_PUBLIC_KEY_PATH")
JWT_ACCESS_TOKEN_LIFETIME_MINUTES = env("JWT_ACCESS_TOKEN_LIFETIME_MINUTES")
JWT_REFRESH_TOKEN_LIFETIME_DAYS = env("JWT_REFRESH_TOKEN_LIFETIME_DAYS")

# HS256 signs and verifies with the Django secret. RS256/RS384/RS512 use the
# mounted key pair; the public half is derived from the private key unless a
# separate one is configured, so both halves can never drift apart.
if JWT_SIGNING_ALGORITHM.startswith("RS"):
    JWT_PRIVATE_KEY = read_key(JWT_PRIVATE_KEY_PATH)
    JWT_PUBLIC_KEY = (
        public_key_from(read_key(JWT_PUBLIC_KEY_PATH))
        if JWT_PUBLIC_KEY_PATH
        else public_key_from(JWT_PRIVATE_KEY)
    )
else:
    JWT_PRIVATE_KEY = SECRET_KEY
    JWT_PUBLIC_KEY = SECRET_KEY

#: The JWKS ``kid``: an RFC 7638 thumbprint of the public key, so verifiers that
#: fetch ``/protocol/openid-connect/certs`` can select the key by the header of
#: the token they were handed.
JWT_KEY_ID = key_id(JWT_PUBLIC_KEY) if JWT_SIGNING_ALGORITHM.startswith("RS") else ""

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=JWT_ACCESS_TOKEN_LIFETIME_MINUTES),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=JWT_REFRESH_TOKEN_LIFETIME_DAYS),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "ALGORITHM": JWT_SIGNING_ALGORITHM,
    "SIGNING_KEY": JWT_PRIVATE_KEY,
    "VERIFYING_KEY": JWT_PUBLIC_KEY if JWT_SIGNING_ALGORITHM.startswith("RS") else None,
    "AUDIENCE": None,
    "ISSUER": SITE_URL,
    "JWK_URL": None,
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "sub",
    "TOKEN_TYPE_CLAIM": "typ",
    "AUTH_HEADER_TYPES": ("Bearer",),
    # Decoded with the same backend the tokens are minted with (JWKS ``kid``).
    "AUTH_TOKEN_CLASSES": ("apps.accounts.tokens.AgariAccessToken",),
    "TOKEN_OBTAIN_SERIALIZER": "apps.accounts.serializers.AgariTokenObtainPairSerializer",
}

# Legacy Keycloak-compatible endpoints. Keeps existing clients (React app,
# Song, Score) working while the platform consolidates on Django.
KEYCLOAK_COMPAT_ENABLED = env("KEYCLOAK_COMPAT_ENABLED")
KEYCLOAK_CLIENT_ID = env("KEYCLOAK_CLIENT_ID")
KEYCLOAK_CLIENT_SECRET = env("KEYCLOAK_CLIENT_SECRET")

#: Public (browser) client id, historically ``agari-frontend``.
KEYCLOAK_FRONTEND_CLIENT_ID = env("KEYCLOAK_FRONTEND_CLIENT_ID", default="agari-frontend")


#: ``{client_id: client_secret}`` for confidential clients (Song, Score).
#: Accepts either JSON (``{"song": "secret"}``) or ``key=value`` pairs, because
#: the first is natural in a Kubernetes ConfigMap and the second in a ``.env``.
def _parse_client_secrets(raw: str) -> dict[str, str]:
    raw = raw.strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("KEYCLOAK_CLIENT_SECRETS must be a JSON object")
        return {str(key): str(value) for key, value in parsed.items()}
    try:
        return dict(pair.split("=", 1) for pair in raw.split(",") if pair.strip())
    except ValueError as exc:
        raise ValueError(
            'KEYCLOAK_CLIENT_SECRETS must be JSON ({"client": "secret"}) or \'client=secret,client2=secret2\''
        ) from exc


_raw_client_secrets = env("KEYCLOAK_CLIENT_SECRETS", default="")
KEYCLOAK_CLIENT_SECRETS = (
    _parse_client_secrets(_raw_client_secrets)
    if _raw_client_secrets
    else ({"agari-folio": KEYCLOAK_CLIENT_SECRET} if KEYCLOAK_CLIENT_SECRET else {})
)

#: Client ids that skip secret validation (public SPA + the internal Folio client).
KEYCLOAK_TRUSTED_CLIENT_IDS = env.list(
    "KEYCLOAK_TRUSTED_CLIENT_IDS",
    default=[KEYCLOAK_CLIENT_ID] if KEYCLOAK_CLIENT_ID else [],
)

#: ``grant_type=client_credentials`` (machine sign-in as a service account). Off
#: by default: no deployed client needs it, and with it on, any caller holding a
#: client id could act as that client. When on, a client must present its own
#: secret from ``KEYCLOAK_CLIENT_SECRETS``; trusted/public client ids never skip
#: that check for this grant.
KEYCLOAK_CLIENT_CREDENTIALS_ENABLED = env.bool("KEYCLOAK_CLIENT_CREDENTIALS_ENABLED", default=False)

#: Role every service account (what ``client_credentials`` signs in as) is
#: granted. The role is a normal registry role, so its permissions come from
#: ``apps.core.permissions`` like any other; keep the default in step with
#: ``apps.core.enums.Role.SERVICE_ACCOUNT``.
KEYCLOAK_SERVICE_ACCOUNT_ROLE = env(
    "KEYCLOAK_SERVICE_ACCOUNT_ROLE", default="agari-service-account"
)


def _parse_service_account_roles(raw: str) -> dict[str, list[str]]:
    """``{client_id: [role_key, ...]}`` from JSON or ``client=role`` pairs.

    Values are stripped: ``song=score-reader, score=report-reader`` in a
    ``.env`` file must not create a client called ``" score"``.
    """
    raw = raw.strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("KEYCLOAK_SERVICE_ACCOUNT_ROLES must be a JSON object")
        return {
            str(client_id).strip(): [
                str(role).strip() for role in (roles if isinstance(roles, list) else [roles])
            ]
            for client_id, roles in parsed.items()
        }
    try:
        return {
            client_id.strip(): [role.strip()]
            for client_id, role in (pair.split("=", 1) for pair in raw.split(",") if pair.strip())
        }
    except ValueError as exc:
        raise ValueError(
            "KEYCLOAK_SERVICE_ACCOUNT_ROLES must be JSON "
            '({"client": ["role"]}) or \'client=role,client2=role2\''
        ) from exc


#: Per-client override of :setting:`KEYCLOAK_SERVICE_ACCOUNT_ROLE`.
KEYCLOAK_SERVICE_ACCOUNT_ROLES = _parse_service_account_roles(
    env("KEYCLOAK_SERVICE_ACCOUNT_ROLES", default="")
)

# ---------------------------------------------------------------------------
# Django REST Framework
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "apps.accounts.authentication.AgariJWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": None,
    "DEFAULT_RENDERER_CLASSES": [
        "apps.core.renderers.AgariJSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    "EXCEPTION_HANDLER": "apps.core.exceptions.agari_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "apps.core.schema.AgariAutoSchema",
    "DATETIME_FORMAT": "%Y-%m-%d %H:%M:%S",
    "DATE_FORMAT": "%Y-%m-%d",
    "COERCE_DECIMAL_TO_STRING": False,
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
    # Only views that name a scope are throttled (see apps.accounts.throttles).
    "DEFAULT_THROTTLE_RATES": {
        # Sign-in link requests, counted per email address (not per IP: behind
        # the ingress every request can share one address).
        "sign_in_link": env("AGARI_SIGN_IN_LINK_RATE", default="10/hour"),
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "AGARI Platform API",
    "DESCRIPTION": "Genomics data management API: submission, validation and search.",
    "VERSION": VERSION,
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_SCHEMA_CLASS": "apps.core.schema.AgariAutoSchema",
    "SCHEMA_PATH_PREFIX": "/",
    "COMPONENT_SPLIT_REQUEST": True,
    "SORT_OPERATIONS": False,
    "ENUM_NAME_OVERRIDES": {
        "PrivacyEnum": "apps.core.enums.Privacy.choices",
        "OrgRoleEnum": "apps.core.enums.OrgRole.choices",
        "ProjectRoleEnum": "apps.core.enums.ProjectRole.choices",
    },
}

# ---------------------------------------------------------------------------
# Background tasks — Django's built-in task framework (DEP 2014) with a
# Postgres backed queue. Replaces the bespoke `jobs` polling worker.
# ---------------------------------------------------------------------------
TASKS = {
    "default": {
        "BACKEND": "django_tasks_db.backend.DatabaseBackend",
        "QUEUES": ["default", "submissions", "search"],
    }
}

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# ---------------------------------------------------------------------------
# Object storage (S3 compatible). See apps.storage for the public-URL aware
# client used to sign browser-facing presigned URLs.
# ---------------------------------------------------------------------------
OBJECT_STORAGE_ENDPOINT = env("OBJECT_STORAGE_ENDPOINT", default="")
OBJECT_STORAGE_PUBLIC_ENDPOINT = env("OBJECT_STORAGE_PUBLIC_ENDPOINT", default="")
OBJECT_STORAGE_ACCESS_KEY = env("OBJECT_STORAGE_ACCESS_KEY", default="")
OBJECT_STORAGE_SECRET_KEY = env("OBJECT_STORAGE_SECRET_KEY", default="")
OBJECT_STORAGE_BUCKET = env("OBJECT_STORAGE_BUCKET", default="agari-data")
OBJECT_STORAGE_REGION = env("OBJECT_STORAGE_REGION")
OBJECT_STORAGE_USE_SSL = env("OBJECT_STORAGE_USE_SSL")

if OBJECT_STORAGE_ENDPOINT:
    STORAGES["default"] = {"BACKEND": "storages.backends.s3.S3Storage"}
    AWS_S3_ENDPOINT_URL = OBJECT_STORAGE_ENDPOINT
    AWS_S3_ACCESS_KEY_ID = OBJECT_STORAGE_ACCESS_KEY
    AWS_S3_SECRET_ACCESS_KEY = OBJECT_STORAGE_SECRET_KEY
    AWS_STORAGE_BUCKET_NAME = OBJECT_STORAGE_BUCKET
    AWS_S3_REGION_NAME = OBJECT_STORAGE_REGION
    AWS_S3_USE_SSL = OBJECT_STORAGE_USE_SSL
    AWS_S3_ADDRESSING_STYLE = "path"
    AWS_S3_SIGNATURE_VERSION = "s3v4"
    AWS_QUERYSTRING_AUTH = True
    AWS_QUERYSTRING_EXPIRE = 3600
    AWS_S3_FILE_OVERWRITE = False

# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
ELASTICSEARCH_URL = env("ELASTICSEARCH_URL", default="")
#: The isolate index. The legacy app hard-coded ``agari-samples`` in every
#: helper, so this default keeps the deployed index working untouched.
ELASTICSEARCH_INDEX = env("ELASTICSEARCH_INDEX", default="agari-samples")
ELASTICSEARCH_USERNAME = env("ELASTICSEARCH_USERNAME", default="")
ELASTICSEARCH_PASSWORD = env("ELASTICSEARCH_PASSWORD", default="")
ELASTICSEARCH_REQUEST_TIMEOUT = env("ELASTICSEARCH_REQUEST_TIMEOUT")

# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------
# Django 6.1 replaced the flat ``EMAIL_*`` settings with ``MAILERS``; the old
# names still work but warn and go away in Django 7.0. ``EMAIL_BACKEND`` is kept
# as the environment variable name because that is what the deployment sets.
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="webapps+agaridev@openup.org.za")
SENDGRID_API_KEY = env("SENDGRID_API_KEY", default="")

if SENDGRID_API_KEY:
    MAILERS = {
        "default": {
            "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "OPTIONS": {
                "host": "smtp.sendgrid.net",
                "port": 587,
                "use_tls": True,
                "username": "apikey",
                "password": SENDGRID_API_KEY,
            },
        }
    }
else:
    MAILER_BACKEND = env("EMAIL_BACKEND")
    if MAILER_BACKEND == "django.core.mail.backends.smtp.EmailBackend":
        MAILER_OPTIONS = {
            "host": env("EMAIL_HOST"),
            "port": env("EMAIL_PORT"),
            "use_tls": env("EMAIL_USE_TLS"),
            "use_ssl": env("EMAIL_USE_SSL"),
        }
        if env("EMAIL_HOST_USER", default=""):
            MAILER_OPTIONS["username"] = env("EMAIL_HOST_USER")
            MAILER_OPTIONS["password"] = env("EMAIL_HOST_PASSWORD", default="")
        MAILERS = {"default": {"BACKEND": MAILER_BACKEND, "OPTIONS": MAILER_OPTIONS}}
    else:
        MAILERS = {"default": {"BACKEND": MAILER_BACKEND}}

# Django's ``mail.E001`` is an *error* when a development backend is configured
# with ``DEBUG=False``, which would fail ``manage.py check`` — and therefore the
# chart's migrate hook Job — in a deployment that has deliberately not
# configured a relay. The chart warns about it in NOTES.txt, so the check is
# silenced for that one case rather than for the setting as a whole.
SILENCED_SYSTEM_CHECKS: list[str] = []
if MAILERS["default"]["BACKEND"] == "django.core.mail.backends.console.EmailBackend":
    SILENCED_SYSTEM_CHECKS.append("mail.E001")

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS")
CORS_ALLOW_CREDENTIALS = True

# ---------------------------------------------------------------------------
# Internationalisation
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = env("DJANGO_TIME_ZONE")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Domain rules carried over from agari-folio
# ---------------------------------------------------------------------------
ALLOW_DUPLICATE_ISOLATE_IDS = env("ALLOW_DUPLICATE_ISOLATE_IDS")
REQUIRE_FASTA_FILE = env("REQUIRE_FASTA_FILE")

# ---------------------------------------------------------------------------
# Django Unfold admin theme
# ---------------------------------------------------------------------------
UNFOLD = {
    "SITE_TITLE": "AGARI Platform",
    "SITE_HEADER": "AGARI Genomics Platform",
    "SITE_SUBHEADER": "Data management, submissions and search",
    "SITE_URL": "/",
    "SITE_SYMBOL": "genetics",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": True,
    "DASHBOARD_CALLBACK": "apps.core.admin.dashboard_callback",
    "ENVIRONMENT": "apps.core.admin.environment_callback",
    "COLORS": {
        "primary": {
            "50": "240 253 250",
            "100": "204 251 241",
            "200": "153 246 228",
            "300": "94 234 212",
            "400": "45 212 191",
            "500": "20 184 166",
            "600": "13 148 136",
            "700": "15 118 110",
            "800": "17 94 89",
            "900": "19 78 74",
            "950": "4 47 46",
        },
    },
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": True,
        "navigation": [
            {
                "title": "Overview",
                "separator": True,
                "items": [
                    {
                        "title": "Dashboard",
                        "icon": "dashboard",
                        "link": "/admin/",
                    },
                ],
            },
            {
                "title": "Access control",
                "separator": True,
                "items": [
                    {
                        "title": "Users",
                        "icon": "person",
                        "link": "/admin/accounts/user/",
                    },
                    {
                        "title": "Organisations",
                        "icon": "corporate_fare",
                        "link": "/admin/organisations/organisation/",
                    },
                    {
                        "title": "Organisation members",
                        "icon": "group",
                        "link": "/admin/organisations/organisationmembership/",
                    },
                    {
                        "title": "Project members",
                        "icon": "group_add",
                        "link": "/admin/projects/projectmembership/",
                    },
                    {
                        "title": "Roles",
                        "icon": "badge",
                        "link": "/admin/core/roledefinition/",
                    },
                    {
                        "title": "Permissions",
                        "icon": "key",
                        "link": "/admin/core/permissiondefinition/",
                    },
                    {
                        "title": "Groups",
                        "icon": "workspaces",
                        "link": "/admin/auth/group/",
                    },
                ],
            },
            {
                "title": "Data",
                "separator": True,
                "items": [
                    {
                        "title": "Projects",
                        "icon": "folder",
                        "link": "/admin/projects/project/",
                    },
                    {
                        "title": "Pathogens",
                        "icon": "coronavirus",
                        "link": "/admin/pathogens/pathogen/",
                    },
                    {
                        "title": "Schemas",
                        "icon": "schema",
                        "link": "/admin/pathogens/schema/",
                    },
                    {
                        "title": "Submissions",
                        "icon": "upload",
                        "link": "/admin/submissions/submission/",
                    },
                    {
                        "title": "Isolates",
                        "icon": "biotech",
                        "link": "/admin/submissions/isolate/",
                    },
                ],
            },
            {
                "title": "Operations",
                "separator": True,
                "items": [
                    {
                        "title": "Background tasks",
                        "icon": "schedule",
                        "link": "/admin/django_tasks_database/dbtaskresult/",
                    },
                    {
                        "title": "Activity log",
                        "icon": "history",
                        "link": "/admin/activity/activitylog/",
                    },
                    {
                        "title": "Invitations",
                        "icon": "mail",
                        "link": "/admin/invites/invitation/",
                    },
                ],
            },
        ],
    },
}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL = env("DJANGO_LOG_LEVEL", default="INFO")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {name} {process:d} {thread:d} [request_id={request_id}] {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {asctime} {name} [request_id={request_id}] {message}",
            "style": "{",
        },
    },
    "filters": {
        "request_id": {"()": "apps.core.log_filters.RequestIDFilter"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django.db.backends": {"level": "WARNING", "handlers": ["console"], "propagate": False},
        "apps": {"level": LOG_LEVEL, "handlers": ["console"], "propagate": False},
    },
}
