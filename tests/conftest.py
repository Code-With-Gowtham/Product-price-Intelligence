"""Shared test setup.

Runs before any test module imports the backend, so that importing
``backend.main`` (which creates tables and opens the configured database)
never touches the real MySQL database or the real QuickCommerce API,
whatever ``.env`` says.
"""
import atexit
import os
import shutil
import tempfile

import pytest

_TEST_DIR = tempfile.mkdtemp(prefix="nexbuy-tests-")
atexit.register(shutil.rmtree, _TEST_DIR, ignore_errors=True)

# Environment variables take priority over .env in pydantic-settings.
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TEST_DIR, "nexbuy-test.db").replace("\\", "/")
# A closed local port: a test that forgets to stub the API fails fast instead
# of using up the real API quota.
os.environ["QUICKCOMMERCE_BASE_URL"] = "http://127.0.0.1:9"
os.environ["OPENAI_API_KEY"] = ""
# Older tests exercise the nightly refresh and live search directly; the credit-saving
# defaults (refresh off, saved prices first, daily call cap) are switched on in their own tests.
os.environ["NIGHTLY_REFRESH_ENABLED"] = "true"
os.environ["NIGHTLY_REFRESH_MAX_QUERIES"] = "100"
os.environ["SAVED_RESULTS_FIRST"] = "false"
os.environ["API_DAILY_CALL_LIMIT"] = "1000"

from backend.config import settings  # noqa: E402  (must come after the variables above)

assert settings.database_url.startswith("sqlite:///"), "tests must not use the configured database"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Failed-login and sign-up counts must not carry over between tests."""
    from backend.utils import rate_limit

    rate_limit.reset_all()
    yield
    rate_limit.reset_all()
