import ast
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.pandad import can_speed
from openpilot.selfdrive.pandad.can_speed import (CAN_SPEED_BUS, keep_bus2_speed, parse_can_speed_kbps,
                                                  read_bus2_speed_kbps)

CC = (Path(__file__).with_name("test_can_speed.cc")).read_text()


def _cc_cases():
  """The accepted speeds and the rejected strings of test_can_speed.cc, so both validators share one list."""
  valid = re.search(r"for \(uint16_t v : \{([^}]*)\}\)", CC).group(1)
  invalid = re.search(r"for \(const char \*s : \{(.*)\}\) \{", CC).group(1)
  return ([int(v) for v in valid.split(",")],
          [ast.literal_eval(tok.strip()) for tok in re.findall(r'"(?:[^"\\]|\\.)*"', invalid)])


class TestParse:
  def test_same_cases_as_the_cpp_test(self):
    valid, invalid = _cc_cases()
    assert valid == [10, 20, 50, 100, 125, 250, 500, 1000]
    assert len(invalid) >= 10 and "100\n" in invalid and "" in invalid
    for v in valid:
      assert parse_can_speed_kbps(str(v)) == v
    for s in invalid:
      assert parse_can_speed_kbps(s) is None, repr(s)

  def test_bytes_and_non_ascii_digits(self):
    assert parse_can_speed_kbps(b"100") == 100
    assert parse_can_speed_kbps(b"100\n") is None
    assert parse_can_speed_kbps("１００") is None  # fullwidth digits
    assert parse_can_speed_kbps("١٠٠") is None     # arabic-indic digits
    assert parse_can_speed_kbps(None) is None
    assert parse_can_speed_kbps(100) is None


class FakePanda:
  """Stands in for panda.Panda: connect() sets every bus to 500 like the library does."""
  log: list = []

  def __init__(self, bootstub=False, fail_connect=False, fail_write=False):
    self.bootstub = bootstub
    self.fail_connect = fail_connect
    self.fail_write = fail_write
    self.connect()

  def connect(self, claim=True, wait=False):
    if self.fail_connect:
      raise RuntimeError("no panda")
    for bus in range(3):
      self.set_can_speed_kbps(bus, 500)

  def reconnect(self):
    self.connect(claim=False, wait=True)

  def set_can_speed_kbps(self, bus, speed):
    if self.fail_write and speed != 500:
      raise OSError("usb")
    FakePanda.log.append((bus, speed))


@pytest.fixture
def panda_cls():
  FakePanda.log = []
  cls = type("P", (FakePanda,), {})
  return cls


class TestKeepBus2Speed:
  def test_param_absent_is_stock_no_extra_writes(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: None)
    panda_cls()
    assert panda_cls.log == [(0, 500), (1, 500), (2, 500)]

  def test_param_set_reapplies_bus_2_right_after_the_library_defaults(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    panda_cls()
    assert panda_cls.log == [(0, 500), (1, 500), (2, 500), (CAN_SPEED_BUS, 100)]

  def test_reconnect_goes_through_the_hook(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    p = panda_cls()
    panda_cls.log.clear()
    p.reconnect()
    assert panda_cls.log[-1] == (2, 100)

  def test_param_is_read_before_the_stock_connect(self, panda_cls):
    # keeps the wrong-speed window to the single control transfer between the library's write and ours
    order = []
    stock = panda_cls.connect
    panda_cls.connect = lambda self, *a, **k: (order.append("connect"), stock(self, *a, **k))[1]
    keep_bus2_speed(panda_cls, read=lambda: order.append("read") or 100)
    panda_cls()
    assert order == ["read", "connect"]

  def test_bootstub_is_left_alone(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    panda_cls(bootstub=True)
    assert panda_cls.log == [(0, 500), (1, 500), (2, 500)]

  def test_failed_connect_propagates_and_writes_nothing(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    with pytest.raises(RuntimeError):
      panda_cls(fail_connect=True)
    assert panda_cls.log == []

  def test_write_failure_does_not_break_connect(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    panda_cls(fail_write=True)  # must not raise
    assert (2, 100) not in panda_cls.log

  def test_logs_one_line_when_it_reapplies(self, panda_cls, monkeypatch):
    lines = []
    monkeypatch.setattr(can_speed.cloudlog, "warning", lambda msg, *a: lines.append(msg % a))
    keep_bus2_speed(panda_cls, read=lambda: 100)
    panda_cls()
    assert lines == ["pandad.py: CAN bus 2 speed re-applied to 100 kbps after Panda connect"]

  def test_no_log_when_param_absent_or_write_fails(self, panda_cls, monkeypatch):
    lines = []
    monkeypatch.setattr(can_speed.cloudlog, "warning", lambda msg, *a: lines.append(msg % a))
    monkeypatch.setattr(can_speed.cloudlog, "exception", lambda *a, **k: None)
    keep_bus2_speed(panda_cls, read=lambda: None)
    panda_cls()
    failing = keep_bus2_speed(type("Q", (FakePanda,), {}), read=lambda: 100)
    failing(fail_write=True)
    assert lines == []

  def test_wrapping_twice_is_a_noop(self, panda_cls):
    keep_bus2_speed(panda_cls, read=lambda: 100)
    keep_bus2_speed(panda_cls, read=lambda: 100)
    panda_cls()
    assert panda_cls.log.count((2, 100)) == 1


class TestReadParam:
  def _params(self, monkeypatch, value=None, raises=False):
    class Params:
      def get(self, key):
        assert key == "CanSpeedBus2Kbps"
        if raises:
          raise KeyError(key)
        return value
    monkeypatch.setitem(sys.modules, "openpilot.common.params", SimpleNamespace(Params=Params))

  @pytest.mark.parametrize("raw,want", [("100", 100), (b"100", 100), ("500", 500), (None, None), ("", None), (b"", None),
                                        ("abc", None), ("300", None), ("0100", None), ("100\n", None)])
  def test_values(self, monkeypatch, raw, want):
    self._params(monkeypatch, raw)
    assert read_bus2_speed_kbps() == want

  def test_unreadable_param_is_stock(self, monkeypatch):
    self._params(monkeypatch, raises=True)
    assert read_bus2_speed_kbps() is None

  def test_unimportable_params_is_stock(self, monkeypatch):
    monkeypatch.setitem(sys.modules, "openpilot.common.params", None)
    assert read_bus2_speed_kbps() is None


def test_pandad_py_installs_the_hook():
  src = (Path(__file__).parents[1] / "pandad.py").read_text()
  assert "keep_bus2_speed(Panda)" in src
  assert can_speed.CAN_SPEED_BUS == 2
