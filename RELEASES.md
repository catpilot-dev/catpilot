catpilot v1.0 (2026-12)
========================
* Based on stock openpilot v1.0 (2026-12-15). What was Experimental mode is now always on: on
  cars where openpilot controls the speed it also stops at red lights and slows for curves,
  and the set speed is a maximum. The Experimental mode button is gone
* Updating from v0.11.2, in Settings > Software: first install the update v0.11.2 offers for
  itself (a comma three needs its repaired updater), then Target Branch > release-v1.0. No
  reset, drives and settings stay. Going back needs an uninstall and a new install
* A release now contains its plugins, Connect on Device and the comma three's Python
  packages, so the first boot downloads nothing. A new device still needs internet once, to
  register with comma
* comma three: stays on AGNOS 12.8. Uninstalling gives AGNOS's own setup and reset
  screens their files back. Do not factory reset a comma three that runs v0.11.1 or v0.11.2:
  the setup screen may stay black. Update first, or flash AGNOS 12.8
* Driving screen: ring around the car emblem in the colour of the driving personality, while
  openpilot controls the speed
* Closed offroad alerts stay closed; only new ones appear
* Removed: Pace Lift and Arc Smooth / Model Centring; openpilot 1.0's own model and AccelBoost
  do these jobs better. The POP model cannot be activated on v1.0
* Plugins v1.0 (see the plugins repo): the MAX box shows and sets the speed for the road,
  smoother slowing for curves, exits and ramps, manual mode outside China; for BMW E9x/E8x
  Lateral Damping, Auto Lane Change, fuel consumption and a fault code scan
* Tested on one comma three in a BMW E90: installing on a freshly flashed AGNOS 12.8, updating
  from v0.11.2, and driving. Not tested: comma 3X and comma four
* Known limits: tapping the screen at power-on for AGNOS's reset can show a black screen on a
  comma three that runs catpilot; a comma three does not download the external GPU model; BMW needs catpilot's
  panda firmware, which the installer does not flash and which running stock openpilot replaces

catpilot v0.11.2 (2026-11-09)
========================
* Based on stock openpilot v0.11.2 (2026-08-12)
* comma three stays supported: c3_compat now builds the camera sensor and panda
  USB support on the device, so the first boot after installing takes longer
* Plugin framework: `selfdrived.events_filter` hook (two-stage disengagement
  for car plugins), lateral/desire hooks and time-aligned `vTarget` for
  longitudinal plugins, manager restarts the UI if it crashes
* Plugin framework: `selfdrived.not_running_filter` hook, so a plugin can let
  engagement continue when only non-driving processes (such as logging) are down
* Plugins 0.11.2 (see the plugins repo): BMW E9x/E8x Direct Tracking lateral
  controller and steering-only (LKA) mode, speedlimitd map curve look-ahead on
  expressways, Model Selector with the POP driving model carried to 0.11.2,
  mapd back on v2.4.0

catpilot v0.11.1 (2026-08-07)
========================
* First public release, based on stock openpilot v0.11.1 (2026-05-18)
