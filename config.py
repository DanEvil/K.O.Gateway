"""Backward-compatible import for application settings."""

import sys

from app.core import config as _config

sys.modules[__name__] = _config
