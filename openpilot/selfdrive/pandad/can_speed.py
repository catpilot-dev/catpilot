"""Optional CAN bus 2 speed (param CanSpeedBus2Kbps), Python side.

Mirror of can_speed.h, which pandad.cc uses. Python `Panda()` connects (pandad.py: the start-up
health loop, panda_ready()) set every bus to 500 kbit/s; with the param set that would put bus 2
back on 500 on a live K-CAN until native pandad connects. keep_bus2_speed() re-applies the param
right after every connect. Param absent or invalid = stock: no control write at all.
"""
import re
from functools import wraps

from openpilot.common.swaglog import cloudlog

CAN_SPEED_BUS = 2
# Speeds the panda accepts (kbps). Anything else is rejected, never rounded.
VALID_CAN_SPEEDS_KBPS = (10, 20, 50, 100, 125, 250, 500, 1000)
_PLAIN_DECIMAL = re.compile(r"[0-9]{1,4}")  # no sign, whitespace, trailing junk (fullmatch: not even "\n")


def parse_can_speed_kbps(value) -> int | None:
  if isinstance(value, bytes):
    value = value.decode("utf-8", "replace")
  if not isinstance(value, str) or value[:1] == "0" or not _PLAIN_DECIMAL.fullmatch(value):
    return None
  kbps = int(value)
  return kbps if kbps in VALID_CAN_SPEEDS_KBPS else None


def read_bus2_speed_kbps() -> int | None:
  """The configured bus 2 speed, or None (param absent/invalid/unreadable = never touch the bus)."""
  try:
    from openpilot.common.params import Params
    raw = Params().get("CanSpeedBus2Kbps")
  except Exception:
    return None  # e.g. UnknownKeyName on a tree without the key
  if not raw:
    return None
  kbps = parse_can_speed_kbps(raw)
  if kbps is None:
    cloudlog.warning("ignoring invalid CanSpeedBus2Kbps param")
  return kbps


def keep_bus2_speed(panda_cls, read=read_bus2_speed_kbps):
  """Wrap panda_cls.connect (also used by reconnect()) so bus 2 gets the param speed right after the
  library set all buses to its default. The param is read BEFORE the stock connect, so the window at
  the wrong speed is just the one control transfer between the library's bus-2 write and ours."""
  stock_connect = panda_cls.connect
  if getattr(stock_connect, "keeps_bus2_speed", False):
    return panda_cls  # already wrapped

  @wraps(stock_connect)
  def connect(self, *args, **kwargs):
    kbps = read()
    ret = stock_connect(self, *args, **kwargs)
    if kbps is not None and not getattr(self, "bootstub", False):
      try:
        self.set_can_speed_kbps(CAN_SPEED_BUS, kbps)
        cloudlog.warning("pandad.py: CAN bus 2 speed re-applied to %d kbps after Panda connect", kbps)
      except Exception:
        # the native pandad applies it again (connect + per-tick enforcement); never break the connect
        cloudlog.exception("pandad.bus2_speed_failed")
    return ret

  connect.keeps_bus2_speed = True
  panda_cls.connect = connect
  return panda_cls
