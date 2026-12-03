"""Backward-compatible import for the database module."""

import sys

from app.db import database as _database

sys.modules[__name__] = _database
