# How catpilot attaches to openpilot

This document covers one thing: **what catpilot changes in upstream openpilot, and
how plugins attach to it.**

Everything on the plugin side of the boundary is documented in the
[plugins repo](https://github.com/catpilot-dev/plugins) and is deliberately not
repeated here:

| For | Read |
|-----|------|
| Hook signatures, argument order, and which plugin consumes each one | [`docs/HOOK_INTEGRATION_POINTS.md`](https://github.com/catpilot-dev/plugins/blob/main/docs/HOOK_INTEGRATION_POINTS.md) |
| `plugin.json` schema, on-device layout, boot flow, plugin params | [`docs/INTEGRATION_ARCHITECTURE.md`](https://github.com/catpilot-dev/plugins/blob/main/docs/INTEGRATION_ARCHITECTURE.md) |
| Writing, installing, testing and debugging a plugin | [`docs/DEVELOPMENT.md`](https://github.com/catpilot-dev/plugins/blob/main/docs/DEVELOPMENT.md) |
| What each shipped plugin does, and its own design notes | plugin `README.md` / `DESIGN.md` under [`plugins/`](https://github.com/catpilot-dev/plugins/tree/main/plugins) |

## Design goal: stay rebasable

catpilot exists to add features to openpilot without becoming a fork that drifts.
Two rules follow from that, and everything below is a consequence of them:

1. **No file overlays.** catpilot never ships a modified copy of an upstream file
   that a plugin then replaces at runtime. Behaviour is added by *calling out* from
   upstream code, never by substituting it.
2. **Additive call sites only.** Where catpilot does touch an upstream file, the
   change is a hook call inserted into existing control flow — not a rewrite of it.
   A hook call site is typically three lines and does not change upstream behaviour
   when no plugin is registered.

The payoff is the upgrade path: moving to a new openpilot release is a rebase of
catpilot's own commits, and conflicts are confined to the lines immediately around each
insertion point.

## What catpilot changes in openpilot

catpilot sits on top of upstream openpilot v1.0. This is the whole difference, by area.

| Area | Where | What it changes |
|------|-------|-----------------|
| Branding | `README.md`, `RELEASES.md`, this document, screenshots, UI text | The catpilot name, also on the home screens and in the update alert |
| Plugin framework | `openpilot/selfdrive/plugins/`, `openpilot/system/manager/`, `openpilot/system/ui/lib/application.py` | The framework and its tests; `plugind` as a managed process; `restart_if_crash` for the UI; car plugins load before the car-interface lookup; `gui_app.screen_frame()` and `set_target_fps()` for screen capture and the frame-rate switch |
| Hook call sites | `selfdrive/` controls, planner, car, selfdrived, UI | [Where the call sites are](#where-the-call-sites-are) |
| Home and settings UI | `openpilot/selfdrive/ui/` | Home: both columns take plugin widgets (the stock setup widget is not shown), a badge counts ecosystem updates, the version is not repeated when the branch name carries it. Settings: plugins add panels (which they can disable) and can choose the default one, the Firehose panel is gone, Uninstall moved under Device as Factory Reset, a smaller close button. Onroad: a tap inside a plugin's overlay zone does not toggle the sidebar. The window opens before the heavy imports |
| Offroad alerts | `ui/widgets/offroad_alerts.py` | Close on the alert panel mutes the alerts shown, persistently (`CatpilotMutedAlerts` keeps the key and text of up to 64), so only a new one appears. comma four has its own alert panel, which does not mute |
| vTarget | `log.capnp` `@41`, `drive_helpers.py`, `longitudinal_planner.py` | Publishes `vTarget` (`log.capnp` `@41`), the plan speed at the actuator delay: the MPC speed capped at the plugin-adjusted cruise speed and at the speed `aTarget`'s own slope reaches (the MPC only follows leads, and cruise is a separate `aTarget` candidate). It never implies more acceleration than `aTarget`; a set speed below `vEgo` makes it a destination |
| CAN bus 2 speed | `openpilot/selfdrive/pandad/` (`can_speed.h` / `.py`) | Optional param `CanSpeedBus2Kbps` (one of the panda's speeds, 10 to 1000 kbit/s): `pandad` sets it on connect and again whenever the panda reports another speed, `pandad.py` after every Python connect. Read at start, so a change needs a reboot. Absent or invalid is stock: the bus is not touched |
| Boot and comma three | `launch_chffrplus.sh`, `launch_env.sh`, `updated.py`, `manager/helpers.py` | Boot chain in `plugin_boot` (release payload, plugin install, first boot, then c3_compat patches from the just-installed plugins, COD) and the comma three AGNOS 12.8 policy; `updated.py` never flashes AGNOS onto a comma three and installs over the files c3_compat patches in `panda/`; `test_agnos_guard.py` runs the launch scripts against simulated comma three and other devices; the boot log tolerates unreadable param files |
| First boot | `first_boot_setup.sh` | Clones the plugins branch and COD release matching the installed channel (a release branch takes them from its payload); retried on every boot until both are in place, no reboot |
| Release branches | `tools/release/`, `payload_install.sh` / `.py` | Build the release branch and install its payload on a device ([Release branches](#release-branches)) |
| Dependency | `pyproject.toml`, `uv.lock` | `pyzmq==27.2.0`: upstream dropped it in 1.0 (#39157) and the plugin bus still uses it |

comma three hardware support lives in the `c3_compat` plugin (on-device boot patches), not in
this repo.

## The hook mechanism

`openpilot/selfdrive/plugins/hooks.py` implements the whole dispatch layer. A single module-level
singleton, `hooks`, is what upstream files import.

### Call sites

Every insertion into upstream code has the same shape:

```python
from openpilot.selfdrive.plugins.hooks import hooks
...
value = hooks.run('some.hook_name', value, extra_context, ...)
```

`run()` takes the hook name, the value that would otherwise have been used, and
whatever context plugins need. When no plugin is registered it returns that value
immediately, so an unused call site costs roughly a dict lookup.

### Dispatch is a fold, not a broadcast

Callbacks have the signature `callback(current_value, *args, **kwargs) -> new_value`.
`run()` seeds the accumulator with `default` and threads each callback's return value
into the next, in ascending `priority` order (default 50, **lower runs first**).

This means a hook is a value transformation, and several plugins can compose on one
hook — each sees what the previous one produced. Priority is the only ordering
guarantee and it is global across plugins, so plugins sharing a hook have to agree on
numbers.

Hooks used purely for side effects (`ui.*_extend`, `controls.post_actuators`,
`car.cruise_initialized`, `car.v_cruise_update`, `car.v_cruise_updated`, `car.post_fingerprint`) pass `default=None` and ignore the result. There is no
separate void-hook mechanism; they are just folds whose value nobody reads.

### Fail-safe: the chain aborts, upstream continues

If any callback raises, `run()` logs the exception and returns the **original
`default`** — not the partially accumulated value. Remaining callbacks are skipped
for that call.

This is the important safety property, and it is worth being precise about it: a
misbehaving plugin cannot corrupt an upstream value, because on failure upstream gets
back exactly what it passed in. It also means a plugin failure discards the work of
earlier plugins on that hook for that tick. Plugins that want to no-op on error must
catch internally and return `current_value` rather than raising.

### Loading is lazy and per-process

Plugins are not loaded at import. The first `hooks.run()` in a process triggers
discovery and loading of enabled plugins, once — a failure is not retried in that
process.

The consequence worth internalising: **controlsd, plannerd, card, the UI and plugind
each load their own copy of the plugin code, in their own address space.** Plugin
state is per-process and is not shared by virtue of being "the same plugin". Anything
that genuinely has to cross process boundaries goes over the plugin bus or cereal.

This is also why every UI import inside a plugin must be lazy — a module-level UI
import would execute in controlsd too.

### Plugin processes belong to plugind

Processes declared in a plugin's `processes` list are not manager processes. plugind
spawns them in their own process group (so they survive a plugind restart) and enforces
each one's `condition`: `always_run`, `only_onroad` or `only_offroad`, from
`deviceState.started`. Until plugind has received `deviceState`, conditional processes
are left as they are. An onroad/offroad transition reaches them within about a second.

## Where the call sites are

24 hooks. 23 are dispatched from 13 upstream files; `device.health_check` is dispatched
by plugind, catpilot's own daemon. Grouped by where they sit in openpilot's flow;
signatures and current consumers are in the plugins repo's
[`HOOK_INTEGRATION_POINTS.md`](https://github.com/catpilot-dev/plugins/blob/main/docs/HOOK_INTEGRATION_POINTS.md).

### Controls — `openpilot/selfdrive/controls/`

| Hook | File | Point in the flow |
|------|------|-------------------|
| `controls.lat_controller_init` | `controlsd.py` | Once at init, after the lateral controller is constructed — lets a plugin configure or replace it |
| `controls.curvature_correction` | `controlsd.py` | Every frame, on the model's curvature before it reaches the lateral controller |
| `controls.post_actuators` | `controlsd.py` | Every frame, after actuators are computed — read-only observation point |
| `desire.lane_change_confirm` | `lib/desire_helper.py` | In modeld, on every `DesireHelper.update` (20 Hz, whatever the lane-change state, so a plugin can count time in it), before the state machine: `callback(False, carstate, lateral_active)`. An explicit `True` stands in for the driver's steering press in `preLaneChange`; blinker, speed, steering-control and blind-spot checks still apply. Anything else, a raising hook or no plugin is upstream. Called once more in `DesireHelper.__init__` with an empty `CarState` and `lateral_active=False`, so modeld loads the plugins before its first frame |
| `planner.v_cruise` | `lib/longitudinal_planner.py` | Every planner cycle, on target cruise speed — runs before the force-decel override |
| `planner.curve_speed_enabled` | `lib/longitudinal_planner.py` | Around upstream's CurveSpeed: `callback(True, sm)`; an explicit `False` drops its offset from the e2e candidate and from AccelBoost's gate (speedlimitd owns curve speed). Anything else, a raising hook or no plugin leaves it on; CurveSpeed keeps tracking while bypassed |

### Car and device

| Hook | File | Point in the flow |
|------|------|-------------------|
| `car.v_cruise_update` | `openpilot/selfdrive/car/card.py` | Before the stock set-speed step (`update_v_cruise`): `callback(None, v_cruise_helper, CS, enabled, prev_enabled)`. Side-effect hook; a callback may set `v_cruise_helper.v_cruise_kph` / `v_cruise_cluster_kph` so the stock button logic steps from the seeded value. Result ignored |
| `car.cruise_initialized` | `openpilot/selfdrive/car/card.py` | When cruise control engages |
| `car.v_cruise_updated` | `openpilot/selfdrive/car/card.py` | After the stock set-speed step (and after `car.cruise_initialized` on the engagement tick), before `CS.vCruise` is written: same arguments as `car.v_cruise_update`; the callback sees the stock result and may amend the helper. Result ignored |
| `car.post_fingerprint` | `openpilot/selfdrive/car/card.py` | After fingerprinting, before `FirmwareQueryDone`, while pandad still holds ELM327 safety: `callback(None, CP, can_recv, can_send)`. Side-effect hook for start-up diagnostics; result ignored. Not called when CI is injected |
| `selfdrived.events_filter` | `openpilot/selfdrive/selfdrived/selfdrived.py` | End of `update_events`, on the populated event set — lets car plugins filter events (engagement policies) |
| `selfdrived.not_running_filter` | `openpilot/selfdrive/selfdrived/selfdrived.py` | Right after `not_running` is computed, before `processNotRunning` is decided — receives a frozenset and may return a subset of it; anything else is ignored. The upstream log and `not_running_prev` keep the full set; an empty result lets the camera checks and comm catch-all run |
| `device.health_check` | `openpilot/selfdrive/plugins/plugind.py` | Every plugind full pass (5 s), accumulating a `{plugin: status}` dict |

### UI — `openpilot/selfdrive/`

| Hook | File | Point in the flow |
|------|------|-------------------|
| `ui.settings_extend` | `ui/layouts/settings/settings.py` | Add settings panels |
| `ui.network_settings_extend` | `ui/layouts/settings/settings.py` | Extend the network panel |
| `ui.software_settings_extend` | `ui/layouts/settings/software.py` | Extend the software panel |
| `ui.home_extend` | `ui/layouts/home.py` | Add offroad home-screen widgets (`set_left_widget`, `set_right_widget`, `set_plugins_callback`, `set_eco_update_checker`); the right column is the plugin's alone now that the experimental-mode button is gone |
| `ui.main_extend` | `ui/layouts/main.py` | Customise the main layout |
| `ui.state_tick` | `ui/ui_state.py` | Every UI state update |
| `ui.state_subscriptions` | `ui/ui_state.py` | Add cereal subscriptions to the UI |
| `ui.render_overlay` | `ui/onroad/augmented_road_view.py` | Draw over the onroad view |
| `ui.hud_set_speed_override` | `ui/onroad/hud_renderer.py` | Override the displayed set speed |
| `ui.pre_end_drawing` | `openpilot/system/ui/lib/application.py` | Before the frame ends — screen capture |
| `ui.post_end_drawing` | `openpilot/system/ui/lib/application.py` | After the frame ends — screen capture |

The UI runs on upstream's `raylib_nb` with CPU rendering since 1.0: there is no `pyray`, no
render texture and no `gui_app._render_texture`. Plugins that need the picture read it with
`gui_app.screen_frame()`, an `(height, width, 4)` uint8 RGBA view of the CPU framebuffer, rows
bottom-up (`[::-1]` flips it); the view is overwritten by the next frame, so copy it if it is kept.
There is one framebuffer, so whatever is drawn before the read is in the picture: screen_capture
reads it in `ui.pre_end_drawing` on purpose, at priority 0, before the overlays that hook draws
(its own icon included), and acts on the tap in `ui.post_end_drawing`.
`gui_app.set_target_fps(fps)` switches the frame rate (ui_mod).
Mouse positions are `MousePos` tuples; build a `rl.Vector2(pos.x, pos.y)` for raylib calls.
`ui.onroad_exp_button` is gone: upstream deleted the experimental-mode buttons in 1.0 (e2e is
always on), so it has no call site.

`ui.vehicle_settings` is **not** a catpilot call site. It is dispatched by the
`ui_mod` plugin so car plugins can populate the Driving panel; it lives entirely in
the plugins repo.

## Keeping cereal clean: build-time schema injection

Plugins that publish logged messages need entries in `openpilot/cereal/custom.capnp`,
`openpilot/cereal/log.capnp` and `openpilot/cereal/services.py`. Committing those would violate the
no-overlay rule and would conflict on every rebase.

Instead `openpilot/selfdrive/plugins/builder.py` patches them in the working tree at boot,
called once from `manager_init()` *before* any process imports cereal. The committed
files stay byte-identical to upstream in git.

Upstream reserves 20 slots in `custom.capnp` with fixed struct `@ID`s. A plugin claims
a slot; the builder swaps in that plugin's schema fragment, matching by `@ID` rather
than by name, and renames the corresponding `Event` union field so the plugin's
messages appear under their own name in rlogs. A `services.py` entry is generated
alongside, which is what makes loggerd record them.

The rebuild is skipped unless a hash over plugin ids, versions, schema mtimes and
enable state changes — cached in `/tmp/plugin_build_hash`, so it is recomputed each
boot. Deleting that file forces a rebuild.

Two consequences for anyone working in this repo: a dirty `openpilot/cereal/` working tree after
boot is expected, not a mistake; and `git checkout -- openpilot/cereal/` is the escape
hatch that restores those files.

## Release branches

A channel `vX.Y` or `vX.Y.Z` is installed from the branch `release-<channel>` of this repo, with the
plugins on the branch of the same name and connect on device (COD) releases whose version is
`X.Y` or `X.Y-YYYY.MM.DD`. Channel names are compared whole: `v1.0` and `v1.0.1` are different channels.

### What the branch holds

The branch is the source branch plus one generated commit, made by `tools/release/build_release.py` from a
source commit, a plugins commit and a COD tarball. That commit only adds `payload/`: what a device would
otherwise download on its first boot. Everything else is the source tree.

LFS files stay pointers, as in openpilot. openpilot 1.0 fetches them with its own client (`lfs.py`), but the
installer of AGNOS 12.8 and the updater of v0.11.2 only have standard git-lfs. So `.lfsconfig` names a
standard LFS server, the one of openpilot's GitHub repo: it has all of 1.0's files, and an install needs no
host but GitHub (huggingface.co is often blocked in China). git-lfs downloads the files during the clone or
the update: when that fails, the install or update fails, never the next boot. The
`big_*` models (external GPU only, 765 MB) are excluded there, and for `lfs.py` by `launch_chffrplus.sh`,
which sets `lfs.fetchexclude` in the git config of a comma three.

Generated commits are only on release branches. `dev` stays at the current release's source
commit until upstream's next release, then catpilot's commits are rebased onto that there. A release's parent is its source commit, so the branch reads as openpilot's history, catpilot's
commits on top, then the release. A later release on the channel is stacked on the previous one
(`--previous`), with its source commit as second parent, so the branch is never force-pushed. An install
clones only the tip; an update from another channel also downloads the history once (about 90 MB).

```
payload/manifest.json      format, channel, source and plugins commits, COD version, sha256 of the files
payload/plugins.bundle     git bundle of refs/heads/release-<channel>, with its history
payload/cod-<channel>.tar.gz
payload/wheels/*.whl       uv.lock's runtime wheels for a comma three (with pycapnp 2.1.0) and COD's requirements
```

The builder refuses uncommitted changes in either repo, an LFS file the server in `.lfsconfig` does not
have, LFS files in the plugins commit (a bundle cannot carry them), files over 95 MB, a wheel without the
lock's sha256, COD requirements that do not resolve from `payload/wheels` alone (`pip --no-index`, for the
comma three), and a COD tarball of another channel. It refuses a build
that a comma three would stop with `ModuleNotFoundError`: each module imported by `SConstruct`, by the
SConscripts and SCons tools it runs there (not the desktop-only tools) must come from `payload/wheels`, the
standard library, the tree, or the builder's `STOCK_VENV_MODULES` (only the stock AGNOS 12.8 venv has it;
one line of reason each; empty today). Submodule scripts are read from the submodule checkout or
`.git/modules`. The check does not cover what device processes import, or what c3_compat's boot patches add.
Without `--previous`
it also refuses when `release-<channel>` exists on the catpilot remote (`--remote`, default GitHub, only
read; refused too if it cannot be asked) or in the source repo; `--restart` overrides that for
rehearsals. It writes a sha256 report of the payload and pushes nothing.

```
tools/release/build_release.py --plugins <plugins repo> --plugins-commit <rev> \
    --cod <cod-vX.Y.tar.gz> --channel vX.Y --out <scratch repo> [--previous <published release commit>]
```

### Installing the payload

`payload_install.sh` runs on every boot, before the plugin install, and from `first_boot_setup.sh`. It
does something only on a `release-*` branch with `payload/manifest.json`, and only when
`/data/plugins` or `/data/connect-on-device` is missing or on another channel. When both match it is a
few git calls, with no output and no network.

- **Plugins**: a clean checkout fetches the bundle and checks its branch out; otherwise the bundle is
  cloned. `origin` is then GitHub with a refspec for all branches and the branch tracks
  `origin/release-<channel>`, so the update checks report later commits. A checkout with local changes,
  or commits only this device has, is moved to `/data/plugins.old-<date>`, never deleted. A channel
  branch that is already ahead of the bundle is kept. Plugin settings are in
  `/data/plugins-runtime/<id>/data` and are not touched.
- **COD**: the tarball is checked against the manifest and its items are swapped in the way COD's own
  self-update does it; its data stays. A failure is logged and never stops the boot.
- **Guard**: while the plugins checkout is not on the channel, the launcher runs neither its
  `install.sh` nor c3_compat's `boot_patch.sh` on this tree, and says why
  (`/tmp/payload_install.log`).

Without `payload/` (dev branches, PC checkouts) the boot is as before, and `first_boot_setup.sh`
downloads the plugins and COD. On a `release-*` branch it takes only a COD release of that channel; other
branches fall back to the latest release.

## Rebasing onto a new openpilot release

The delta is small on purpose. In practice:

1. Rebase the catpilot commits onto the new upstream tag.
2. Expect conflicts only where a hook call site sits inside code upstream also
   touched. Resolve by re-inserting the `hooks.run()` line into the new control flow —
   the hook contract rarely needs to change, only its placement.
3. Check the reserved capnp slot `@ID`s in `builder.py` still match upstream's
   `custom.capnp`. Upstream renumbering here is silent and would corrupt plugin
   message decoding.
4. Update `OPENPILOT_VERSION` in `openpilot/selfdrive/plugins/manifest.py`. Plugins declare
   `min_openpilot` / `max_openpilot` against this constant, and a stale value silently
   rejects plugins as incompatible.
5. Run the framework tests: `PYTHONPATH=. uv run pytest openpilot/selfdrive/plugins/tests/`.

Past upgrades are recorded in [RELEASES.md](RELEASES.md).
