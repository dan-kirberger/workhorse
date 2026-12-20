"""workhorse: a home GPU worker that other machines send ML jobs to, and that steps aside for games."""

import os

__version__ = os.environ.get("WORKHORSE_VERSION") or "0.1.0-dev"

API_VERSION = 1  # bump when /health or a task's request/response shape changes incompatibly
