"""payload_install.sh: a release tree brings /data/plugins and COD to its own channel without network.

Real scripts on real temporary git repos; device paths are pointed at scratch directories with the
CATPILOT_* environment variables. `hub` stands in for the plugins repo on GitHub.
"""
import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import tarfile
import textwrap
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR

SCRIPTS = ("payload_install.sh", "payload_install.py", "first_boot_setup.sh", "launch_chffrplus.sh", "launch_env.sh")
REFSPEC = "+refs/heads/*:refs/remotes/origin/*"


def sh(cwd, *args) -> str:
  return subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout


def git(cwd, *args) -> str:
  return sh(cwd, "git", *args).strip()


def sha(path: Path) -> str:
  return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path: Path, text: str, mode: int | None = None) -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(textwrap.dedent(text))
  if mode:
    path.chmod(mode | stat.S_IXUSR)
  return path


def commit_all(repo: Path, msg: str) -> str:
  git(repo, "add", "-A")
  git(repo, "commit", "-qm", msg, "--allow-empty")
  return git(repo, "rev-parse", "HEAD")


def make_cod(path: Path, version: str) -> Path:
  files = {"VERSION": version + "\n", "server.py": f"# COD {version}\n", "handlers/updates.py": f"# {version}\n",
           "setup_service.sh": 'echo "cod-server" >> "$CALLS"\n'}
  with tarfile.open(path, "w:gz") as tar:
    for name, text in files.items():
      info = tarfile.TarInfo(f"connect-on-device/{name}")
      info.size = len(text.encode())
      tar.addfile(info, io.BytesIO(text.encode()))
  return path


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
  cfg = write(tmp_path / "gitconfig", "[user]\n name = t\n email = t@example.com\n[init]\n defaultBranch = main\n")
  monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class Device:
  def __init__(self, root: Path):
    self.root = root
    self.data = root / "data"
    self.data.mkdir(parents=True)
    self.plugins = self.data / "plugins"
    self.cod = self.data / "connect-on-device"
    self.runtime = self.data / "plugins-runtime"
    self.marker = self.data / ".catpilot_setup_complete"
    self.op = self.data / "openpilot"
    self.calls_file = root / "calls.log"
    self.calls_file.write_text("")
    self.hub = self.make_hub()

  def make_hub(self) -> Path:
    hub = self.root / "hub"
    hub.mkdir()
    git(hub, "init", "-q")
    write(hub / ".gitignore", "__pycache__/\n")
    write(hub / "install.sh", 'echo "install $*" >> "$CALLS"\n')
    write(hub / "VERSION", "main\n")
    commit_all(hub, "main")
    # v1.0 descends from v0.11.2, as the plugins history does
    for branch, version in (("release-v0.11.2", "0.11.2"), ("release-v1.0", "1.0"), ("release-v1.0.1", "1.0.1")):
      git(hub, "checkout", "-q", "-b", branch)
      write(hub / "VERSION", version + "\n")
      commit_all(hub, branch)
    git(hub, "checkout", "-q", "main")
    return hub

  def tip(self, branch: str) -> str:
    return git(self.hub, "rev-parse", branch)

  def openpilot(self, branch="release-v1.0", payload=True, channel=None, cod_version=None) -> Path:
    """The installed catpilot tree: the real scripts, and payload/ as the release builder makes it."""
    channel = channel or branch.removeprefix("release-")
    if self.op.exists():
      shutil.rmtree(self.op)
    self.op.mkdir()
    git(self.op, "init", "-q", "-b", branch)
    for name in SCRIPTS:
      shutil.copy(Path(BASEDIR, name), self.op / name)
    if payload:
      pl = self.op / "payload"
      pl.mkdir()
      git(self.hub, "bundle", "create", "-q", str(pl / "plugins.bundle"), f"refs/heads/release-{channel}")
      cod = make_cod(pl / f"cod-{channel}.tar.gz", cod_version or channel.removeprefix("v"))
      manifest = {"format": 1, "channel": channel, "plugins_branch": f"release-{channel}",
                  "plugins_commit": self.tip(f"release-{channel}"), "cod_version": channel.removeprefix("v"),
                  "cod_file": cod.name, "cod_sha256": sha(cod), "bundle_sha256": sha(pl / "plugins.bundle"), "wheels": {}}
      (pl / "manifest.json").write_text(json.dumps(manifest))
    commit_all(self.op, "release")
    return self.op

  def clone_plugins(self, branch: str, *args: str):
    git(self.root, "clone", "-q", *args, "-b", branch, self.hub.as_uri(), str(self.plugins))

  def old_cod(self, version="0.11.2"):
    write(self.cod / "VERSION", version + "\n")
    write(self.cod / "server.py", "# old\n")
    write(self.cod / "data" / "settings.json", "{}\n")

  def env(self, **extra) -> dict:
    env = {**os.environ, "CALLS": str(self.calls_file), "CATPILOT_OPENPILOT_DIR": str(self.op),
           "CATPILOT_PLUGINS_DIR": str(self.plugins), "CATPILOT_COD_DIR": str(self.cod),
           "CATPILOT_RUNTIME_DIR": str(self.runtime), "CATPILOT_SETUP_MARKER": str(self.marker),
           "CATPILOT_PLUGINS_URL": self.hub.as_uri(), "CATPILOT_LOG_DIR": str(self.root)}
    env.update(extra)
    return env

  def run(self, *args, **extra) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(self.op / "payload_install.sh"), *args, str(self.op)],
                          env=self.env(**extra), capture_output=True, text=True, timeout=60)

  def check(self) -> int:
    return self.run("--check").returncode

  def calls(self) -> list[str]:
    return self.calls_file.read_text().split("\n")[:-1]

  def branch(self, repo=None) -> str:
    return git(repo or self.plugins, "symbolic-ref", "--short", "HEAD")

  def head(self) -> str:
    return git(self.plugins, "rev-parse", "HEAD")

  def cod_version(self) -> str:
    return (self.cod / "VERSION").read_text().strip()

  def assert_on_channel(self, channel="v1.0"):
    branch = f"release-{channel}"
    assert self.branch() == branch
    assert git(self.plugins, "status", "--porcelain") == ""
    assert git(self.plugins, "remote", "get-url", "origin") == self.hub.as_uri()
    assert git(self.plugins, "config", "--get-all", "remote.origin.fetch") == REFSPEC
    assert git(self.plugins, "rev-parse", "--abbrev-ref", "@{upstream}") == f"origin/{branch}"
    assert (self.plugins / "VERSION").read_text().strip() == channel.removeprefix("v")

  def aside(self) -> list[Path]:
    return sorted(self.data.glob("plugins.old-*"))

  def has_updates(self) -> bool:
    from openpilot.selfdrive.plugins.update_checker import _git_has_updates
    return _git_has_updates(str(self.plugins))


