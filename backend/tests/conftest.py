"""Default existing API tests to AUTH_MODE=dev so they keep exercising routes."""

from __future__ import annotations

import os

os.environ.setdefault("AUTH_MODE", "dev")
