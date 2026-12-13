import base64
from collections import deque
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Record
import unittest

from .hu_feed import HeadUnitFeed, cover_id
from .import_htile import convert
from .road_tiles import TileKey, decode_road_tile, world_xy
from .run_feed import NrdrReader, local_tiles
from .traffic_tiles import decode_traffic_payload, encode_traffic_tile


class Socket:
  def __init__(self):
    self.received = deque()
    self.sent = []

  def setblocking(self, _):
    pass

  def recvfrom(self, _):
    if not self.received:
      raise BlockingIOError()
    return self.received.popleft()

  def sendto(self, packet, address):
    self.sent.append((json.loads(packet), address))

  def close(self):
    pass


class Messages:
  def __init__(self, now):
    self.data = {
      "gpsLocationExternal": Record(hasFix=True, latitude=24.81, longitude=-107.39,
                                    bearingDeg=90., bearingAccuracyDeg=2., horizontalAccuracy=4.),
      "carState": Record(vEgo=12., brakePressed=True, leftBlinker=True, rightBlinker=False,
                         leftBlindspot=False, rightBlindspot=True),
      "selfdriveState": Record(enabled=True, experimentalMode=False),
      "liveMapDataSP": Record(speedLimitValid=True, speedLimit=16.67, roadName="Álvaro Obregón"),
      "carControl": Record(latActive=True, longActive=True),
    }
    self.seen = {key: key in self.data for key in
                 (*self.data, "gpsLocation", "deviceMotion")}
    self.valid = self.seen.copy()
    self.logMonoTime = dict.fromkeys(self.seen, now)

  def __getitem__(self, service):
    return self.data[service]

  def update(self, _):
    pass


class Traffic:
  def want(self, _):
    pass

  def current(self, keys):
    return [(keys[0], 1, encode_traffic_tile([], 123))]

  def idle(self):
    pass

  close = idle


