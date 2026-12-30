"""The selfdrived.not_running_filter hook site must fire right after selfdrived computes
not_running (and after its process_not_running cloudlog), before processNotRunning is
decided. The filtered set drives only that decision: not_running_prev and the upstream
cloudlog keep the full set. When the filtered set is empty the camera checks run again.
The call site validates the result: anything that is not a set/frozenset subset of the
input means the full set."""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.selfdrive.plugins.hooks import hooks
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.tests.test_events_filter_hook import make_fake_selfdrived

EventName = log.OnroadEvent.EventName
HOOK = 'selfdrived.not_running_filter'
PLUGIN = 'test-nr-filter'


def make_selfdrived(down, camera_alive=True):
  """Fake selfdrived with the given process names shouldBeRunning but not running."""
  s = make_fake_selfdrived()
  names = sorted(down) + ['controlsd']
  procs = s.sm['managerState'].init('processes', len(names))
  for p, name in zip(procs, names, strict=True):
    p.name = name
    p.shouldBeRunning = True
    p.running = name not in down
  s.sm.recv_frame['managerState'] = 1
  if not camera_alive:
    s.camera_packets = ['roadCameraState']
    s.sm.all_alive = lambda service_list=None: service_list != s.camera_packets
  return s


def run_update(s):
  SelfdriveD.update_events(s, car.CarState.new_message(canValid=True))


class TestNotRunningFilterHook:
  def teardown_method(self):
    hooks.unregister(HOOK, PLUGIN)

  def test_hook_filters_before_event(self):
    seen = {}

    def cb(current):
      seen['arg'] = current
      return current - {'loggerd'}

    hooks.register(HOOK, PLUGIN, cb)
    s = make_selfdrived({'loggerd'})
    run_update(s)

    assert seen['arg'] == frozenset({'loggerd'})
    assert EventName.processNotRunning not in s.events.events

  def test_mixed_set_keeps_event(self):
    hooks.register(HOOK, PLUGIN, lambda current: current - {'loggerd'})
    s = make_selfdrived({'loggerd', 'modeld'})
    run_update(s)
    assert EventName.processNotRunning in s.events.events

  def test_filtered_empty_runs_camera_checks(self):
    hooks.register(HOOK, PLUGIN, lambda current: current - {'loggerd'})
    s = make_selfdrived({'loggerd'}, camera_alive=False)
    run_update(s)
    assert EventName.processNotRunning not in s.events.events
    assert EventName.cameraMalfunction in s.events.events

  def test_hook_exception_keeps_upstream_behaviour(self):
    def boom(current):
      raise RuntimeError("plugin bug")

    hooks.register(HOOK, PLUGIN, boom)
    s = make_selfdrived({'loggerd'})
    run_update(s)
    assert EventName.processNotRunning in s.events.events

  def test_no_callback_is_upstream(self):
    s = make_selfdrived({'loggerd'}, camera_alive=False)
    run_update(s)
    assert EventName.processNotRunning in s.events.events
    # upstream skips the camera checks while processNotRunning is set
    assert EventName.cameraMalfunction not in s.events.events

  def test_none_return_keeps_event(self):
    hooks.register(HOOK, PLUGIN, lambda current: None)
    s = make_selfdrived({'loggerd'})
    run_update(s)
    assert EventName.processNotRunning in s.events.events

  def test_superset_return_ignored(self):
    hooks.register(HOOK, PLUGIN, lambda current: frozenset(current | {'modeld'}))
    s = make_selfdrived({'loggerd'})
    run_update(s)
    # rejected: the original set {'loggerd'} is used, and it still blocks
    assert EventName.processNotRunning in s.events.events
    assert s.not_running_prev == {'loggerd'}

  def test_wrong_type_return_ignored(self):
    # a wrong-typed result (list) is also rejected, not treated as an empty set
    hooks.register(HOOK, PLUGIN, lambda current: [])
    s = make_selfdrived({'loggerd'})
    run_update(s)
    assert EventName.processNotRunning in s.events.events

  def test_callback_cannot_mutate_prev(self):
    seen = {}

    def cb(current):
      seen['type'] = type(current)
      return current - {'loggerd'}

    hooks.register(HOOK, PLUGIN, cb)
    s = make_selfdrived({'loggerd', 'encoderd'})
    run_update(s)

    assert seen['type'] is frozenset
    assert s.not_running_prev == {'loggerd', 'encoderd'}
