"""car.v_cruise_update / car.v_cruise_updated: hooks around the set-speed step in card.py.

The pre hook may seed the helper's set speed before the stock button logic runs (a button press then steps from
the seeded value); the post hook sees the stock result. Results are ignored, callbacks mutate the helper."""
from types import SimpleNamespace

from opendbc.car.structs import car

from openpilot.selfdrive.car import card as card_mod
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.plugins.hooks import HookRegistry

ButtonType = car.CarState.ButtonEvent.Type


def make_card(monkeypatch, registry, enabled=True, prev_enabled=True, v_cruise=80):
  c = card_mod.Car.__new__(card_mod.Car)
  c.v_cruise_helper = VCruiseHelper(SimpleNamespace(pcmCruise=False))
  c.v_cruise_helper.v_cruise_kph = c.v_cruise_helper.v_cruise_cluster_kph = v_cruise
  c.sm = {'carControl': SimpleNamespace(enabled=enabled)}
  c.CC_prev = SimpleNamespace(enabled=prev_enabled)
  c.CS_prev = car.CarState.new_message()
  c.is_metric = True
  c.initial_cruise_speed = 40
  registry._loaded = True
  monkeypatch.setattr(card_mod, 'hooks', registry)
  return c


def press_cycle(c):
  """One accelCruise press (down edge, then release): the stock step happens on the release tick."""
  outs = []
  for pressed in (True, False):
    CS = car.CarState.new_message()
    CS.cruiseState.available = True
    ev = CS.init('buttonEvents', 1)
    ev[0].type = ButtonType.accelCruise
    ev[0].pressed = pressed
    outs.append(c._update_v_cruise(CS))
  return outs


def test_pre_hook_seed_then_button_step(monkeypatch):
  reg = HookRegistry()
  reg.register('car.v_cruise_update', 'seeder', lambda d, helper, CS, en, prev: setattr(helper, 'v_cruise_kph', 88)
               or setattr(helper, 'v_cruise_cluster_kph', 88))
  c = make_card(monkeypatch, reg)
  CS = press_cycle(c)[-1]
  assert CS.vCruise == 89
  assert CS.vCruiseCluster == 89


def test_post_hook_sees_stock_result(monkeypatch):
  reg = HookRegistry()
  seen = []
  reg.register('car.v_cruise_updated', 'spy', lambda d, helper, CS, en, prev: seen.append((helper.v_cruise_kph, en, prev)))
  c = make_card(monkeypatch, reg, v_cruise=80)
  press_cycle(c)
  assert seen == [(80, True, True), (81, True, True)]


def test_post_hook_can_amend_set_speed(monkeypatch):
  reg = HookRegistry()
  reg.register('car.v_cruise_updated', 'amend', lambda d, helper, CS, en, prev: setattr(helper, 'v_cruise_kph', 70))
  c = make_card(monkeypatch, reg)
  CS = car.CarState.new_message()
  CS.cruiseState.available = True
  assert c._update_v_cruise(CS).vCruise == 70


def test_no_callback_no_change(monkeypatch):
  c = make_card(monkeypatch, HookRegistry())
  CS = press_cycle(c)[-1]
  assert CS.vCruise == 81


def test_hooks_get_pre_state_flags(monkeypatch):
  reg = HookRegistry()
  seen = []
  reg.register('car.v_cruise_update', 'spy', lambda d, helper, CS, en, prev: seen.append((en, prev)))
  c = make_card(monkeypatch, reg, enabled=True, prev_enabled=False)
  c._update_v_cruise(car.CarState.new_message())
  assert seen == [(True, False)]


def test_raising_pre_hook_leaves_stock_behaviour(monkeypatch):
  reg = HookRegistry()
  def boom(d, helper, CS, en, prev):
    raise RuntimeError("plugin bug")
  reg.register('car.v_cruise_update', 'bad', boom)
  c = make_card(monkeypatch, reg)
  assert press_cycle(c)[-1].vCruise == 81