class PortsTest(unittest.TestCase):
  def test_optional_peer_filter(self):
    sim = Socket()
    feed = HeadUnitFeed(read=dict, sock=sim, peer_ip="192.168.1.27")
    hello = b'{"v":1,"t":"h"}'
    sim.received.append((hello, ("192.168.1.55", 47312)))
    feed.receive(100.)
    self.assertIsNone(feed.peer)
    sim.received.append((hello, ("192.168.1.27", 47312)))
    feed.receive(101.)
    self.assertEqual(feed.peer, ("192.168.1.27", 47312))

  def test_qcom_pose_with_unreported_horizontal_accuracy(self):
    now = 100_000_000_000
    messages = Messages(now)
    messages.seen["gpsLocationExternal"] = False
    messages.seen["gpsLocation"] = messages.valid["gpsLocation"] = True
    gps = Record(source="qcomdiag", hasFix=True, latitude=24.81, longitude=-107.39,
                 bearingDeg=42., bearingAccuracyDeg=180., horizontalAccuracy=0.)
    messages.data["gpsLocation"] = gps
    car = messages.data["carState"]
    reader = NrdrReader(messages, clock_ns=lambda: now)

    self.assertIsNone(reader()["fix"])  # No measured heading while moving.
    car.vEgo = 0.
    sock = Socket()
    peer = ("192.168.1.27", 47312)
    sock.received.append((b'{"v":1,"t":"h"}', peer))
    feed = HeadUnitFeed(read=reader, sock=sock, broadcasts=lambda: [],
                        clock=lambda: now / 1e9, clock_ns=lambda: now)
    feed.tick()
    pose = next(msg for msg, address in sock.sent if address == peer and msg["t"] == "p")
    self.assertEqual((pose["lat"], pose["lon"], pose["hdg"], pose["spd"]), (24.81, -107.39, 0., 0.))
    self.assertIsNone(reader.heading.heading)

    gps.bearingAccuracyDeg = 5.
    self.assertEqual(reader()["fix"][3], 42.)
    car.vEgo = 12.
    self.assertEqual(reader()["fix"][3], 42.)

    gps.horizontalAccuracy = 101.
    self.assertIsNone(reader()["fix"])
    gps.horizontalAccuracy = 0.
    gps.source = "ublox"
    self.assertIsNone(reader()["fix"])
    gps.source = "qcomdiag"
    messages.logMonoTime["gpsLocation"] = now - 3_000_000_000
    self.assertIsNone(reader()["fix"])
    feed.close()

  def test_nrdr_to_aaroad(self):
    now = [100.]
    sim = Socket()
    peer = ("192.168.1.27", 47312)
    other = ("192.168.1.55", 47312)
    with TemporaryDirectory() as temp:
      root = Path(temp)
      raw_points = ((24810000, -107390000), (24810020, -107390060))
      tile = b"HTL2" + struct.pack("<IBBH", 1, 2, 4, 2) + b"Roma"
      tile += b"".join(struct.pack("<ii", *p) for p in raw_points)
      (root / "first.htile").write_bytes(tile)
      (root / "duplicate.htile").write_bytes(tile)
      self.assertGreater(convert(root, root / "tiles"), 0)
      nav = root / "nav.json"
      nav.write_text(json.dumps({
        "nav": {"type": "turn", "modifier": "left", "distance": 250},
        "route": [[24.81, -107.39], [24.81002, -107.39006]], "congestion": [1, 2],
      }))
      media = root / "media.json"
      cover_url = "https://example.invalid/cover.jpg"
      media.write_text(json.dumps({"status": "paused", "title": "Demo", "durationMs": 90000,
                                   "position": {"ms": 1000, "at": 0}, "artwork": cover_url}))
      reader = NrdrReader(Messages(int(now[0] * 1e9)), nav, media, clock_ns=lambda: int(now[0] * 1e9))
      feed = HeadUnitFeed(read=reader, sock=sim, broadcasts=lambda: ["192.168.1.255"],
                          tiles=local_tiles(root / "tiles"), clock=lambda: now[0],
                          clock_ns=lambda: int(now[0] * 1e9), traffic=Traffic(),
                          cover=lambda url: b"cover fixture")
      hello = json.dumps({"v": 1, "t": "h", "rt": 6, "tq": 1, "have": []}).encode()
      self.assertTrue(feed.tick())
      self.assertEqual([(msg["t"], address) for msg, address in sim.sent],
                       [("b", ("192.168.1.255", 47312))])
      sim.received.append((hello, peer))
      self.assertFalse(feed.tick())
      packets = {msg["t"]: msg for msg, address in sim.sent if address == peer}
      self.assertEqual(set(packets) - {"a"}, {"p", "s", "r", "m", "q"})
      self.assertEqual((packets["p"]["spd"], packets["p"]["tl"], packets["p"]["br"]), (12., 1, 1))
      self.assertEqual(packets["s"]["nav"]["modifier"], "left")
      self.assertEqual(packets["s"]["street"], "Álvaro Obregón")
      self.assertEqual(packets["s"]["limit"], 16.67)
      self.assertEqual(packets["s"]["media"]["status"], "paused")
      self.assertEqual(packets["s"]["pos"], 1000)
      self.assertEqual(packets["r"]["c"], [1, 2])
      tx, ty = map(int, packets["m"]["k"].split("/"))
      self.assertEqual((tx, ty), tuple(map(int, world_xy(24.81, -107.39))))
      decoded = decode_road_tile(TileKey(14, tx, ty), base64.b64decode(packets["m"]["b"]))
      self.assertIsNotNone(decoded)
      self.assertEqual(decode_traffic_payload(base64.b64decode(packets["q"]["b"])), (123, []))
      feed._cover_thread.join(timeout=1)
      feed.tick()
      art = next(msg for msg, address in sim.sent if address == peer and msg["t"] == "a")
      self.assertEqual(art["id"], cover_id(cover_url))
      self.assertEqual(base64.b64decode(art["b"]), b"cover fixture")
      now[0] += 6
      self.assertTrue(feed.tick())
      self.assertIsNone(feed.peer)
      sim.received.append((hello, other))
      self.assertFalse(feed.tick())
      self.assertEqual(feed.peer, other)
      self.assertTrue(any(msg["t"] == "s" and address == other for msg, address in sim.sent))
      feed.close()


if __name__ == "__main__":
  unittest.main()
