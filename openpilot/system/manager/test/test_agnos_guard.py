"""R0 guard: a comma three (tici) must never be flashed to the AGNOS this release declares.

openpilot 1.0 declares AGNOS 20.8 and ships no 12.8 images. A comma three stays on AGNOS 12.8
(c3_compat bridges the release onto it), so every path that can flash or swap AGNOS has to refuse on
that device, whatever /VERSION says:
- launch_env.sh resolves AGNOS_VERSION: 12.8 on a comma three, 20.8 elsewhere (stock behaviour)
- launch_chffrplus.sh agnos_init: on a comma three with /VERSION != AGNOS_VERSION it never runs
  agnos.py or the updater and never reboots; on any other device it follows upstream
- updated.handle_agnos_update (the background updater daemon): never flashes on a comma three

The shell scripts run for real in a scratch tree with stubs for sudo, agnos.py and the updater; only the
device-identity paths (/sys/firmware/devicetree/base/model, /VERSION) are pointed at scratch files, by
rewriting those literal paths in a copy of the script (the test fails if the script stops using them).
"""
import os
import re
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR

MODEL_PATH = "/sys/firmware/devicetree/base/model"
VERSION_PATH = "/VERSION"
TICI = "comma tici"
TIZI = "comma tizi"
MICI = "comma mici"


def write_exe(path: Path, body: str) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body))
  path.chmod(path.stat().st_mode | stat.S_IXUSR)


def script_copy(name: str, dest: Path, model_file: Path, version_file: Path) -> None:
  src = Path(BASEDIR, name).read_text()
  assert MODEL_PATH in src, f"{name} no longer reads {MODEL_PATH}: the guard test needs updating"
  out = src.replace(MODEL_PATH, str(model_file)).replace(f'< {VERSION_PATH}', f'< {version_file}')
  if name == "launch_chffrplus.sh":
    assert out.count(str(version_file)) >= 2, "launch_chffrplus.sh no longer reads /VERSION"
  dest.write_text(out)
  dest.chmod(0o755)