@pytest.fixture
def device(tmp_path):
  return Device(tmp_path / "device")


def stub_curl(device, tarball: Path | None = None, tags: tuple[str, ...] | None = ("v1.0",)) -> str:
  """A PATH whose curl serves COD releases named `tags` with that tarball; tags=None: the list request
  fails. Without a tarball there is no network at all. Every call is logged."""
  releases = json.dumps([{"tag_name": t} for t in tags or ()])
  detail = json.dumps({"assets": [{"name": "cod-v1.0.tar.gz", "browser_download_url": "https://dl/cod-v1.0.tar.gz"}]})
  body = "exit 7" if tarball is None else "\n".join([
    'case "$*" in',
    f"  *per_page*) {'exit 22' if tags is None else f'echo {shlex.quote(releases)}'} ;;",
    f"  *releases/tags/*) echo '{detail}' ;;",
    f"  *releases/latest*) echo '{detail}' ;;",
    f'  *https://dl/*) cat "{tarball}" ;;',
    "  *) exit 22 ;;",
    "esac"])
  write(device.root / "bin" / "curl", f'#!/bin/sh\necho "curl $*" >> "$CALLS"\n{body}\n', 0o755)
  return f"{device.root / 'bin'}:{os.environ['PATH']}"


class TestInstall:
  def test_fresh_device(self, device):
    device.openpilot()
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel()
    assert device.head() == device.tip("release-v1.0")
    assert device.cod_version() == "1.0"
    assert (device.cod / "handlers" / "updates.py").read_text() == "# 1.0\n"
    assert sorted(p.name for p in device.data.iterdir()) == ["connect-on-device", "openpilot", "plugins"]
    assert device.check() == 0

  def test_shallow_single_branch_v0112_checkout_moves(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2", "--depth", "1")
    assert git(device.plugins, "rev-parse", "--is-shallow-repository") == "true"
    device.old_cod()
    write(device.runtime / "speedlimitd" / "data" / "Offset", "5")
    assert device.check() == 1

    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel()
    assert device.head() == device.tip("release-v1.0")
    assert device.aside() == []
    assert device.cod_version() == "1.0"
    assert (device.cod / "data" / "settings.json").read_text() == "{}\n"
    assert (device.runtime / "speedlimitd" / "data" / "Offset").read_text() == "5"
    assert list(device.cod.glob(".*cod-*")) == []

  @pytest.mark.parametrize("change", ["VERSION", "new_file.py"])
  def test_local_changes_are_moved_aside_not_deleted(self, device, change):
    device.openpilot()
    device.clone_plugins("release-v0.11.2")
    write(device.plugins / change, "mine\n")
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel()
    [old] = device.aside()
    assert (old / change).read_text() == "mine\n"

  def test_commits_only_this_device_has_are_moved_aside(self, device):
    device.openpilot()
    device.clone_plugins("release-v1.0")
    write(device.plugins / "local.py", "mine\n")
    mine = commit_all(device.plugins, "local work")
    git(device.plugins, "checkout", "-q", "-b", "other", "origin/release-v0.11.2")
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel()
    [old] = device.aside()
    assert git(old, "rev-parse", "release-v1.0") == mine

  def test_commit_on_a_detached_head_is_moved_aside(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2")
    git(device.plugins, "checkout", "-q", "--detach")
    write(device.plugins / "local.py", "mine\n")
    mine = commit_all(device.plugins, "local work")
    assert device.run().returncode == 0
    device.assert_on_channel()
    [old] = device.aside()
    assert git(old, "rev-parse", "HEAD") == mine

  def test_newer_local_channel_branch_is_not_taken_back(self, device):
    device.openpilot()
    device.clone_plugins("release-v1.0")
    git(device.hub, "checkout", "-q", "release-v1.0")
    write(device.hub / "newer.py", "x\n")
    newer = commit_all(device.hub, "update")
    git(device.plugins, "pull", "-q", "--ff-only")
    git(device.plugins, "checkout", "-q", "-b", "other", "origin/release-v0.11.2")
    assert device.run().returncode == 0
    assert device.head() == newer
    assert git(device.plugins, "rev-parse", "origin/release-v1.0") == newer
    assert device.aside() == []

  def test_directory_that_is_no_checkout_is_moved_aside(self, device):
    device.openpilot()
    write(device.plugins / "install.sh", "half a clone\n")
    assert device.run().returncode == 0
    device.assert_on_channel()
    [old] = device.aside()
    assert (old / "install.sh").read_text() == "half a clone\n"

  def test_interrupted_git_leaves_a_lock_that_does_not_block(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2")
    write(device.plugins / ".git" / "index.lock", "")
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel()

  def test_later_commit_on_the_channel_is_reported(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2", "--depth", "1")
    assert device.run().returncode == 0
    assert not device.has_updates()
    git(device.hub, "checkout", "-q", "release-v1.0")
    write(device.hub / "newer.py", "x\n")
    commit_all(device.hub, "rolling update")
    assert device.has_updates()

  def test_later_commit_is_reported_after_a_fresh_install(self, device):
    device.openpilot()
    assert device.run().returncode == 0
    git(device.hub, "checkout", "-q", "release-v1.0")
    commit_all(device.hub, "rolling update")
    assert device.has_updates()


class TestLeftAlone:
  @pytest.mark.parametrize("branch", ["dev", "v10-test", "release"])
  def test_other_branches(self, device, branch):
    device.openpilot(branch=branch, channel="v1.0")
    device.clone_plugins("release-v0.11.2")
    device.old_cod()
    r = device.run()
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert device.branch() == "release-v0.11.2"
    assert device.cod_version() == "0.11.2"
    assert device.check() == 0

  def test_release_without_payload(self, device):
    device.openpilot(payload=False)
    r = device.run()
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert not device.plugins.exists() and not device.cod.exists()
    assert device.check() == 0

  def test_same_channel_is_a_no_op(self, device):
    device.openpilot()
    assert device.run().returncode == 0
    before = {p: p.stat().st_mtime_ns for p in device.plugins.rglob("*")}
    for payload in ("plugins.bundle", "cod-v1.0.tar.gz", "manifest.json"):
      (device.op / "payload" / payload).write_text("unreadable")  # not even read
    write(device.root / "bin" / "python3", "#!/bin/sh\nexit 99\n", 0o755)
    r = device.run(PATH=f"{device.root / 'bin'}:{os.environ['PATH']}")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert {p: p.stat().st_mtime_ns for p in device.plugins.rglob("*")} == before

  def test_rolling_cod_of_the_channel_is_kept(self, device):
    device.openpilot()
    device.clone_plugins("release-v1.0")
    device.old_cod("1.0-2027.01.15")
    assert device.run().returncode == 0
    assert device.cod_version() == "1.0-2027.01.15"

  def test_v1_0_and_v1_0_1_are_different_channels(self, device):
    device.openpilot()
    assert device.run().returncode == 0
    device.openpilot(branch="release-v1.0.1")
    assert device.check() == 1
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    device.assert_on_channel("v1.0.1")
    assert device.cod_version() == "1.0.1"

    device.openpilot(branch="release-v1.0")
    assert device.run().returncode == 0
    device.assert_on_channel("v1.0")
    assert device.cod_version() == "1.0"


class TestFailures:
  def test_corrupt_bundle(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2")
    device.old_cod()
    (device.op / "payload" / "plugins.bundle").write_bytes(b"truncated")
    r = device.run()
    assert r.returncode == 1
    assert "sha256" in r.stdout
    assert device.branch() == "release-v0.11.2" and device.aside() == []
    assert device.cod_version() == "1.0", "COD does not depend on the bundle"
    r = device.run("--check")
    assert r.returncode == 1 and "release-v1.0" in r.stdout

  def test_bundle_git_cannot_read(self, device):
    device.openpilot()
    bundle = device.op / "payload" / "plugins.bundle"
    bundle.write_bytes(b"# v2 git bundle\n\ngarbage")
    manifest = device.op / "payload" / "manifest.json"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "bundle_sha256": sha(bundle)}))
    assert device.run().returncode == 1
    assert not device.plugins.exists()
    assert list(device.data.glob("plugins*")) == []

  @pytest.mark.parametrize("damage", ["corrupt", "missing", "wrong channel"])
  def test_cod_failure_never_stops_the_boot(self, device, damage):
    device.openpilot(cod_version="0.9" if damage == "wrong channel" else None)
    device.old_cod()
    tarball = device.op / "payload" / "cod-v1.0.tar.gz"
    if damage == "corrupt":
      tarball.write_bytes(b"truncated")
    elif damage == "missing":
      tarball.unlink()
    r = device.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "connect on device" in r.stdout.lower()
    device.assert_on_channel()
    assert device.cod_version() == "0.11.2"
    assert (device.cod / "server.py").read_text() == "# old\n"

  def test_cod_swap_that_fails_is_rolled_back(self, device):
    device.openpilot()
    device.old_cod()
    (device.cod / ".VERSION.cod-old").mkdir()
    write(device.cod / ".VERSION.cod-old" / "stale", "x")  # leftovers of an interrupted install are cleared
    assert device.run().returncode == 0
    assert device.cod_version() == "1.0"

  def test_manifest_of_another_channel(self, device):
    device.openpilot(branch="release-v1.0.1", channel="v1.0")
    r = device.run()
    assert r.returncode == 1
    assert not device.plugins.exists() and not device.cod.exists()


class TestLauncher:
  """launch_chffrplus.sh's plugin_boot: payload, plugin install, first boot, boot patches, COD."""
  def boot(self, device, set_up=True, **extra) -> subprocess.CompletedProcess:
    write(device.runtime / "c3_compat" / "boot_patch.sh", 'echo "boot_patch $1" >> "$CALLS"\n')
    write(device.runtime / ".needs_restart", "")
    if set_up:
      device.marker.touch()
    text = (device.op / "launch_chffrplus.sh").read_text()
    script = device.op / "plugin_boot_only.sh"
    script.write_text(text[:text.index("function launch {")] + "\nplugin_boot\n")
    env = device.env(PATH=stub_curl(device), **extra)
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return r

  def full(self, device) -> list[str]:
    return [f"install --target {device.op}", f"boot_patch {device.op}", "cod-server"]

  def test_payload_goes_in_before_the_plugin_install(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2", "--depth", "1")
    device.old_cod()
    self.boot(device)
    device.assert_on_channel()
    assert device.calls() == self.full(device)
    assert not (device.runtime / ".needs_restart").exists()

  def test_fresh_device_first_boot_needs_no_network(self, device):
    device.openpilot()
    self.boot(device, set_up=False, CATPILOT_PLUGINS_URL=(device.root / "offline").as_uri())
    assert device.calls() == self.full(device)
    assert device.marker.exists()

  def test_old_plugins_are_not_run_on_a_tree_they_do_not_match(self, device):
    device.openpilot()
    device.clone_plugins("release-v0.11.2")
    device.old_cod()
    write(device.cod / "setup_service.sh", 'echo "cod-server" >> "$CALLS"\n')
    for name in ("plugins.bundle", "cod-v1.0.tar.gz"):
      (device.op / "payload" / name).write_bytes(b"truncated")
    r = self.boot(device)
    assert device.calls() == ["cod-server"]
    assert "not running" in r.stdout and "release-v1.0" in r.stdout
    assert "sha256" in (device.root / "payload_install.log").read_text()

  def test_plugins_cloned_by_first_boot_are_patched_in_the_same_boot(self, device):
    device.openpilot()
    (device.op / "payload" / "plugins.bundle").write_bytes(b"truncated")
    self.boot(device, set_up=False)
    assert device.branch() == "release-v1.0"
    assert device.calls() == self.full(device)

  @pytest.mark.parametrize("tree", [{"branch": "dev"}, {"payload": False}])
  def test_without_payload_nothing_changes(self, device, tree):
    device.openpilot(**{"channel": "v1.0", **tree})
    device.clone_plugins("release-v0.11.2")
    device.old_cod()
    write(device.cod / "setup_service.sh", 'echo "cod-server" >> "$CALLS"\n')
    self.boot(device)
    assert device.branch() == "release-v0.11.2"
    assert device.calls() == self.full(device)


class TestFirstBootSetup:
  def run(self, device, **extra) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(device.op / "first_boot_setup.sh")], env=device.env(**extra),
                          capture_output=True, text=True, timeout=60)

  def test_payload_needs_no_network(self, device):
    device.openpilot()
    r = self.run(device, PATH=stub_curl(device), CATPILOT_PLUGINS_URL=(device.root / "offline").as_uri())
    assert r.returncode == 0, r.stdout + r.stderr
    assert device.branch() == "release-v1.0" and device.cod_version() == "1.0"
    assert device.calls() == [f"install --target {device.op}"]
    assert device.marker.exists()

  def test_default_branch_is_never_cloned_on_a_release_with_payload(self, device):
    device.openpilot()
    (device.op / "payload" / "plugins.bundle").write_bytes(b"truncated")
    git(device.hub, "branch", "-q", "-D", "release-v1.0")
    r = self.run(device, PATH=stub_curl(device))
    assert r.returncode == 1
    assert not device.plugins.exists()
    assert not device.marker.exists()

  def test_branch_without_payload_still_uses_the_network(self, device, tmp_path):
    device.openpilot(payload=False)
    path = stub_curl(device, make_cod(tmp_path / "cod.tar.gz", "1.0"))
    r = self.run(device, PATH=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert device.branch() == "release-v1.0" and device.cod_version() == "1.0"
    assert f"install --target {device.op}" in device.calls()
    assert device.marker.exists()

  @pytest.mark.parametrize("tags", [(), ("v1.0.1", "v0.11.2", "v1.0.1-2027.01.15"), None],
                           ids=["no release", "only other channels", "request fails"])
  @pytest.mark.parametrize("payload", [False, True], ids=["no payload", "payload COD unusable"])
  def test_a_release_branch_never_takes_another_channels_cod(self, device, tmp_path, tags, payload):
    device.openpilot(payload=payload)
    if payload:
      (device.op / "payload" / "cod-v1.0.tar.gz").write_bytes(b"truncated")
    r = self.run(device, PATH=stub_curl(device, make_cod(tmp_path / "cod.tar.gz", "1.0.1"), tags=tags))
    assert r.returncode == 1, r.stdout + r.stderr
    assert not device.cod.exists()
    assert not device.marker.exists()
    assert not any("releases/latest" in c or "https://dl/" in c for c in device.calls())
    assert "No connect on device release for channel v1.0" in r.stdout

  @pytest.mark.parametrize("tag", ["v1.0", "v1.0-2027.01.15"])
  def test_a_release_branch_takes_a_release_of_its_channel(self, device, tmp_path, tag):
    device.openpilot(payload=False)
    r = self.run(device, PATH=stub_curl(device, make_cod(tmp_path / "cod.tar.gz", "1.0"), tags=("v1.0.1", tag)))
    assert r.returncode == 0, r.stdout + r.stderr
    assert device.cod_version() == "1.0"
    assert any(c.endswith(f"releases/tags/{tag}") for c in device.calls())

  def test_other_branches_still_fall_back_to_the_latest_release(self, device, tmp_path):
    device.openpilot(branch="dev", payload=False)
    r = self.run(device, PATH=stub_curl(device, make_cod(tmp_path / "cod.tar.gz", "1.0.1"), tags=()))
    assert r.returncode == 0, r.stdout + r.stderr
    assert device.cod_version() == "1.0.1"
