"""Backward-compatible import for Mini App routes."""

import sys

from app.web.routes import api_miniapp as _api_miniapp

sys.modules[__name__] = _api_miniapp
