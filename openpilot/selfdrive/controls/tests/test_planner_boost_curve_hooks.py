"""planner.curve_speed_enabled: a plugin may switch off upstream's CurveSpeed (speedlimitd: the only
curve-speed owner).

Fail-safe to upstream: with no plugin registered, with the plugin disabled, or when the hook raises
or returns anything but an explicit False, upstream's behaviour stays exactly as is.
The e2e candidate the planner builds is observed on planner.accel_boost.update, the last step on it:
its inputs carry CurveSpeed's effect and its return value is the candidate."""
from types import SimpleNamespace

import pytest

from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, LongitudinalPlanSource
from openpilot.selfdrive.controls.tests.test_vtarget_plumbing import make_sm
from openpilot.selfdrive.plugins.hooks import hooks

CURVE_HOOK = 'planner.curve_speed_enabled'
A_E2E = 0.3
V_EGO, V_CRUISE = 20.0, 30.0
N = 33
T = [10.0 * (i / (N - 1)) ** 2 for i in range(N)]
Personality = log.LongitudinalPersonality


@pytest.fixture(autouse=True)
def clean_hooks():
  saved = (hooks._hooks.pop(CURVE_HOOK, None), hooks._loaded)
  hooks._loaded = True  # no plugin discovery in the unit test
  yield
  hooks._hooks.pop(CURVE_HOOK, None)
  if saved[0] is not None:
    hooks._hooks[CURVE_HOOK] = saved[0]
  hooks._loaded = saved[1]


def run_planner(personality, curve=False, a_cruise=None):
  """Run one planner step. Returns what AccelBoost was given (e2e_in, curve_offset) and returned (ask, the
  planner's e2e candidate), plus the planner. a_cruise presets the jerk-limited cruise candidate, which
  otherwise starts at 0 and wins the first step."""
  CP = car.CarParams.new_message(openpilotLongitudinalControl=True, steerRatio=15.0, wheelbase=2.7,
                                 longitudinalActuatorDelay=0.7)  # BMW's
  planner = LongitudinalPlanner(CP, init_v=V_EGO, init_a=0.0)
  if a_cruise is not None:
    planner.a_cruise = a_cruise
  sm = make_sm(V_EGO, V_CRUISE)
  sm['selfdriveState'].personality = personality
  model = sm['modelV2']
  model.action.desiredAcceleration = A_E2E
  # the plan runs 2 m/s ahead of the current speed: full AccelBoost gate
  model.position.t = T
  model.position.x = [(V_EGO + 2.0) * t for t in T]
  model.velocity.x = [V_EGO] * N
  model.orientationRate.z = [0.2 if curve else 0.0] * N  # 20 m/s * 0.2 rad/s = 4 m/s^2 >= CurveSpeed's 2.8
  seen = []
  upstream_update = planner.accel_boost.update

  def observe(sm, e2e_in, curve_offset):
    ask = upstream_update(sm, e2e_in, curve_offset)
    seen.append(SimpleNamespace(e2e_in=e2e_in, curve_offset=curve_offset, ask=ask, planner=planner))
    return ask
  planner.accel_boost.update = observe
  planner.update(sm)
  assert len(seen) == 1
  return seen[0]


def e2e_ask(personality, curve=False):
  r = run_planner(personality, curve=curve)
  return r.ask, r.planner


def register(hook, fn):
  hooks.register(hook, 'test-plugin', fn)


class TestCurveSpeedHook:
  def test_no_plugin_is_upstream(self):
    ask, planner = e2e_ask(Personality.relaxed, curve=True)
    assert ask < A_E2E  # CurveSpeed's offset (a first step of -0.025 m/s^2 of its -0.5 ramp)
    assert planner.curve_speed.accel_offset < 0.0

  def test_plugin_disables_curve_speed(self):
    register(CURVE_HOOK, lambda enabled, sm: False)
    ask, _ = e2e_ask(Personality.relaxed, curve=True)
    assert ask == pytest.approx(A_E2E)

  def test_plugin_exception_keeps_curve_speed(self):
    base, _ = e2e_ask(Personality.relaxed, curve=True)

    def boom(enabled, sm):
      raise RuntimeError('plugin bug')
    register(CURVE_HOOK, boom)
    assert e2e_ask(Personality.relaxed, curve=True)[0] == pytest.approx(base)

  @pytest.mark.parametrize('bad', [None, 'no', 0.0, [], float('nan')])
  def test_only_an_explicit_false_disables(self, bad):
    base, _ = e2e_ask(Personality.relaxed, curve=True)
    register(CURVE_HOOK, lambda enabled, sm: bad)
    assert e2e_ask(Personality.relaxed, curve=True)[0] == pytest.approx(base)

  def test_curve_offset_reaches_the_ask_and_the_boost_gate(self):
    """The hook switches both uses of the offset: the e2e ask and AccelBoost's gate."""
    r = run_planner(Personality.relaxed, curve=True)
    assert r.curve_offset < 0.0
    assert r.e2e_in == pytest.approx(A_E2E + r.curve_offset)
    register(CURVE_HOOK, lambda enabled, sm: False)
    r = run_planner(Personality.relaxed, curve=True)
    assert r.curve_offset == 0.0
    assert r.e2e_in == pytest.approx(A_E2E)

  def test_disabled_curve_speed_lets_accel_boost_see_a_clear_road(self):
    """With CurveSpeed neutralised the boost is not gated off by a curve offset that no longer applies, and
    the boosted ask is what the planner outputs when e2e is the winning candidate."""
    base, _ = e2e_ask(Personality.aggressive, curve=True)  # upstream: the curve switches the boost off
    register(CURVE_HOOK, lambda enabled, sm: False)
    r = run_planner(Personality.aggressive, curve=True, a_cruise=1.0)  # cruise well above the ask
    assert r.ask > A_E2E + 0.05
    assert r.ask > base
    assert r.planner.mpc.source == LongitudinalPlanSource.e2e
    assert r.planner.output_a_target == r.ask
