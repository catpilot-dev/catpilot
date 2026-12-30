"""Run by test_offroad_alert_dismiss.py in a fresh interpreter (headless raylib_nb, isolated params prefix):
drives the real HomeLayout / OffroadAlert through the Close button and prints what it saw as JSON."""
import json
import os
import sys

os.environ["RAYLIB_BACKEND"] = "headless"
os.environ["BIG"] = "1"

import raylib_nb as rl

from openpilot.system.ui.lib import application as app


def blank_texture(self, asset_path, width=None, height=None, *args, **kwargs):
  return rl.load_texture_from_image(rl.gen_image_color(int(width or 8), int(height or 8), rl.BLANK))


app.GuiApplication.texture = blank_texture
app.gui_app.init_window("UI")

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.selfdrive.ui.layouts.home import HomeLayout, HomeLayoutState

A, B = "Offroad_UploadsIgnored", "Offroad_TemperatureTooHigh"
result: dict = {}


def close(home):
  home.offroad_alert.dismiss_btn._handle_mouse_release(app.MousePos(0, 0))


def snap(home):
  return {"count": home.offroad_alert.refresh(), "badge": home.alert_count, "state": int(home.current_state)}


MUTED = "CatpilotMutedAlerts"
from openpilot.selfdrive.ui.widgets.offroad_alerts import OffroadAlert


def fresh_home():
  h = HomeLayout()  # a UI restart: state comes from params only
  h.show_event()
  return h


with OpenpilotPrefix():
  params = Params()
  set_offroad_alert(A, True)
  home = HomeLayout()
  home.show_event()
  result["initial"] = snap(home)  # shown as upstream: badge and ALERTS view

  close(home)
  result["after_close"] = snap(home)
  result["after_close_refresh_home"] = (home._refresh(), snap(home))[1]  # the periodic refresh must not jump back
  result["params_untouched"] = params.get(A) is not None
  result["muted_persisted"] = params.get(MUTED) == [[A, params.get(A)["text"]]]

  set_offroad_alert(A, True)  # comma's poll re-puts the same alert
  home._refresh()
  result["same_reput"] = snap(home)

  # restart: a fresh layout with the same alert stays muted
  result["restart_muted"] = snap(fresh_home())

  # same key with a new text is shown and counted; the old text stays hidden
  orig = params.get(A)
  new = dict(orig, text=orig["text"] + " (changed)")
  params.put(A, new, block=True)
  home._refresh()
  result["text_changed"] = snap(home)
  close(home)
  params.put(A, orig, block=True)
  home._refresh()
  result["old_text_still_hidden"] = snap(home)

  # a second new alert key is shown alone
  set_offroad_alert(B, True)
  home._refresh()
  result["new_alert_alone"] = snap(home)
  close(home)
  result["muted_has_three"] = len(params.get(MUTED))

  # the volatile extra of a templated alert does not unmute it
  set_offroad_alert(B, True, extra_text="75C")
  home._refresh()
  result["volatile_extra_stays_muted"] = snap(home)

  # a bare "%1" alert is identified by its extra
  C = "Offroad_ChestnutPcieUnavailable"
  set_offroad_alert(C, True, extra_text="link down")
  home._refresh()
  result["bare_template_shown"] = snap(home)["count"]
  close(home)
  set_offroad_alert(C, True, extra_text="other error")
  home._refresh()
  result["bare_template_new_extra_shown"] = snap(home)["count"]
  set_offroad_alert(C, False)

  # corrupt persisted value: no crash, alerts shown
  open(params.get_param_path(MUTED), "w").write("{not json")
  result["corrupt"] = snap(fresh_home())
  open(params.get_param_path(MUTED), "w").write('[["a"], 5]')
  result["wrong_shape"] = snap(fresh_home())

  # the muted set is bounded at the 64 most recent
  params.put(MUTED, [["Old%d" % i, "t"] for i in range(70)], block=True)
  oa = OffroadAlert()
  result["loaded_len"] = len(oa._muted)
  home = fresh_home()
  close(home)
  muted = params.get(MUTED)
  result["bound_len"] = len(muted)
  result["bound_keeps_recent"] = ["Old69", "t"] in muted
  result["bound_dropped_oldest"] = ["Old0", "t"] not in muted

  # the Snooze / actuation buttons keep their behaviour: they do not dismiss
  set_offroad_alert("Offroad_UpdateFailed", True)  # not muted
  oa = OffroadAlert()
  calls = []
  oa.set_dismiss_callback(lambda: calls.append(1))
  oa.refresh()
  oa.snooze_btn._handle_mouse_release(app.MousePos(0, 0))
  result["snooze_returns_home_without_dismissing"] = calls == [1] and oa.refresh() > 0

with open(sys.argv[1], "w") as f:
  json.dump(result, f)
