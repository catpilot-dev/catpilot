<div align="center" style="text-align: center;">

<h1>catpilot</h1>

<p>
  <b>stock openpilot with extra features through a lightweight plugin framework.</b>
</p>

<h3>
  <a href="https://github.com/catpilot-dev/plugins">Plugins</a>
  <span> · </span>
  <a href="https://github.com/catpilot-dev/connect-on-device">Connect on Device</a>
  <span> · </span>
  <a href="DESIGN.md">How it works</a>
</h3>

Install: `install.catpilot.dev`

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<img src="docs/assets/catpilot_onroad.jpg" width="49%" alt="catpilot onroad view" /> <img src="docs/assets/catpilot_offroad.png" width="49%" alt="catpilot home screen with an example route" />

</div>

## What is catpilot?

catpilot is [openpilot](https://github.com/commaai/openpilot) with a lightweight plugin framework to extend a set of features as [*plugins*](https://github.com/catpilot-dev/plugins).

| Feature | What it does for you |
|---------|----------------------|
| [**Speed limit assist**](https://github.com/catpilot-dev/plugins/tree/main/plugins/speedlimitd) | Works out the speed for the road from what the camera sees (lane count) and from offline map data, and eases the car down for sharp curves and exits. Made for China; elsewhere it starts in manual mode |
| [**Model selector**](https://github.com/catpilot-dev/plugins/tree/main/plugins/model_selector) | Download and switch between driving models from the Software panel |
| [**comma three support**](https://github.com/catpilot-dev/plugins/tree/main/plugins/c3_compat) | Keeps the original comma three working on current catpilot (display, panda, OS) |

## Supported cars

+ [Supported cars](docs/CARS.md)
+ [**BMW E8x / E9x**](https://github.com/catpilot-dev/plugins/tree/main/plugins/bmw_e9x_e8x)

## Supported devices

+ [**comma three**](https://github.com/commaai/hardware/tree/master/comma_three) (2021)
+ [comma 3X](https://github.com/commaai/hardware/tree/master/comma_3X) (2023)
+ [comma four](https://github.com/commaai/hardware/tree/master/comma_four) (2025)

*comma three support comes from the [c3_compat](https://github.com/catpilot-dev/plugins/tree/main/plugins/c3_compat) plugin, which is enabled automatically on that hardware.*

## Updating from v0.11.2

No reset needed, and your drives and settings stay. The new version brings its
plugins and Connect on Device with it.

1. In **Settings → Software**, install the update that v0.11.2 offers for itself, and
   let the device restart. A comma three cannot change to v1.0 without it: the download
   fails and the device stays on v0.11.2.
2. **Settings → Software → Target Branch**, choose `release-v1.0`, download and install.
   The first start builds the new version and takes several minutes.

There is no way back to v0.11.2 through Target Branch. To return, uninstall and
install `install.catpilot.dev/v0.11.2`.

## Installing

**Back up first — installing erases the device.** Reaching the Custom Software
screen means a factory reset, which reformats `/data`: every recorded drive,
your calibration and all settings are gone. Copy anything you want to keep off
the device before you start.

1. **comma three only:** the device must already be on **AGNOS 12.8**. Install
   the last stock openpilot that supports it
   (`openpilot.comma.ai`), or flash AGNOS 12.8 via
   [flash.comma.ai](https://flash.comma.ai/). On another version the install
   is refused. (comma 3X and four: nothing to do.)
   **After flashing, don't confirm "Update Required":** it would put the device back
   on AGNOS 12.6. Reboot, tap the comma logo at least 6 times and confirm the reset.
   **If it has run catpilot 0.11.1 or 0.11.2, don't factory reset it:** the
   setup screen may stay black afterwards. Update to v1.0 as above, or flash.
2. **Settings → Device → Factory Reset**, and let the device reboot into setup.
3. Connect to Wi-Fi, choose **Custom Software** and enter `install.catpilot.dev`.
   "Download Failed" means no Wi-Fi, a mistyped address, or (comma three) an
   AGNOS other than 12.8.
4. The first boot takes several minutes. A release brings the plugins and Connect
   on Device with it; `install.catpilot.dev/dev` downloads them, so that one needs
   network and tries again on every boot until it succeeds.
5. Drive to recalibrate before judging how it steers; the reset wiped the
   learned calibration.

Something went wrong? [Open an issue](https://github.com/catpilot-dev/catpilot/issues).
To go back, install stock openpilot the same way.

## Safety

For the cars openpilot supports, catpilot keeps openpilot's safety model as it is:
[SAFETY.md](docs/SAFETY.md) and [LIMITATIONS.md](docs/LIMITATIONS.md).

**BMW E8x / E9x is different.** openpilot has no safety model for it, so the panda
needs catpilot's own BMW firmware, with its own limits. Installing catpilot does not
put it on the panda, and running stock openpilot replaces it. Read the
[BMW plugin's status and limits](https://github.com/catpilot-dev/plugins/tree/main/plugins/bmw_e9x_e8x#status-and-limits) first.

## Companion projects

- [plugins](https://github.com/catpilot-dev/plugins) — the extra features
- [connect-on-device](https://github.com/catpilot-dev/connect-on-device) — on-device web app for routes, OSM map tiles, and plugin management

## How it works

If you want to know what catpilot changes in openpilot and how plugins attach to it,
that's in [DESIGN.md](DESIGN.md). If you want to write a plugin, start with the
[plugin development guide](https://github.com/catpilot-dev/plugins/blob/main/docs/DEVELOPMENT.md).

## Disclaimer

catpilot is not affiliated with or endorsed by comma.ai or BMW.
