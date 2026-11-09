"""Production settings.

Everything security sensitive is driven from the environment; this module only
flips the safe defaults on.
"""

from .base import *  # noqa: F403
from .base import env

DEBUG = False

#: The docs expose the full permission map, so they need a token in production.
AGARI_PUBLIC_DOCS = False

SECRET_KEY = env("DJANGO_SECRET_KEY")  # required, no insecure fallback

# --- Transport security -----------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = False  # the SPA reads the CSRF cookie
CSRF_COOKIE_SAMESITE = "Lax"

X_FRAME_OPTIONS = "DENY"

# --- Error reporting --------------------------------------------------------
ADMINS = [("AGARI", env("DJANGO_ADMIN_EMAIL", default="webapps@openup.org.za"))]
SERVER_EMAIL = DEFAULT_FROM_EMAIL  # noqa: F405

# --- Static files -----------------------------------------------------------
STORAGES["staticfiles"] = {  # noqa: F405
    "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
}

# --- Object storage ---------------------------------------------------------
# Access keys are never read from disk in production; they come from the
# environment (Kubernetes secrets).
AWS_S3_ACCESS_KEY_ID = env("OBJECT_STORAGE_ACCESS_KEY")
AWS_S3_SECRET_ACCESS_KEY = env("OBJECT_STORAGE_SECRET_KEY")
