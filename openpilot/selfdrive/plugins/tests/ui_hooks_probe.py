"""Run by test_ui_hooks_raylib_nb.py in a fresh interpreter: builds the real UI layouts on raylib_nb's headless
(CPU) backend, registers a fake plugin on every UI hook, renders frames and prints what each hook saw as JSON.

Assets are LFS pointers in a plain checkout, so textures are replaced by blank ones; fonts fall back to
raylib's default. Nothing here depends on the artwork."""
import json
import os
import sys

os.environ["RAYLIB_BACKEND"] = "headless"
os.environ["BIG"] = "1"

import numpy as np
import raylib_nb as rl

from openpilot.system.ui.lib import application as app


def blank_texture(self, asset_path, width=None, height=None, *args, **kwargs):
  return rl.load_texture_from_image(rl.gen_image_color(int(width or 8), int(height or 8), rl.BLANK))


app.GuiApplication.texture = blank_texture
gui_app = app.gui_app
gui_app.init_window("UI")

from openpilot.selfdrive.plugins.hooks import hooks

hooks._loaded = True  # no plugin discovery: register the fake plugin by hand
seen: dict = {}
order: list[str] = []


def note(name, value=True):
  seen.setdefault(name, []).append(value)


class Widget:
  """What a plugin puts on the home screen: anything with show_event/render."""
  def __init__(self, name):
    self.name, self.shown, self.rendered = name, 0, []

  def show_event(self):
    self.shown += 1

  def render(self, rect):
    self.rendered.append((rect.width, rect.height))


left, right = Widget("left"), Widget("right")
ticks = []
frames = []


def home_extend(_, home):
  note("home_extend", type(home).__name__)
  home.set_left_widget(left)
  home.set_right_widget(right)
  home.set_plugins_callback(lambda: note("plugins_callback"))
  home.set_eco_update_checker(lambda: 2)


driving_key = []


def main_extend(_, main):
  note("main_extend", type(main).__name__)
  driving_key.append(main._settings_layout.add_panel("Driving", Widget("driving"), enabled_fn=lambda: True))
  main.set_default_settings_panel(driving_key[0])


def settings_extend(_, settings):
  note("settings_extend", type(settings).__name__)
  note("add_panel_key", settings.add_panel("Plugins", Widget("plugins")))


def pre_end(_):
  order.append("pre")


def post_end(_):
  order.append("post")
  frame = gui_app.screen_frame()
  frames.append((frame.shape, str(frame.dtype), int(frame.astype("int64").sum())))


def state_subscriptions(services):
  note("state_subscriptions", list(services))
  return services


hooks.register("ui.home_extend", "probe", home_extend)
hooks.register("ui.main_extend", "probe", main_extend)
hooks.register("ui.settings_extend", "probe", settings_extend)
hooks.register("ui.network_settings_extend", "probe", lambda _, net: note("network_settings_extend", type(net).__name__))
hooks.register("ui.software_settings_extend", "probe", lambda _, sw: note("software_settings_extend", type(sw).__name__))
hooks.register("ui.state_tick", "probe", lambda _, sm: note("state_tick"))
hooks.register("ui.state_subscriptions", "probe", state_subscriptions)
hooks.register("ui.pre_end_drawing", "probe", pre_end)
hooks.register("ui.post_end_drawing", "probe", post_end)

from openpilot.selfdrive.ui.layouts.main import MainLayout
from openpilot.selfdrive.ui.ui_state import ui_state

main = MainLayout()
n = 0
for _should_render, _, _ in gui_app.render():
  ui_state.update()
  n += 1
  if n >= 3:
    break

result: dict = {"seen": seen, "order": order, "frames": frames, "rendered_frames": n}

