#!/usr/bin/env python3
"""The work of payload_install.sh: install the plugins bundle and the COD tarball of payload/.

  payload_install.py <openpilot dir> <plugins dir> <cod dir> <channel>

The plugins checkout is never deleted: one with local changes is moved to <dir>.old-<date>. A COD failure
is logged and leaves the installed COD as it was. Stdlib and git only, no network.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

PLUGINS_URL = os.environ.get("CATPILOT_PLUGINS_URL", "https://github.com/catpilot-dev/plugins.git")
# every branch: the checkout may come from a single-branch clone, and update checks need origin/<branch>
REFSPEC = "+refs/heads/*:refs/remotes/origin/*"
GIT_TIMEOUT = 300  # seconds, any one git command


def log(msg: str):
  print(f"[payload] {msg}", flush=True)


def sha256(path: Path) -> str:
  with open(path, "rb") as f:
    return hashlib.file_digest(f, "sha256").hexdigest()


def payload_file(payload: Path, name: str, expected: str) -> Path:
  if Path(name).name != name:
    raise ValueError(f"bad payload file name {name}")
  path = payload / name
  if sha256(path) != expected:
    raise ValueError(f"{path} does not have the sha256 of the manifest")
  return path


# ── plugins ──────────────────────────────────────────────────────────

def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
  """git on the checkout in repo, never on a repository above it."""
  return subprocess.run(["git", "-C", str(repo), f"--git-dir={repo / '.git'}", f"--work-tree={repo}",
                         "-c", "core.hooksPath=/dev/null", *args],
                        check=check, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT)


def commit_of(repo: Path, ref: str) -> str | None:
  r = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
  return r.stdout.strip() if r.returncode == 0 else None


def is_ancestor(repo: Path, old: str, new: str) -> bool:
  return git(repo, "merge-base", "--is-ancestor", old, new, check=False).returncode == 0


def is_clean_checkout(repo: Path) -> bool:
  if not (repo / ".git").is_dir() or commit_of(repo, "HEAD") is None:
    return False
  (repo / ".git" / "index.lock").unlink(missing_ok=True)  # left by a power cut; nothing else runs git here at boot
  status = git(repo, "status", "--porcelain", "--untracked-files=normal", check=False)
  return status.returncode == 0 and not status.stdout.strip()


def follow_origin(repo: Path, branch: str):
  """origin is GitHub, fetching every branch, and branch tracks it. The URL and refspec come first: with a
  single-branch refspec git cannot set the upstream and update checks report nothing."""
  has_origin = git(repo, "remote", "get-url", "origin", check=False).returncode == 0
  git(repo, "remote", "set-url" if has_origin else "add", "origin", PLUGINS_URL)
  git(repo, "config", "--replace-all", "remote.origin.fetch", REFSPEC)
  git(repo, "branch", "-q", f"--set-upstream-to=origin/{branch}", branch)


def contained_in(repo: Path, commit: str, refs: str) -> bool:
  return bool(git(repo, "for-each-ref", f"--contains={commit}", refs).stdout.strip())


def switch_in_place(repo: Path, bundle: Path, branch: str) -> bool:
  """Fetch the bundle into a clean checkout and check its branch out. False, with nothing changed, when
  that would hide commits only this device has: on the channel branch, or on a detached HEAD."""
  git(repo, "fetch", "-q", "--no-tags", str(bundle), f"refs/heads/{branch}")
  tip = commit_of(repo, "FETCH_HEAD")
  head = commit_of(repo, "HEAD")
  detached = git(repo, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0
  if detached and not is_ancestor(repo, head, tip) and not contained_in(repo, head, "refs"):
    return False
  local = commit_of(repo, f"refs/heads/{branch}")
  target = tip
  if local is not None and not is_ancestor(repo, local, tip):
    if not contained_in(repo, local, "refs/remotes"):
      return False
    if is_ancestor(repo, tip, local):
      target = local  # updated from GitHub before: never back to the payload's older commit
  remote = commit_of(repo, f"refs/remotes/origin/{branch}")
  if remote is None or is_ancestor(repo, remote, tip):
    git(repo, "update-ref", f"refs/remotes/origin/{branch}", tip)
  git(repo, "checkout", "-q", "-B", branch, target)
  follow_origin(repo, branch)
  return True


def move_aside(path: Path):
  stamp = time.strftime("%Y%m%d-%H%M%S")  # the clock may be wrong at boot, so never overwrite
  dest, n = Path(f"{path}.old-{stamp}"), 1
  while os.path.lexists(dest):
    n += 1
    dest = Path(f"{path}.old-{stamp}-{n}")
  os.rename(path, dest)
  log(f"kept the previous {path.name} as {dest}")


def clone_from_bundle(bundle: Path, plugins: Path, branch: str):
  """A fresh checkout, complete before it takes the place of what was there."""
  new = Path(f"{plugins}.new")
  shutil.rmtree(new, ignore_errors=True)
  try:
    plugins.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "-b", branch, str(bundle), str(new)], check=True, capture_output=True,
                   text=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT)
    follow_origin(new, branch)
    if not (new / "install.sh").is_file():
      raise ValueError("the bundle's branch has no install.sh")
    if os.path.lexists(plugins):
      move_aside(plugins)
    os.rename(new, plugins)
  finally:
    shutil.rmtree(new, ignore_errors=True)


def plugins_on_channel(plugins: Path, branch: str) -> bool:
  return ((plugins / "install.sh").is_file() and (plugins / ".git").is_dir()
          and git(plugins, "symbolic-ref", "-q", "--short", "HEAD", check=False).stdout.strip() == branch)


def install_plugins(payload: Path, manifest: dict, plugins: Path):
  branch = manifest["plugins_branch"]
  bundle = payload_file(payload, "plugins.bundle", manifest["bundle_sha256"])
  if not (is_clean_checkout(plugins) and switch_in_place(plugins, bundle, branch)):
    clone_from_bundle(bundle, plugins, branch)
  os.sync()
  log(f"plugins are on {branch} ({commit_of(plugins, 'HEAD')[:10]})")


# ── connect on device ────────────────────────────────────────────────

def cod_version(directory: Path) -> str:
  try:
    return (directory / "VERSION").read_text().strip()
  except OSError:
    return ""


def on_channel(version: str, channel: str) -> bool:
  return "v" + version.split("-", 1)[0] == channel


def remove(path: Path):
  if path.is_dir() and not path.is_symlink():
    shutil.rmtree(path)
  elif os.path.lexists(path):
    path.unlink()


def swap_in(release: Path, cod: Path):
  """Replace everything the release ships, as COD's self-update does (handlers/updates.py): copy next to the
  destination, swap by rename, put the old items back if one fails. What it does not ship, the data, stays.
  VERSION goes last, so an interrupted install is done again."""
  cod.mkdir(parents=True, exist_ok=True)
  names = sorted(os.listdir(release), key=lambda n: (n == "VERSION", n))
  staged, swapped = [], []
  try:
    for name in names:
      new = cod / f".{name}.cod-new"
      remove(new)
      staged.append(new)
      if (release / name).is_dir() and not (release / name).is_symlink():
        shutil.copytree(release / name, new, symlinks=True)
      else:
        shutil.copy2(release / name, new, follow_symlinks=False)
    os.sync()
    for name, new in zip(names, staged, strict=True):
      dst, old = cod / name, cod / f".{name}.cod-old"
      remove(old)
      had = os.path.lexists(dst)
      if had:
        os.rename(dst, old)
      swapped.append((dst, old if had else None))
      os.rename(new, dst)
  except BaseException:
    for dst, old in reversed(swapped):
      remove(dst)
      if old is not None:
        os.rename(old, dst)
    raise
  else:
    for _dst, old in swapped:
      if old is not None:
        remove(old)
    os.sync()
  finally:
    for new in staged:
      remove(new)


def install_cod(payload: Path, manifest: dict, cod: Path, channel: str):
  tarball = payload_file(payload, manifest["cod_file"], manifest["cod_sha256"])
  cod.parent.mkdir(parents=True, exist_ok=True)
  with tempfile.TemporaryDirectory(prefix=".cod-payload-", dir=cod.parent) as staging:
    with tarfile.open(tarball, "r:gz") as tar:
      tar.extractall(staging, filter="data")
    entries = [Path(staging) / name for name in os.listdir(staging)]
    release = entries[0] if len(entries) == 1 and entries[0].is_dir() else Path(staging)
    version = cod_version(release)
    if not on_channel(version, channel):
      raise ValueError(f"the payload's COD is version '{version}', not one of {channel}")
    swap_in(release, cod)
  log(f"connect on device {version} installed")


def main(argv: list[str]) -> int:
  openpilot, plugins, cod, channel = Path(argv[0]), Path(argv[1]), Path(argv[2]), argv[3]
  payload = openpilot / "payload"
  try:
    manifest = json.loads((payload / "manifest.json").read_text())
    if (manifest["format"], manifest["channel"], manifest["plugins_branch"]) != (1, channel, f"release-{channel}"):
      raise ValueError(f"it is for channel {manifest['channel']}, format {manifest['format']}")
  except (OSError, ValueError, KeyError, TypeError) as e:
    log(f"payload/manifest.json cannot be used on release-{channel}: {e}")
    return 1

  if not plugins_on_channel(plugins, f"release-{channel}"):
    try:
      install_plugins(payload, manifest, plugins)
    except Exception as e:
      log(f"plugins not installed: {e}{getattr(e, 'stderr', None) or ''}")
  if not on_channel(cod_version(cod), channel):
    try:
      install_cod(payload, manifest, cod, channel)
    except Exception as e:
      log(f"connect on device not installed: {e}")
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
