"""An update must install over files changed in a submodule: c3_compat patches panda/python/*.py on a comma three
at every boot, and git refuses to switch the submodule's commit over them without --force."""
import subprocess

import pytest

from openpilot.system.updated import updated


def git(cwd, *args):
  return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text):
  (repo / name).write_text(text)
  git(repo, "add", "-A")
  git(repo, "commit", "-qm", text)


@pytest.fixture
def device(tmp_path, monkeypatch):
  """(checkout on release-a with a patched panda, panda's commit on release-b)"""
  config = tmp_path / "gitconfig"
  config.write_text('[user]\nname=t\nemail=t@example.com\n[protocol "file"]\nallow=always\n')
  monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
  panda, server, checkout = (tmp_path / n for n in ("panda", "server", "checkout"))
  for repo in (panda, server):
    repo.mkdir()
    git(repo, "init", "-q", "-b", "release-a")
  commit(panda, "spi.py", "old")
  git(server, "submodule", "add", "-q", str(panda), "panda")
  commit(server, "launch.sh", "old")
  commit(panda, "spi.py", "new")
  commit(panda, "usb.py", "new file")
  git(server, "checkout", "-qb", "release-b")
  git(server / "panda", "pull", "-q", "origin", "release-a")
  commit(server, "launch.sh", "new")
  git(tmp_path, "clone", "-q", "--recurse-submodules", "-b", "release-a", str(server), str(checkout))
  (checkout / "panda/spi.py").write_text("old, patched at boot")
  (checkout / "panda/usb.py").write_text("added at boot")
  (checkout / "launch.sh").write_text("patched at boot")
  return checkout, git(panda, "rev-parse", "HEAD")


class FakeParams:
  def put(self, *args, **kwargs):
    pass

  put_bool = put

  def get(self, key, **kwargs):
    return "release-b"


def test_update_over_changed_submodule_files(device, monkeypatch):
  checkout, panda_commit = device
  finalized = []
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(checkout))
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "finalize_update", lambda: finalized.append(True))
  updater = updated.Updater.__new__(updated.Updater)
  updater.params = FakeParams()
  updater.fetch_update()
  assert finalized
  assert git(checkout / "panda", "rev-parse", "HEAD") == panda_commit
  assert (checkout / "launch.sh").read_text() == "new"
  assert (checkout / "panda/spi.py").read_text() == "new"
  assert (checkout / "panda/usb.py").read_text() == "new file"
  assert git(checkout, "status", "--short", "--ignore-submodules=none") == ""
