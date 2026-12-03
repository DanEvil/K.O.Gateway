"""Backward-compatible import for the YooKassa service."""

import sys

from app.services import yookassa_service as _yookassa_service

sys.modules[__name__] = _yookassa_service
