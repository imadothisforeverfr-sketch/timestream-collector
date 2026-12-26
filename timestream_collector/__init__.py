"""Timestream Collector: a separate tool that feeds Timestream through its match-ingest.v1 inbox."""
import os

# One thread for numpy's own maths, set before numpy is loaded. With a game running, its helper threads wait for each other:
# a ban read went from 3 seconds to over 20 and was given up. One thread is as fast alone and stays out of the game's way.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.9.4"
