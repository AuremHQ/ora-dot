"""P0: the scheduler is ON by default for desktop launches, but it
must never run during the test suite — a background loop sweeping
tasks while tests use throwaway databases is noise at best. Forced
off here, before any test module imports ora_dot (conftest loads
first, and config.py reads this variable at import time)."""

import os

os.environ["ORA_DOT_SCHEDULER"] = "0"
