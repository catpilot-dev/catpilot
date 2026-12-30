"""UI hook contract on raylib_nb: the real layouts, rendered headless on the CPU backend, call every UI hook
with the objects plugins expect, and gui_app exposes the CPU frame (screen_frame) and set_target_fps.

The work happens in ui_hooks_probe.py, run in a fresh interpreter because RAYLIB_BACKEND and the GL-less
window are process-global."""
import json
import os
import subprocess
import sys

import pytest

from openpilot.common.basedir import BASEDIR

PROBE = os.path.join(os.path.dirname(__file__), "ui_hooks_probe.py")


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
  raylib_nb = pytest.importorskip("raylib_nb")
  assert raylib_nb
  out = tmp_path_factory.mktemp("uiprobe") / "result.json"
  env = {**os.environ, "PYTHONPATH": BASEDIR}
  env.pop("RAYLIB_BACKEND", None)
  r = subprocess.run([sys.executable, PROBE, str(out)], env=env, capture_output=True, text=True, timeout=180, cwd=BASEDIR)
  assert r.returncode == 0, r.stderr[-3000:]
  return json.loads(out.read_text())


def test_every_ui_hook_is_called_with_the_expected_object(probe):
  seen = probe["seen"]
  assert seen["main_extend"] == ["MainLayout"]
  assert seen["home_extend"] == ["HomeLayout"]
  assert seen["settings_extend"] == ["SettingsLayout"]
  assert seen["network_settings_extend"] == ["NetworkUI"]
  assert seen["software_settings_extend"] == ["SoftwareLayout"]
  assert len(seen["state_tick"]) >= 2
  assert "carState" in seen["state_subscriptions"][0]
  assert seen["hud_set_speed_override"] == [[100, False]]  # (set speed, is_metric)
  assert seen["render_overlay"] == [[True, True]]  # a positive content rect


def test_pre_and_post_end_drawing_wrap_every_frame(probe):
  assert probe["rendered_frames"] == 3
  assert probe["order"][:4] == ["pre", "post", "pre", "post"]


def test_screen_frame_is_the_cpu_framebuffer(probe):
  # (height, width, 4) uint8 RGBA, readable in ui.post_end_drawing
  assert len(probe["frames"]) >= 2
  for shape, dtype, _ in probe["frames"]:
    assert dtype == "uint8"
    assert len(shape) == 3 and shape[2] == 4 and shape[0] > 0 and shape[1] > 0
  assert probe["screen_is_cpu_framebuffer"]


def test_home_widgets_fill_the_columns(probe):
  assert probe["left_shown"] == 1 and probe["right_shown"] == 1
  assert probe["left_rendered"] == 1 and probe["right_rendered"] == 1
  # the experimental-mode button is gone: the plugin's right widget owns the whole column
  assert probe["right_size"][1] == probe["right_column_height"]


def test_eco_badge_tap_calls_the_plugins_callback(probe):
  assert probe["eco_count"] == 2
  assert probe["badge_tap_calls_callback"]
  assert probe["off_badge_tap_ignored"]


def test_settings_panels_and_default_panel(probe):
  assert probe["seen"]["add_panel_key"] == [5]  # PanelType.DEVELOPER is 4: plugin panels start after it
  assert probe["default_panel_is_plugin"]  # ui.main_extend runs before the default is set, so it sticks
  assert probe["gear_opens_plugin_panel"]


def test_overlay_zones_suppress_the_sidebar_toggle(probe):
  assert probe["render_overlay_called"]
  assert probe["tap_in_zone_suppressed"]
  assert probe["tap_outside_zone_toggles"]


def test_removed_upstream_apis_have_no_call_site(probe):
  assert probe["no_exp_hook_site"]
  assert probe["no_user_interacting"]


def test_set_target_fps(probe):
  assert probe["target_fps"] == 30