# the home screen as the offroad UI shows it: plugin widgets get shown and rendered into the two columns
home = main.get_home_layout()
home.show_event()
rl.begin_drawing()
home.render(rl.Rectangle(0, 0, 2160, 1080))
rl.end_drawing()
result["left_shown"], result["right_shown"] = left.shown, right.shown
result["left_rendered"], result["right_rendered"] = len(left.rendered), len(right.rendered)
result["right_size"] = right.rendered[-1] if right.rendered else None
result["right_column_height"] = home.right_column_rect.height

# the green eco badge: a tap on it calls the plugins callback, a tap elsewhere does not
result["eco_count"] = home.eco_update_count
home.update_available = False
home.alert_count = 0
home._update_state()
badge = home.eco_badge_rect
home._handle_mouse_release(app.MousePos(badge.x + 5, badge.y + 5))
before = len(seen.get("plugins_callback", []))
home._handle_mouse_release(app.MousePos(1.0, 1.0))
result["badge_tap_calls_callback"] = before == 1
result["off_badge_tap_ignored"] = len(seen.get("plugins_callback", [])) == before

result["default_panel_is_plugin"] = main._default_settings_panel == driving_key[0]

# the settings gear honours the default panel a plugin chose
main._on_settings_clicked()
result["gear_opens_plugin_panel"] = main._settings_layout._current_panel == main._default_settings_panel

# onroad HUD: ui.hud_set_speed_override replaces the MAX block text and colours
from openpilot.selfdrive.ui.onroad.hud_renderer import HudRenderer


def hud_override(_, max_color, set_speed_color, set_speed, is_metric):
  note("hud_set_speed_override", [round(set_speed), is_metric])
  return {"max_color": rl.RED, "set_speed_text": "88"}


hooks.register("ui.hud_set_speed_override", "probe", hud_override)
hud = HudRenderer()
hud.is_cruise_set, hud.set_speed = True, 100.0
rl.begin_drawing()
hud._draw_set_speed(rl.Rectangle(0, 0, 1000, 600))
rl.end_drawing()
result["hud_override_called"] = "hud_set_speed_override" in seen

# onroad view: ui.render_overlay runs inside the clipped camera view; a tap inside a registered overlay zone
# does not toggle the sidebar, a tap outside does
from openpilot.selfdrive.ui.onroad import overlay_zones
from openpilot.selfdrive.ui.onroad.augmented_road_view import AugmentedRoadView


def render_overlay(_, rect):
  note("render_overlay", [rect.width > 0, rect.height > 0])
  overlay_zones.register_circle_zone(rect.x + 100, rect.y + 100, 50)


hooks.register("ui.render_overlay", "probe", render_overlay)
view = AugmentedRoadView()
clicks = []
view.set_click_callback(lambda: clicks.append(1))
ui_state.started = True
try:
  rl.begin_drawing()
  view._render(rl.Rectangle(0, 0, 2160, 1080))
  rl.end_drawing()
finally:
  ui_state.started = False
result["render_overlay_called"] = "render_overlay" in seen
zone = overlay_zones._circles[0] if overlay_zones._circles else None
if zone:
  view._handle_mouse_press(app.MousePos(zone[0], zone[1]))
  result["tap_in_zone_suppressed"] = len(clicks) == 0
  view._handle_mouse_press(app.MousePos(zone[0] + 500, zone[1] + 500))
  result["tap_outside_zone_toggles"] = len(clicks) == 1

# removed upstream: nothing may still point at the experimental-mode button
result["no_exp_hook_site"] = not hasattr(HudRenderer(), "_exp_button")
result["no_user_interacting"] = not hasattr(HudRenderer, "user_interacting")

# frame-rate switch for ui_mod
gui_app.set_target_fps(30)
result["target_fps"] = gui_app.target_fps
result["screen_is_cpu_framebuffer"] = bool(np.shares_memory(gui_app.screen_frame(), rl.cpu.screen())) or \
  gui_app.screen_frame().shape == rl.cpu.screen().shape

with open(sys.argv[1], "w") as f:
  json.dump(result, f)
