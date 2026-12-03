"""Backward-compatible import for website routes."""

import sys

from app.web.routes import subscriptions as _subscriptions

sys.modules[__name__] = _subscriptions
