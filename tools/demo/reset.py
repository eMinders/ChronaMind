"""Reset Layla's scenario through the local app's authenticated Forget route."""

import os
import sys

from layla import run

if __name__ == "__main__":
    sys.exit(run("reset", password=os.environ.get("DEMO_SEED_PASSWORD")))
