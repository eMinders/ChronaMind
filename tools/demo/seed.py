"""Seed Layla's synthetic scenario on the local demo stack."""

import os
import sys

from layla import run

if __name__ == "__main__":
    sys.exit(run("seed", password=os.environ.get("DEMO_SEED_PASSWORD")))
