"""Compatibility shim: shared pilot policy, usable from the standalone PoC."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from herdr_bridge.dedicated_policy import *  # noqa: F401,F403
