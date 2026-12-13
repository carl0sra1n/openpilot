"""Convert existing local HTL1 / HTL2 offline maps to StarPilot SPRT v6."""

import argparse
from collections import defaultdict
import math
from pathlib import Path
import struct

import numpy as np

from .road_tiles import EXTENT, MAJOR, MAJOR_RAIL, MOTORWAY, STREET, encode_road_tile, world_xy

ROAD_CLASSES = {1: MOTORWAY, 2: MAJOR, 3: STREET, 4: STREET}


def ways(path):
  data = path.read_bytes()
  magic, count = struct.unpack_from("<4sI", data)
  if magic not in (b"HTL1", b"HTL2"):
    raise ValueError(f"{path}: unsupported tile format")
  offset = 8
  for _ in range(count):
    if magic == b"HTL2":
      kind, length, points = struct.unpack_from("<BBH", data, offset)
      offset += 4
      name = data[offset:offset + length].decode("utf-8", "ignore")
      offset += length
    else:
      kind, points = struct.unpack_from("<BH", data, offset)
      offset += 3
      name = ""
    coords = tuple(
      (lat / 1e6, lon / 1e6)
      for lat, lon in struct.iter_unpack("<ii", data[offset:offset + points * 8])
    )
    offset += points * 8
    if len(coords) != points:
      raise ValueError(f"{path}: truncated geometry")
    if kind in ROAD_CLASSES or kind == 5:
      yield kind, name, coords
  if offset != len(data):
    raise ValueError(f"{path}: unexpected trailing data")


def cut_segment(a, b, x, y):
  start, end = 0., 1.
  for left, right, minimum in zip(a, b, (x, y)):
    delta = right - left
    if not delta:
      if not minimum <= left <= minimum + 1:
        return None
      continue
    low, high = sorted(((minimum - left) / delta, (minimum + 1 - left) / delta))
    start, end = max(start, low), min(end, high)
  if start >= end:
    return None
  line = np.array([
    [round(EXTENT * (a[0] + f * (b[0] - a[0]) - x)),
     round(EXTENT * (a[1] + f * (b[1] - a[1]) - y))]
    for f in (start, end)
  ], dtype=np.int32)
  return None if np.array_equal(line[0], line[1]) else line


def convert(inputs, output):
  roads = defaultdict(lambda: defaultdict(list))
  names = defaultdict(lambda: defaultdict(list))
  rails = defaultdict(list)
  seen = set()
  for path in sorted(inputs.glob("*.htile")):
    for kind, name, coords in ways(path):
      # Older maps repeat an entire way in each containing HTL tile.
      identity = (kind, name, coords)
      if identity in seen:
        continue
      seen.add(identity)
      points = [world_xy(*point) for point in coords]
      for a, b in zip(points, points[1:]):
        for x in range(math.floor(min(a[0], b[0])), math.floor(max(a[0], b[0])) + 1):
          for y in range(math.floor(min(a[1], b[1])), math.floor(max(a[1], b[1])) + 1):
            line = cut_segment(a, b, x, y)
            if line is None:
              continue
            key = x, y
            if kind == 5:
              rails[key].append((line, MAJOR_RAIL))
            else:
              road_class = ROAD_CLASSES[kind]
              roads[key][road_class].append(line)
              names[key][road_class].append(name)
  keys = roads.keys() | rails.keys()
  for x, y in sorted(keys):
    dest = output / str(x) / f"{y}.sprt"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(encode_road_tile(roads[x, y], names[x, y], rails=rails[x, y]))
  return len(keys)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("inputs", type=Path)
  parser.add_argument("output", type=Path)
  args = parser.parse_args()
  count = convert(args.inputs, args.output)
  if not count:
    parser.error("No road tiles produced")
  print(f"Converted {count} SPRT tiles")


if __name__ == "__main__":
  main()
