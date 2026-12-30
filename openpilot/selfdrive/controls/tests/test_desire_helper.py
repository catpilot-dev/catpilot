"""desire.lane_change_confirm: a plugin may start a lane change without the driver's steering press.

Only an explicit True counts, only in preLaneChange, and it never overrides a blind spot, a missing blinker, a low speed
or inactive steering control. No plugin, a raising plugin or any other value must leave upstream's behaviour."""
import itertools

import numpy as np
import pytest

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib import desire_helper as dh_mod
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_SPEED_MIN, DesireHelper
from openpilot.selfdrive.plugins.hooks import HookRegistry

HOOK = 'desire.lane_change_confirm'
OFF, PRE, STARTING = log.LaneChangeState.off, log.LaneChangeState.preLaneChange, log.LaneChangeState.laneChangeStarting
FAST = 80 * CV.KPH_TO_MS


def CS(left=False, right=False, v=FAST, torque=0, pressed=None, left_bs=False, right_bs=False):
  m = car.CarState.new_message()
  m.vEgo = v
  m.leftBlinker, m.rightBlinker = left, right
  m.steeringTorque = float(torque)
  m.steeringPressed = bool(torque) if pressed is None else pressed
  m.leftBlindspot, m.rightBlindspot = left_bs, right_bs
  return m


def helper(monkeypatch, callback=None):
  """A DesireHelper on its own registry, with `callback` as the only plugin. The start-up call is dropped from the record."""
  reg = HookRegistry()
  reg._loaded = True
  if callback is not None:
    reg.register(HOOK, 'test', callback)
  monkeypatch.setattr(dh_mod, 'hooks', reg, raising=False)
  return DesireHelper()


def run(dh, steps):
  """steps: (carstate, lateral_active, lane_change_prob) -> [(state, direction, desire)]"""
  out = []
  for cs, lat, prob in steps:
    dh.update(cs, lat, prob)
    out.append((dh.lane_change_state, dh.lane_change_direction, dh.desire))
  return out


def raising(*a):
  raise RuntimeError("plugin failed")


# Every way a plugin can fail to say an explicit True.
NOT_TRUE = {
  'no plugin': None,
  'raises': raising,
  'False': lambda *a: False,
  'None': lambda *a: None,
  '1': lambda *a: 1,
  '1.0': lambda *a: 1.0,
  'text': lambda *a: 'True',
  'numpy True': lambda *a: np.True_,
  'list': lambda *a: [True],
}


@pytest.fixture(params=NOT_TRUE.values(), ids=NOT_TRUE.keys())
def stock(request, monkeypatch):
  return helper(monkeypatch, request.param)


def states(out):
  return [s for s, _, _ in out]


LEFT, RIGHT, NONE = log.LaneChangeDirection.left, log.LaneChangeDirection.right, log.LaneChangeDirection.none
D_LEFT, D_RIGHT, D_NONE = log.Desire.laneChangeLeft, log.Desire.laneChangeRight, log.Desire.none


class TestStockWithoutAnExplicitTrue:
  @pytest.mark.parametrize("left", [True, False])
  def test_button_starts_the_change(self, stock, left):
    b = {'left': left, 'right': not left}
    d, desire = (LEFT, D_LEFT) if left else (RIGHT, D_RIGHT)
    out = run(stock, [(CS(), True, 0.)] + [(CS(**b), True, 0.)] * 3 + [(CS(**b, torque=1 if left else -1), True, 0.)] +
              [(CS(**b), True, 0.5)] * 3)
    assert out == [(OFF, NONE, D_NONE)] + [(PRE, d, D_NONE)] * 3 + [(STARTING, d, desire)] * 4

  def test_button_to_the_other_side_does_not(self, stock):
    assert states(run(stock, [(CS(left=True), True, 0.), (CS(left=True, torque=-1), True, 0.)])) == [PRE, PRE]

  def test_blinker_alone_waits(self, stock):
    out = run(stock, [(CS(left=True), True, 0.)] * 100 + [(CS(), True, 0.)])
    assert out == [(PRE, LEFT, D_NONE)] * 100 + [(OFF, NONE, D_NONE)]

  def test_blindspot_holds_the_button(self, stock):
    out = run(stock, [(CS(right=True, right_bs=True), True, 0.), (CS(right=True, right_bs=True, torque=-1), True, 0.),
                      (CS(right=True, torque=-1), True, 0.)])
    assert states(out) == [PRE, PRE, STARTING]

  def test_low_speed_never_enters(self, stock):
    slow = LANE_CHANGE_SPEED_MIN - 0.1
    out = run(stock, [(CS(left=True, v=slow), True, 0.), (CS(left=True, v=slow, torque=1), True, 0.)])
    assert out == [(OFF, NONE, D_NONE)] * 2

  def test_change_ends_and_returns_to_waiting(self, stock):
    n = round(dh_mod.LANE_CHANGE_START_TIME / DT_MDL)
    out = run(stock, [(CS(left=True), True, 0.), (CS(left=True, torque=1), True, 0.)] + [(CS(left=True), True, 0.)] * (n + 2))
    assert states(out)[:n] == [PRE] + [STARTING] * (n - 1)
    assert states(out)[-1] == PRE


