"""Entry point for DirectAdmin / CloudLinux "Setup Python App" (Passenger).

Settings come from environment variables set in that screen:
DASHBOARD_DB, DASHBOARD_SECRET, DASHBOARD_PASSWORD_HASH, DASHBOARD_API_KEY, DASHBOARD_VAULT_NAME.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dashboard.web import from_env  # noqa: E402

application = from_env()
