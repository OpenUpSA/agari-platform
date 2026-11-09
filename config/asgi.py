"""ASGI entrypoint.

``uvicorn config.asgi:application``. The platform is a plain request/response
API — background work runs on ``django.tasks``' database worker rather than in
the web process — so no websocket routing is configured.
"""

from __future__ import annotations

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

application = get_asgi_application()