class TestExplicitTrue:
  @pytest.mark.parametrize("left", [True, False])
  def test_starts_in_the_blinker_direction(self, monkeypatch, left):
    dh = helper(monkeypatch, lambda *a: True)
    out = run(dh, [(CS(left=left, right=not left), True, 0.)] * 2)
    want = (LEFT, D_LEFT) if left else (RIGHT, D_RIGHT)
    assert out == [(PRE, want[0], D_NONE), (STARTING, *want)]

  def test_nothing_without_a_blinker(self, monkeypatch):
    dh = helper(monkeypatch, lambda *a: True)
    assert run(dh, [(CS(), True, 0.)] * 10) == [(OFF, NONE, D_NONE)] * 10

  def test_nothing_with_hazard_lights(self, monkeypatch):
    dh = helper(monkeypatch, lambda *a: True)
    assert states(run(dh, [(CS(left=True, right=True), True, 0.)] * 10)) == [OFF] * 10

  def test_blinker_off_or_hazards_in_the_same_frame_win(self, monkeypatch):
    for last in (CS(), CS(left=True, right=True)):
      dh = helper(monkeypatch, lambda *a: True)
      assert states(run(dh, [(CS(left=True), True, 0.), (last, True, 0.)])) == [PRE, OFF]

  def test_nothing_below_the_stock_speed(self, monkeypatch):
    dh = helper(monkeypatch, lambda *a: True)
    slow = LANE_CHANGE_SPEED_MIN - 0.1
    assert states(run(dh, [(CS(left=True, v=slow), True, 0.)] * 5)) == [OFF] * 5
    dh = helper(monkeypatch, lambda *a: True)
    assert states(run(dh, [(CS(left=True), True, 0.), (CS(left=True, v=slow), True, 0.)])) == [PRE, OFF]

  def test_nothing_without_steering_control(self, monkeypatch):
    dh = helper(monkeypatch, lambda *a: True)
    assert states(run(dh, [(CS(left=True), False, 0.)] * 5)) == [OFF] * 5
    dh = helper(monkeypatch, lambda *a: True)
    assert states(run(dh, [(CS(left=True), True, 0.), (CS(left=True), False, 0.)])) == [PRE, OFF]

  @pytest.mark.parametrize("left", [True, False])
  def test_waits_for_the_blind_spot(self, monkeypatch, left):
    b = {'left': left, 'right': not left}
    dh = helper(monkeypatch, lambda *a: True)
    out = run(dh, [(CS(**b, left_bs=left, right_bs=not left), True, 0.)] * 5 + [(CS(**b), True, 0.)])
    assert states(out) == [PRE] * 5 + [STARTING]

  def test_no_effect_on_a_running_change(self, monkeypatch):
    """Same sequence as a button-started change without the plugin."""
    steps = [(CS(left=True), True, 0.), (CS(left=True, torque=1), True, 0.)] + [(CS(left=True), True, 0.5)] * 30 + [(CS(), True, 0.)] * 3
    say = {'n': 0}

    def only_while_running(cur, cs, lat):
      say['n'] += 1
      return say['n'] > 4   # start-up call, preLaneChange, start, first running frame
    assert run(helper(monkeypatch, only_while_running), steps) == run(helper(monkeypatch), steps)

  def test_one_true_starts_one_change(self, monkeypatch):
    calls = {'n': 0}

    def once(cur, cs, lat):
      calls['n'] += 1
      return calls['n'] == 4
    dh = helper(monkeypatch, once)
    out = states(run(dh, [(CS(left=True), True, 0.)] * 60))
    assert out[:3] == [PRE, PRE, STARTING]
    assert out[-1] == PRE and sum(a == PRE and b == STARTING for a, b in itertools.pairwise(out)) == 1


class TestCallContract:
  def test_called_on_every_update_with_the_live_inputs(self, monkeypatch):
    """The plugin counts time in this hook: a skipped call in any state would shift its clock."""
    seen = []
    dh = helper(monkeypatch, lambda cur, cs, lat: seen.append((cur, cs.leftBlinker, cs.vEgo, lat)) or False)
    seen.clear()
    steps = [(CS(v=5.), False, 0.), (CS(v=6.), True, 0.), (CS(left=True, v=20.), True, 0.), (CS(left=True, v=21., torque=1), True, 0.),
             (CS(left=True, v=22.), True, 0.5), (CS(v=23.), True, 0.5), (CS(v=24.), False, 0.)]
    run(dh, steps)
    assert seen == [(False, cs.leftBlinker, cs.vEgo, lat) for cs, lat, _ in steps]

  def test_startup_call_is_inert(self, monkeypatch):
    """The constructor loads the plugins before modeld's first frame; that call must not look like a drivable state."""
    seen = []
    dh = helper(monkeypatch, lambda cur, cs, lat: seen.append((cs.leftBlinker, cs.rightBlinker, cs.vEgo, cs.brakePressed, lat)) or True)
    assert seen == [(False, False, 0., False, False)]
    assert (dh.lane_change_state, dh.lane_change_direction, dh.desire) == (OFF, NONE, D_NONE)

  def test_constructor_survives_a_failing_plugin(self, monkeypatch):
    helper(monkeypatch, raising)

  def test_constructor_loads_the_plugins(self, monkeypatch):
    reg = HookRegistry()
    loads = []
    monkeypatch.setattr(reg, '_ensure_loaded', lambda: loads.append(1))
    monkeypatch.setattr(dh_mod, 'hooks', reg, raising=False)
    DesireHelper()
    assert loads == [1]
