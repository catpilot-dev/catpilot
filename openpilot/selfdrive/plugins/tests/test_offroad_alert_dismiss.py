"""catpilot: the offroad alert panel's Close button mutes the alerts shown, persistently (param CatpilotMutedAlerts,
keyed by alert key + text); only a new alert shows. The work happens in offroad_alert_dismiss_probe.py, run in a
fresh interpreter because RAYLIB_BACKEND and the GL-less window are process-global."""
import json
import os
import subprocess
import sys

import pytest

from openpilot.common.basedir import BASEDIR

PROBE = os.path.join(os.path.dirname(__file__), "offroad_alert_dismiss_probe.py")


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
  pytest.importorskip("raylib_nb")
  out = tmp_path_factory.mktemp("alertprobe") / "result.json"
  env = {**os.environ, "PYTHONPATH": BASEDIR}
  env.pop("RAYLIB_BACKEND", None)
  r = subprocess.run([sys.executable, PROBE, str(out)], env=env, capture_output=True, text=True, timeout=180, cwd=BASEDIR)
  assert r.returncode == 0, r.stderr[-3000:]
  return json.loads(out.read_text())


HOME, ALERTS = 0, 2
NONE = {"count": 0, "badge": 0, "state": HOME}
ONE = {"count": 1, "badge": 1, "state": ALERTS}


def test_alert_is_shown_before_close(probe):
  assert probe["initial"] == ONE


def test_close_mutes_clears_badge_and_stays_home(probe):
  assert probe["after_close"] == NONE
  assert probe["after_close_refresh_home"] == NONE
  assert probe["params_untouched"]  # the alert param is owned by other code
  assert probe["muted_persisted"]


def test_same_alert_reput_stays_muted(probe):
  assert probe["same_reput"] == NONE


def test_restart_keeps_alert_muted(probe):
  assert probe["restart_muted"] == NONE


def test_new_text_shows_and_old_text_stays_hidden(probe):
  assert probe["text_changed"] == ONE
  assert probe["old_text_still_hidden"] == NONE


def test_second_new_alert_shows_alone(probe):
  assert probe["new_alert_alone"] == ONE
  assert probe["muted_has_three"] == 3


def test_volatile_extra_does_not_unmute(probe):
  assert probe["volatile_extra_stays_muted"] == NONE


def test_bare_template_alert_is_identified_by_extra(probe):
  assert probe["bare_template_shown"] == 1
  assert probe["bare_template_new_extra_shown"] == 1


def test_corrupt_param_shows_alerts_without_crash(probe):
  assert probe["corrupt"]["count"] == 2  # Offroad_UploadsIgnored + Offroad_TemperatureTooHigh
  assert probe["wrong_shape"]["count"] == 2


def test_muted_set_is_bounded_to_the_64_most_recent(probe):
  assert probe["loaded_len"] == 64
  assert probe["bound_len"] == 64
  assert probe["bound_keeps_recent"] and probe["bound_dropped_oldest"]


def test_snooze_does_not_mute(probe):
  assert probe["snooze_returns_home_without_dismissing"]
