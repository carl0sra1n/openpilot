"""Persistent locations for the optional Honda display feed."""

from ipaddress import IPv4Address
from pathlib import Path

DATA_DIR = Path("/data/hu_dash")
PEER_FILE = DATA_DIR / "peer"


def configured_peer(path=None):
  try:
    return str(IPv4Address((path or PEER_FILE).read_text().strip()))
  except (OSError, ValueError):
    return None
