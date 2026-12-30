"""car.post_fingerprint: fires from Car.__init__ after fingerprinting and before FirmwareQueryDone is set.

pandad keeps ELM327 safety (diagnostic frames allowed on bus 0) until FirmwareQueryDone is written, so this is the
window for start-up diagnostics. The hook is a side-effect hook: result ignored, a raising callback never blocks start.
Not called when CI is injected (replay / tests)."""
from types import SimpleNamespace

from opendbc.car import structs

from openpilot.selfdrive.car import card as card_mod
from openpilot.selfdrive.plugins.hooks import HookRegistry


class FakeParams:
  def __init__(self, events):
    self.events = events

  def get_bool(self, key):
    return False

  def get(self, key, return_default=False):
    return None

  def put(self, key, val, block=False):
    pass

  def put_bool(self, key, val, block=False):
    self.events.append(('put_bool', key, val))


def setup(monkeypatch, registry, events):
  cp = structs.CarParams()
  cp.carFingerprint = 'MOCK'
  ci = SimpleNamespace(CP=cp, CC=None, CS=None)
  ri = SimpleNamespace()

  def fake_get_car(*args):
    events.append(('get_car', len(args)))
    return ci

  fake_msg = SimpleNamespace(
    sub_sock=lambda *a, **k: object(),
    SubMaster=lambda *a, **k: SimpleNamespace(),
    PubMaster=lambda *a, **k: SimpleNamespace(sock={'sendcan': object()}),
    recv_one_retry=lambda sock: SimpleNamespace(can=[object()]),
  )
  monkeypatch.setattr(card_mod, 'messaging', fake_msg)
  monkeypatch.setattr(card_mod, 'Params', lambda: FakeParams(events))
  monkeypatch.setattr(card_mod, 'get_car', fake_get_car)
  monkeypatch.setattr(card_mod, 'interfaces', {'MOCK': SimpleNamespace(RadarInterface=lambda cp: ri)})
  registry._loaded = True
  monkeypatch.setattr(card_mod, 'hooks', registry)
  return ci, ri


def test_hook_fires_before_firmware_query_done(monkeypatch):
  events = []
  reg = HookRegistry()
  calls = []

  def cb(default, CP, can_recv, can_send):
    events.append(('hook',))
    calls.append((default, CP, can_recv, can_send))

  reg.register('car.post_fingerprint', 'diag', cb)
  ci, _ = setup(monkeypatch, reg, events)
  c = card_mod.Car()

  assert len(calls) == 1
  default, CP, can_recv, can_send = calls[0]
  assert default is None
  assert CP is ci.CP
  assert (can_recv, can_send) == tuple(c.can_callbacks)
  assert events.index(('hook',)) < events.index(('put_bool', 'FirmwareQueryDone', True))
  assert events.index(('get_car', 6)) < events.index(('hook',))


def test_hook_not_called_with_injected_CI(monkeypatch):
  events = []
  reg = HookRegistry()
  calls = []
  reg.register('car.post_fingerprint', 'diag', lambda *a: calls.append(a))
  ci, ri = setup(monkeypatch, reg, events)
  card_mod.Car(CI=ci, RI=ri)
  assert calls == []
  assert ('put_bool', 'FirmwareQueryDone', True) not in events


def test_hook_exception_does_not_block_start(monkeypatch):
  events = []
  reg = HookRegistry()

  def boom(default, CP, can_recv, can_send):
    raise RuntimeError("plugin bug")

  reg.register('car.post_fingerprint', 'bad', boom)
  setup(monkeypatch, reg, events)
  card_mod.Car()
  assert ('put_bool', 'FirmwareQueryDone', True) in events
