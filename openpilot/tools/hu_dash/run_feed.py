"""Run the StarPilot display feed from nrdr's read-only cereal services."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import signal
import threading
import time

from .hu_feed import HeadUnitFeed, HeadingFilter, mode_of, route_of
from .road_tiles import road_tile_version
from .traffic_tiles import TrafficTiles

DATA_DIR = Path("/data/hu_dash")
SERVICES = ("gpsLocationExternal", "gpsLocation", "deviceMotion",
            "carState", "carControl", "selfdriveState", "liveMapDataSP")
GPS_SERVICES = ("gpsLocationExternal", "gpsLocation")


def qcom_fix(service, gps):
  return service == "gpsLocation" and str(gps.source) == "qcomdiag"


def finite(value):
  return isinstance(value, (float, int)) and math.isfinite(value)


class SnapshotFile:
  """Optional data from a separate route or media producer, written atomically."""

  def __init__(self, path, max_age=10):
    self.path = path
    self.max_age = max_age
    self.revision = None
    self.value = {}

  def read(self):
    if self.path is None:
      return {}
    try:
      with self.path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        if stat.st_size > 256 * 1024 or not 0 <= time.time() - stat.st_mtime <= self.max_age:
          return {}
        revision = (stat.st_ino, stat.st_mtime_ns)
        if self.revision != revision:
          raw = json.load(stream)
          self.value = raw if isinstance(raw, dict) else {}
          self.revision = revision
    except (OSError, ValueError):
      return {}
    return self.value


def navigation_state(snapshot):
  nav = snapshot.get("nav")
  if not isinstance(nav, dict):
    return None, None
  # Leave enough room for the rest of the state datagram.
  if len(json.dumps(nav).encode()) > 900:
    return None, None
  points = snapshot.get("route")
  if not isinstance(points, list) or len(points) < 2:
    return nav, None
  if any(not isinstance(pair, list) or len(pair) != 2
         or not all(map(finite, pair)) or abs(pair[0]) > 90 or abs(pair[1]) > 180
         for pair in points):
    return nav, None
  congestion = snapshot.get("congestion")
  if not isinstance(congestion, list) or len(congestion) != len(points) or any(
      not isinstance(level, int) or not 0 <= level <= 4 for level in congestion):
    congestion = None
  route_key = json.dumps([snapshot.get("route_id"), points, congestion], separators=(",", ":"))
  return nav, route_of(route_key, points, congestion)


def media_state(snapshot):
  if snapshot.get("status") not in ("playing", "paused"):
    return None
  if not isinstance(snapshot.get("title"), str) or not snapshot["title"].strip():
    return None
  media = {key: str(snapshot.get(key) or "")[:100] for key in ("title", "artist", "source")}
  artwork = snapshot.get("artwork")
  duration = snapshot.get("durationMs")
  media.update(status=snapshot["status"], durationMs=duration if finite(duration) else 0,
               artwork=artwork if isinstance(artwork, str) and artwork.startswith(("http://", "https://")) else "")
  position = snapshot.get("position")
  if isinstance(position, dict) and all(finite(position.get(key)) for key in ("ms", "at")):
    speed = position.get("speed", 1)
    media["position"] = {"ms": position["ms"], "at": position["at"],
                         "speed": speed if finite(speed) and speed >= 0 else 1}
  return media


class NrdrReader:
  def __init__(self, sm, navigation=None, media=None, metric=True, clock_ns=time.monotonic_ns):
    self.sm = sm
    self.clock_ns = clock_ns
    self.navigation = SnapshotFile(navigation)
    self.media = SnapshotFile(media)
    self.metric = metric
    self.heading = HeadingFilter()

  def fresh(self, service, now, max_age_ns):
    stamp = self.sm.logMonoTime[service]
    return self.sm.seen[service] and self.sm.valid[service] and 0 <= now - stamp <= max_age_ns

  def gps(self, now):
    fixes = []
    for service in GPS_SERVICES:
      if not self.fresh(service, now, 2_000_000_000):
        continue
      gps = self.sm[service]
      is_qcom = qcom_fix(service, gps)
      accuracy = gps.horizontalAccuracy
      # nrdr's Qualcomm producer leaves horizontalAccuracy at the schema default of zero.
      if (gps.hasFix and finite(gps.latitude) and finite(gps.longitude)
          and abs(gps.latitude) <= 90 and abs(gps.longitude) <= 180
          and finite(accuracy) and (0 < accuracy <= 100 or is_qcom and accuracy == 0)):
        fixes.append((self.sm.logMonoTime[service], gps, is_qcom))
    return max(fixes, key=lambda fix: fix[0], default=None)

  def __call__(self):
    self.sm.update(0)
    now = self.clock_ns()
    car = self.sm["carState"] if self.fresh("carState", now, 500_000_000) else None
    drive = self.sm["selfdriveState"] if self.fresh("selfdriveState", now, 500_000_000) else None
    control = self.sm["carControl"] if self.fresh("carControl", now, 500_000_000) else None
    speed = max(0., float(car.vEgo)) if car is not None and finite(car.vEgo) else 0.
    yaw = 0.
    if self.fresh("deviceMotion", now, 500_000_000):
      rotation = self.sm["deviceMotion"].angularVelocityDevice
      if rotation.valid and finite(rotation.z) and abs(rotation.z) < 1.:
        yaw = math.degrees(rotation.z)
    fix = self.gps(now)
    position = None
    if fix is not None:
      stamp, gps, is_qcom = fix
      bearing = gps.bearingDeg
      bearing_acc = getattr(gps, "bearingAccuracyDeg", 0)
      if not (finite(bearing) and 0 <= bearing < 360 and finite(bearing_acc) and 0 <= bearing_acc < 180):
        bearing = None
      heading = self.heading(bearing, speed, yaw, now)
      if heading is None and is_qcom and car is not None and finite(car.vEgo) and speed <= 0.1:
        # Let the parked map open north-up before Qualcomm reports a usable course.
        # Leave the heading filter unseeded so the first measured course takes over.
        heading = 0.
        yaw = 0.
      if heading is not None:
        position = (stamp, float(gps.latitude), float(gps.longitude), heading)
    navigation = self.navigation.read()
    nav, route = navigation_state(navigation)
    limit = navigation.get("limit")
    street = ""
    if self.fresh("liveMapDataSP", now, 3_000_000_000):
      map_data = self.sm["liveMapDataSP"]
      street = map_data.roadName[:100]
      if map_data.speedLimitValid and finite(map_data.speedLimit) and map_data.speedLimit > 0:
        limit = map_data.speedLimit
    limit = limit if finite(limit) and limit > 0 else None
    return {
      "mode": mode_of(bool(drive and drive.enabled), bool(drive and drive.experimentalMode),
                      bool(control and control.latActive), bool(control.longActive) if control else None),
      "metric": self.metric, "fix": position, "speed": speed, "yaw_rate": yaw,
      "still_speed": speed if car is not None else None,
      "brake": bool(car and car.brakePressed),
      "blind": (bool(car and car.leftBlindspot), bool(car and car.rightBlindspot)),
      "turn": (bool(car and car.leftBlinker), bool(car and car.rightBlinker)),
      "nav": nav, "route": route, "limit": limit, "street": street,
      "sl": {"src": "map", "pend": None, "psrc": "", "auto": 0} if limit is not None else None,
      "media": media_state(self.media.read()),
    }


def local_tiles(directory):
  def read(key):
    if directory is None or not re.fullmatch(r"\d{1,5}/\d{1,5}", key):
      return None
    x, y = key.split("/")
    try:
      path = directory / x / f"{y}.sprt"
      with path.open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
      if len(raw) <= 2 * 1024 * 1024 and road_tile_version(raw) is not None:
        return raw
    except OSError:
      pass
    return None

  return read


def main():
  """Manager entry point. The Civic discovers the feed on the local network."""
  from openpilot.common.params import Params

  run(None, DATA_DIR / "tiles", DATA_DIR / "navigation.json", None, Params().get_bool("IsMetric"))


def run(peer, tiles_dir, navigation, media, metric):
  from openpilot.cereal import messaging

  reader = NrdrReader(messaging.SubMaster(list(SERVICES)), navigation, media, metric)
  shutdown = threading.Event()
  for signum in (signal.SIGINT, signal.SIGTERM):
    signal.signal(signum, lambda *_: shutdown.set())

  def log(event, **fields):
    print(json.dumps({"event": event, **fields}), flush=True)

  provider = None
  token = os.environ.get("MAPBOX_ACCESS_TOKEN")
  if token:
    provider = TrafficTiles(token=lambda: token, log=log)
  feed = HeadUnitFeed(read=reader, tiles=local_tiles(tiles_dir),
                      traffic=provider, log=log, peer_ip=peer).start()
  try:
    shutdown.wait()
  finally:
    feed.close()


def cli():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--peer", help="Civic IPv4 address. Restricts which HU may subscribe.")
  parser.add_argument("--tiles-dir", type=Path)
  parser.add_argument("--navigation-file", type=Path)
  parser.add_argument("--media-file", type=Path)
  parser.add_argument("--imperial", action="store_true")
  args = parser.parse_args()
  run(args.peer, args.tiles_dir, args.navigation_file, args.media_file, not args.imperial)

if __name__ == "__main__":
  cli()