class Device:
  """A scratch launcher tree: copies of launch_env.sh / launch_chffrplus.sh and stubs that log every call."""
  def __init__(self, tmp_path: Path, model: str, version: str):
    self.root = tmp_path / "openpilot_root"
    self.root.mkdir()
    self.log = tmp_path / "calls.log"
    self.log.write_text("")
    model_file = tmp_path / "model"
    model_file.write_bytes(model.encode() + b"\x00")  # the devicetree model is NUL-terminated
    self.version_file = tmp_path / "VERSION"
    self.version_file.write_text(version + "\n")
    script_copy("launch_env.sh", self.root / "launch_env.sh", model_file, self.version_file)
    script_copy("launch_chffrplus.sh", self.root / "launch_chffrplus.sh", model_file, self.version_file)
    self.model_file = model_file

    comma = self.root / "openpilot" / "common" / "hardware" / "comma"
    # agnos.py --verify: "no update staged" (non-zero), so a plain updater path is taken
    write_exe(comma / "agnos.py", f'echo "agnos.py $@" >> "{self.log}"\nexit 1\n')
    # the updater loops forever in the launcher; the stub ends the launcher shell after logging
    write_exe(comma / "updater", f'echo "updater $@" >> "{self.log}"\nkill -9 $PPID\n')
    self.bin = tmp_path / "bin"
    write_exe(self.bin / "sudo", f'echo "sudo $@" >> "{self.log}"\nexit 0\n')

  def calls(self) -> list[str]:
    return [line for line in self.log.read_text().splitlines() if line]

  def run(self, snippet: str, extra_env: dict | None = None, timeout: float = 10) -> subprocess.CompletedProcess:
    env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.root)}
    env.update(extra_env or {})
    return subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=timeout, cwd=self.root)

  def agnos_version(self, extra_env: dict | None = None) -> str:
    r = self.run(f'source "{self.root}/launch_env.sh"; echo "$AGNOS_VERSION"', extra_env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()

  def agnos_init(self, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    """Run launch_chffrplus.sh's own agnos_init (everything before `function launch`, then the call)."""
    text = (self.root / "launch_chffrplus.sh").read_text()
    head = text[:text.index("function launch {")]
    assert "function agnos_init" in head
    (self.root / "agnos_init_only.sh").write_text(head + "\nagnos_init\n")
    return self.run(f'bash "{self.root}/agnos_init_only.sh"', extra_env)


def sudo_flashes(calls: list[str]) -> list[str]:
  return [c for c in calls if c.startswith(("agnos.py", "updater")) or "reboot" in c]


@pytest.fixture
def make_device(tmp_path):
  count = iter(range(100))

  def make(model, version):
    scratch = tmp_path / f"device{next(count)}"
    scratch.mkdir()
    return Device(scratch, model, version)
  return make


class TestBigModel:
  """The 765 MB model for an external GPU: an update of a comma three must not download it."""
  def exclude(self, d: Device) -> str:
    return subprocess.run(["git", "-C", d.root, "config", "--local", "lfs.fetchexclude"], capture_output=True, text=True).stdout.strip()

  def test_excluded_on_a_comma_three_and_written_once(self, make_device):
    d = make_device(TICI, "12.8")
    subprocess.run(["git", "init", "-q", d.root], check=True)
    d.agnos_init()
    assert self.exclude(d) == "openpilot/selfdrive/modeld/models/big_*"
    # launch skips a prepared update when anything in .git is newer than it
    os.utime(d.root / ".git/config", (1, 1))
    d.agnos_init()
    assert (d.root / ".git/config").stat().st_mtime == 1

  def test_not_on_other_devices(self, make_device):
    d = make_device(TIZI, "20.8")
    subprocess.run(["git", "init", "-q", d.root], check=True)
    d.agnos_init()
    assert self.exclude(d) == ""


class TestResolvedVersion:
  def test_comma_three_is_held_on_12_8(self, make_device):
    assert make_device(TICI, "12.8").agnos_version() == "12.8"

  @pytest.mark.parametrize("model", [TIZI, MICI, "something else"])
  def test_other_devices_follow_the_release(self, make_device, model):
    assert make_device(model, "19.9").agnos_version() == "20.8"

  def test_missing_model_file_follows_the_release(self, make_device):
    d = make_device(TICI, "12.8")
    d.model_file.unlink()  # not a devicetree device (PC): stock behaviour
    assert d.agnos_version() == "20.8"

  def test_explicit_override_is_honoured(self, make_device):
    assert make_device(TIZI, "20.8").agnos_version({"AGNOS_VERSION": "21.0"}) == "21.0"

  def test_updated_daemon_resolution_on_comma_three(self, make_device):
    """updated.py asks `unset AGNOS_VERSION && source launch_env.sh`: it must also say 12.8 there."""
    d = make_device(TICI, "12.8")
    r = d.run(f'unset AGNOS_VERSION && source "{d.root}/launch_env.sh" && echo -n $AGNOS_VERSION', {"AGNOS_VERSION": "20.8"})
    assert r.stdout == "12.8"

  def test_comma_three_keeps_no_master_drm(self, make_device):
    d = make_device(TICI, "12.8")
    r = d.run(f'source "{d.root}/launch_env.sh"; echo "$NO_MASTER"')
    assert r.stdout.strip() == "1"
    d = make_device(TIZI, "20.8")
    r = d.run(f'source "{d.root}/launch_env.sh"; echo "[$NO_MASTER]"')
    assert r.stdout.strip() == "[]"


class TestAgnosInit:
  @pytest.mark.parametrize("found", ["12.7", "12.9", "19.9", "20.8", "0", ""])
  def test_comma_three_never_flashes(self, make_device, found):
    d = make_device(TICI, found)
    r = d.agnos_init()
    assert r.returncode == 0, r.stderr
    assert sudo_flashes(d.calls()) == [], d.calls()
    assert "not flashing" in r.stdout

  def test_comma_three_never_flashes_even_with_the_release_version_exported(self, make_device):
    """AGNOS_VERSION=20.8 leaking into a comma three's environment must not open the flash path."""
    d = make_device(TICI, "12.8")
    r = d.agnos_init({"AGNOS_VERSION": "20.8"})
    assert r.returncode == 0, r.stderr
    assert sudo_flashes(d.calls()) == [], d.calls()

  def test_comma_three_on_12_8_does_nothing(self, make_device):
    d = make_device(TICI, "12.8")
    r = d.agnos_init()
    assert r.returncode == 0, r.stderr
    assert sudo_flashes(d.calls()) == []
    assert "not flashing" not in r.stdout

  def test_other_device_with_old_os_runs_the_updater(self, make_device):
    """Non-tici follows upstream: verify the staged update, then loop the updater."""
    d = make_device(TIZI, "19.9")
    d.agnos_init()
    calls = d.calls()
    assert any(c.startswith("agnos.py --verify") and c.endswith("agnos.json") for c in calls), calls
    assert any(c.startswith("updater") for c in calls), calls

  def test_other_device_with_a_staged_update_reboots(self, make_device):
    d = make_device(TIZI, "19.9")
    write_exe(d.root / "openpilot" / "common" / "hardware" / "comma" / "agnos.py",
              f'echo "agnos.py $@" >> "{d.log}"\nexit 0\n')  # --verify succeeded: swap done
    d.agnos_init()
    assert "sudo reboot" in d.calls()

  def test_other_device_on_the_release_os_does_nothing(self, make_device):
    d = make_device(TIZI, "20.8")
    r = d.agnos_init()
    assert r.returncode == 0, r.stderr
    assert sudo_flashes(d.calls()) == []


class TestOverlaySwapLine:
  def test_swap_line_only_runs_for_old_layout_manifests(self):
    """launch_chffrplus.sh's post-overlay-swap AGNOS line is upstream's: it runs agnos.py --verify only when
    the old checkout's manifest symlink is missing, and --verify only swaps an update that was already
    flashed and hash-verified. Pin the shape so a rewrite does not silently widen it."""
    text = Path(BASEDIR, "launch_chffrplus.sh").read_text()
    lines = [ln.strip() for ln in text.splitlines() if "agnos.py" in ln and "--verify" in ln]
    swap = [ln for ln in lines if "old_openpilot" in ln]
    assert len(swap) == 1
    assert re.search(r"\[ ! -L system/hardware/tici/agnos.json \] && .*agnos\.py --verify .* && sudo reboot", swap[0])


class TestUpdatedDaemon:
  @pytest.fixture
  def updated(self, monkeypatch):
    from openpilot.system.updated import updated as mod
    flashed = []

    class FakeHardware:
      def __init__(self, device_type, os_version):
        self.device_type, self.os_version = device_type, os_version

      def get_device_type(self):
        return self.device_type

      def get_os_version(self):
        return self.os_version

    def install(device_type, os_version, release_agnos):
      monkeypatch.setattr(mod, "HARDWARE", FakeHardware(device_type, os_version))
      monkeypatch.setattr(mod, "run", lambda cmd, cwd=None, **kw: release_agnos)
      monkeypatch.setattr(mod, "set_consistent_flag", lambda *a, **k: None)
      import openpilot.common.hardware.comma.agnos as agnos
      monkeypatch.setattr(agnos, "flash_agnos_update", lambda *a, **k: flashed.append(a))
      monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
      return mod

    return install, flashed

  @pytest.mark.parametrize("cur", ["12.7", "12.8", "12.9", "19.9", "20.8"])
  @pytest.mark.parametrize("release_says", ["12.8", "20.8"])
  def test_comma_three_is_never_flashed(self, updated, cur, release_says):
    install, flashed = updated
    mod = install("tici", cur, release_says)
    mod.handle_agnos_update()
    assert flashed == []

  def test_other_device_follows_upstream(self, updated):
    install, flashed = updated
    mod = install("tizi", "19.9", "20.8")
    mod.handle_agnos_update()
    assert len(flashed) == 1

  def test_other_device_already_current_does_nothing(self, updated):
    install, flashed = updated
    mod = install("tizi", "20.8", "20.8")
    mod.handle_agnos_update()
    assert flashed == []
