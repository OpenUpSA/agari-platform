"""JSON rendering that matches the legacy API byte-for-byte.

The Flask app installed :class:`CustomJSONEncoder` which emitted datetimes as
``"%Y-%m-%d %H:%M:%S"``, dates as ``"%Y-%m-%d"`` and ``Decimal`` as ``float``.
Serializers pick this up through ``REST_FRAMEWORK["DATETIME_FORMAT"]``, but
values placed into responses as *raw Python objects* bypass that, so the encoder
is duplicated here.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from rest_framework.renderers import JSONRenderer

__all__ = ["AgariJSONEncoder", "AgariJSONRenderer"]

#: The row of the legacy encoder. Do not change without a frontend release.
DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
DATE_FORMAT = "%Y-%m-%d"


def format_temporal(value: date | datetime) -> str:
    # datetime is a subclass of date, so it must be tested first.
    if isinstance(value, datetime):
        return value.strftime(DATETIME_FORMAT)
    return value.strftime(DATE_FORMAT)


class AgariJSONEncoder(json.JSONEncoder):
    def default(self, obj: Any) -> Any:
        if isinstance(obj, datetime):
            return obj.strftime(DATETIME_FORMAT)
        if isinstance(obj, date):
            return obj.strftime(DATE_FORMAT)
        if isinstance(obj, Decimal):
            return float(obj)
        if isinstance(obj, UUID):
            return str(obj)
        return super().default(obj)


class AgariJSONRenderer(JSONRenderer):
    encoder_class = AgariJSONEncoder
