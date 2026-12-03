"""Backward-compatible import for YooKassa webhook helpers."""

import sys

from app.web.routes import webhooks as _webhooks

sys.modules[__name__] = _webhooks
