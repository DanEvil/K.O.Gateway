"""Backward-compatible import for versioned API handlers."""

import sys

from app.web.routes import api_v1 as _api_v1

sys.modules[__name__] = _api_v1
