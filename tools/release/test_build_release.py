"""Release builder: one generated commit (source + payload) and everything it refuses.

All on small temporary repos. Wheels come from file:// URLs, the LFS server is a local one, and pip runs
with PIP_NO_INDEX against fake wheels, so nothing here touches the network.
"""
import base64
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import textwrap
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_release as br

BIG = "openpilot/selfdrive/modeld/models/big_driving_tinygrad.pkl"
SUBMODULE_SHA = "1" * 40

# the two functions of plugins/c3_compat/venv_sync.py the builder uses, over a lock whose package
# entries are read directly (no dependency walk)
VENV_SYNC_STUB = '''
import tomllib
from config import OPENPILOT_DIR  # the real module imports the shared config one directory up


class PackageInfo:
  def __init__(self, name, version, wheel_url="", wheel_hash=""):
    self.name, self.version, self.wheel_url, self.wheel_hash = name, version, wheel_url, wheel_hash


def parse_lock_packages(lock_text, runtime_only=False):
  assert runtime_only, "the payload carries the runtime wheels"
  out = {}
  for pkg in tomllib.loads(lock_text)["package"]:
    wheels = pkg.get("wheels", [])
    w = wheels[0] if wheels else {}
    out[pkg["name"]] = PackageInfo(pkg["name"], pkg["version"], w.get("url", ""), w.get("hash", "").removeprefix("sha256:"))
  return out
'''


def sh(cwd, *args, env=None) -> str:
  return subprocess.run(list(args), cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def git(cwd, *args) -> str:
  return sh(cwd, "git", *args)


def sha(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()


def write(path: Path, data) -> Path:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(data if isinstance(data, bytes) else data.encode())
  return path


def pointer(data: bytes) -> bytes:
  return f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha(data)}\nsize {len(data)}\n".encode()


def init_repo(path: Path) -> Path:
  path.mkdir(parents=True)
  git(path, "init", "-q", "-b", "work")
  return path


def commit_all(repo: Path, msg="c") -> str:
  git(repo, "add", "-A")
  git(repo, "commit", "-qm", msg, "--allow-empty")
  return git(repo, "rev-parse", "HEAD").strip()


def make_wheel(directory: Path, name: str, version: str, requires: tuple[str, ...] = ()) -> Path:
  """A minimal wheel pip download accepts."""
  mod = name.replace("-", "_")
  path = directory / f"{mod}-{version}-py3-none-any.whl"
  files = {
    f"{mod}/__init__.py": b"",
    f"{mod}-{version}.dist-info/METADATA": (f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" +
                                          "".join(f"Requires-Dist: {r}\n" for r in requires)).encode(),
    f"{mod}-{version}.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
  }
  record = "".join(f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).decode().rstrip('=')},{len(d)}\n"
                   for n, d in files.items())
  files[f"{mod}-{version}.dist-info/RECORD"] = (record + f"{mod}-{version}.dist-info/RECORD,,\n").encode()
  directory.mkdir(parents=True, exist_ok=True)
  with zipfile.ZipFile(path, "w") as z:
    for n, d in files.items():
      z.writestr(n, d)
  return path


def make_cod(path: Path, version="1.0", requirements: str | None = "# none\n") -> Path:
  files = {"connect-on-device/VERSION": version + "\n", "connect-on-device/server.py": "print('cod')\n"}
  if requirements is not None:
    files["connect-on-device/requirements.txt"] = requirements
  with tarfile.open(path, "w:gz") as tar:
    for name, text in files.items():
      info = tarfile.TarInfo(name)
      info.size = len(text.encode())
      tar.addfile(info, io.BytesIO(text.encode()))
  return path


def pip_312() -> str:
  """A pip on Python 3.12 (the openpilot venv has none)."""
  for python in (sys.executable, shutil.which("python3"), shutil.which("python3.12")):
    if python:
      r = subprocess.run([python, "-m", "pip", "--version"], capture_output=True, text=True)
      if r.returncode == 0 and "(python 3.12)" in r.stdout:
        return shlex.join([python, "-m", "pip"])
  pytest.skip("no Python 3.12 pip to resolve COD's requirements with")


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
  cfg = write(tmp_path / "gitconfig", "[user]\n name = t\n email = t@example.com\n[init]\n defaultBranch = work\n")
  monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
  monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")  # no test may reach the real remote


class LfsServer(ThreadingHTTPServer):
  """The LFS batch API over the objects in `has`, answering as huggingface.co does."""
  def __init__(self):
    self.has: set[str] = set()
    self.asked: list[str] = []
    super().__init__(("127.0.0.1", 0), LfsHandler)
    threading.Thread(target=self.serve_forever, daemon=True).start()

  @property
  def url(self) -> str:
    return f"http://127.0.0.1:{self.server_address[1]}/lfs"


class LfsHandler(BaseHTTPRequestHandler):
  def do_POST(self):
    request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    assert self.path == "/lfs/objects/batch" and request["operation"] == "download"
    self.server.asked += [o["oid"] for o in request["objects"]]
    objects = [{**o, "actions": {"download": {"href": "x"}}} if o["oid"] in self.server.has
               else {**o, "error": {"code": 404, "message": "Object does not exist"}} for o in request["objects"]]
    self.send_response(200)
    self.end_headers()
    self.wfile.write(json.dumps({"transfer": "basic", "objects": objects}).encode())

  def log_message(self, *args):
    pass


class World:
  """A source repo with LFS pointers, a plugins repo, a COD tarball and a wheel 'index'."""
  def __init__(self, root: Path):
    self.root = root
    self.model = b"model-bytes" * 500
    self.icon = b"\x89PNG-icon-bytes"
    self.lfs = LfsServer()
    self.lfs.has = {sha(self.model), sha(self.icon)}  # not the big model, as on the real server
    self.wheels = root / "wheels"
    self.lock_wheels = {name: make_wheel(self.wheels, name, ver)
                        for name, ver in (("alpha", "1.0"), ("pycapnp", "2.1.0"))}
    self.cache = root / "cache"
    self.remote = root / "remote.git"  # stands for catpilot on GitHub
    git(root, "init", "-q", "--bare", self.remote.name)
    self.out = root / "out"
    self.report = root / "report.sha256"
    self.source = self.make_source()
    self.plugins = self.make_plugins()
    self.cod = make_cod(root / "cod-v1.0.tar.gz")

  def lock(self) -> str:
    entries = []
    for name, ver in (("alpha", "1.0"), ("pycapnp", "2.1.0")):
      w = self.lock_wheels[name]
      entries.append(f'[[package]]\nname = "{name}"\nversion = "{ver}"\n' +
                     f'wheels = [{{ url = "{w.as_uri()}", hash = "sha256:{sha(w.read_bytes())}" }}]\n')
    return "\n".join(entries)

  def make_source(self) -> Path:
    repo = init_repo(self.root / "source")
    routed = ("*.onnx", "*.png", "openpilot/selfdrive/modeld/models/big_*")
    write(repo / ".gitattributes", "* text=auto eol=lf\n" + "".join(f"{p} filter=lfs diff=lfs merge=lfs -text\n" for p in routed))
    write(repo / ".lfsconfig", f"[lfs]\n  url = {self.lfs.url}\n  fetchexclude = openpilot/selfdrive/modeld/models/big_*\n")
    write(repo / "openpilot/selfdrive/modeld/models/driving.onnx", pointer(self.model))
    write(repo / "openpilot/selfdrive/assets/icon.png", pointer(self.icon))
    write(repo / BIG, pointer(b"a big model that is never fetched"))
    write(repo / "README.md", "readme\n")
    write(repo / "uv.lock", self.lock())
    write(repo / "SConstruct", "import os\n")
    os.symlink("README.md", repo / "link.md")
    git(repo, "add", "-A")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{SUBMODULE_SHA},panda")
    git(repo, "commit", "-qm", "source")
    (repo / "panda").mkdir()  # an uninitialised submodule
    return repo

  def make_plugins(self) -> Path:
    repo = init_repo(self.root / "plugins")
    write(repo / ".gitattributes", "*.so filter=lfs diff=lfs merge=lfs -text\n")
    write(repo / "install.sh", "#!/bin/bash\n")
    write(repo / "plugins/config.py", 'OPENPILOT_DIR = "/data/openpilot"\n')
    write(repo / "plugins/c3_compat/venv_sync.py", VENV_SYNC_STUB)
    commit_all(repo, "plugins")
    return repo

  def args(self, **over) -> list[str]:
    a = {"source": self.source, "plugins": self.plugins, "plugins-commit": "HEAD", "cod": self.cod,
         "channel": "v1.0", "out": self.out, "cache": self.cache, "report": self.report,
         "remote": self.remote.as_uri()}
    a.update({k.replace("_", "-"): v for k, v in over.items()})
    return [x for k, v in a.items() if v is not None
            for x in ([f"--{k}"] if v is True else [f"--{k}", str(v)])]

  def build(self, **over) -> str:
    return br.build(br.parse_args(self.args(**over)))

  def show(self, commit: str, path: str) -> bytes:
    return subprocess.run(["git", "-C", self.out, "cat-file", "blob", f"{commit}:{path}"],
                          check=True, capture_output=True).stdout

  def files(self, commit: str) -> dict[str, str]:
    out = git(self.out, "ls-tree", "-r", commit)
    return {line.split("\t")[1]: line.split("\t")[0] for line in out.splitlines()}


@pytest.fixture
def world(tmp_path):
  w = World(tmp_path)
  yield w
  w.lfs.shutdown()
  w.lfs.server_close()


def refused(world, match: str, **over):
  with pytest.raises(br.BuildError, match=match):
    world.build(**over)
  if world.out.exists():
    assert git(world.out, "branch", "--list", "release-*") == "", "a refused build must leave no release branch"


class TestBuild:
  def test_tree_is_the_source_and_the_payload(self, world):
    commit = world.build()
    src = git(world.source, "rev-parse", "HEAD").strip()
    assert git(world.out, "rev-parse", "release-v1.0").strip() == commit
    source = git(world.source, "rev-parse", "HEAD").strip()
    assert git(world.out, "rev-list", "--parents", "-n1", commit).split() == [commit, source], "the release sits on its source commit"
    assert f"source: {src}" in git(world.out, "log", "-1", "--format=%B", commit)

    files = world.files(commit)
    source_files = {line.split("\t")[1]: line.split("\t")[0]
                    for line in git(world.source, "ls-tree", "-r", "HEAD").splitlines()}
    assert {p: m for p, m in files.items() if not p.startswith("payload/")} == source_files  # submodule and symlink too
    assert world.show(commit, "openpilot/selfdrive/modeld/models/driving.onnx") == pointer(world.model)
    assert files["panda"].startswith("160000")
    assert set(files) > set(source_files)

  def test_payload(self, world):
    commit = world.build()
    m = json.loads(world.show(commit, "payload/manifest.json"))
    assert m["format"] == 1
    assert m["channel"] == "v1.0"
    assert m["source_commit"] == git(world.source, "rev-parse", "HEAD").strip()
    assert m["plugins_commit"] == git(world.plugins, "rev-parse", "HEAD").strip()
    assert m["plugins_branch"] == "release-v1.0"
    assert m["cod_version"] == "1.0"
    assert m["cod_file"] == "cod-v1.0.tar.gz"
    assert m["cod_sha256"] == sha(world.cod.read_bytes()) == sha(world.show(commit, "payload/cod-v1.0.tar.gz"))
    bundle = world.show(commit, "payload/plugins.bundle")
    assert m["bundle_sha256"] == sha(bundle)
    assert set(m["wheels"]) == {p.name for p in world.lock_wheels.values()}
    for name, digest in m["wheels"].items():
      assert sha(world.show(commit, f"payload/wheels/{name}")) == digest

    write(world.root / "p.bundle", bundle)
    git(world.root, "clone", "-q", "-b", "release-v1.0", "p.bundle", "from_bundle")
    assert git(world.root / "from_bundle", "rev-parse", "HEAD").strip() == m["plugins_commit"]
    assert git(world.plugins, "branch", "--list", "release-v1.0") == "", "the input repo must not be touched"

  def test_cod_requirements_become_payload_wheels(self, world, monkeypatch):
    index = world.root / "index"
    make_wheel(index, "beta", "2.0")
    make_wheel(index, "alpha", "1.0")
    make_wheel(index, "alpha", "1.5")  # the lock's pin must win
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(index))
    make_cod(world.cod, requirements="beta==2.0\nalpha>=1.0\n")
    commit = world.build(pip=pip_312())
    m = json.loads(world.show(commit, "payload/manifest.json"))
    assert set(m["wheels"]) == {"alpha-1.0-py3-none-any.whl", "pycapnp-2.1.0-py3-none-any.whl", "beta-2.0-py3-none-any.whl"}
    assert m["wheels"]["beta-2.0-py3-none-any.whl"] == sha((index / "beta-2.0-py3-none-any.whl").read_bytes())
    assert m["wheels"]["alpha-1.0-py3-none-any.whl"] == sha(world.lock_wheels["alpha"].read_bytes())

  def test_payload_wheels_alone_satisfy_cods_requirements(self, world, monkeypatch):
    """The whole dependency closure, as a device without network resolves it (pip --no-index)."""
    index = world.root / "index"
    make_wheel(index, "aio", "3.0", ("dep-a>=1", 'dep-b ; python_version < "3.13"', "alpha"))
    make_wheel(index, "dep-a", "1.2", ("dep-c",))
    make_wheel(index, "dep-b", "4.0")
    make_wheel(index, "dep-c", "0.5")
    make_wheel(index, "alpha", "1.0")
    requirements = "aio==3.0\n"
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(index))
    make_cod(world.cod, requirements=requirements)
    pip = pip_312()
    commit = world.build(pip=pip)
    monkeypatch.delenv("PIP_FIND_LINKS")

    m = json.loads(world.show(commit, "payload/manifest.json"))
    wheels = world.root / "payload_wheels"
    for name, digest in m["wheels"].items():
      data = world.show(commit, f"payload/wheels/{name}")
      assert sha(data) == digest
      write(wheels / name, data)
    write(world.root / "requirements.txt", requirements)
    sh(world.root, *shlex.split(pip), "download", "-q", "--no-index", "--find-links", str(wheels),
       "-d", str(world.root / "resolved"), "-r", "requirements.txt")
    assert {p.name.split("-")[0] for p in (world.root / "resolved").iterdir()} == {"aio", "dep_a", "dep_b", "dep_c", "alpha"}

  def test_venv_sync_list_wheels_is_used_when_there(self, world):
    stub = VENV_SYNC_STUB.replace("def parse_lock_packages", "def walk") + textwrap.dedent("""
      def list_wheels(lock_text):
        return [{"name": n, "version": p.version, "url": p.wheel_url, "sha256": p.wheel_hash}
                for n, p in walk(lock_text, runtime_only=True).items()]
    """)
    write(world.plugins / "plugins/c3_compat/venv_sync.py", stub)
    commit_all(world.plugins)
    m = json.loads(world.show(world.build(), "payload/manifest.json"))
    assert set(m["wheels"]) == {p.name for p in world.lock_wheels.values()}

  def test_report_lists_the_payload(self, world):
    commit = world.build()
    report = world.report.read_text()
    assert commit in report
    assert f"{sha(world.cod.read_bytes())}  {world.cod.stat().st_size}  payload/cod-v1.0.tar.gz\n" in report

  def test_rolling_cod_of_the_channel_is_accepted(self, world):
    make_cod(world.cod, version="1.0-2027.01.15")
    m = json.loads(world.show(world.build(), "payload/manifest.json"))
    assert m["cod_version"] == "1.0-2027.01.15"

  def test_the_lfs_server_is_asked_for_all_but_the_excluded_files(self, world):
    world.build()
    assert sorted(world.lfs.asked) == sorted([sha(world.model), sha(world.icon)])

  def test_the_lfs_server_is_asked_in_batches(self, world, monkeypatch):
    monkeypatch.setattr(br, "LFS_BATCH", 1)
    world.build()
    assert sorted(world.lfs.asked) == sorted([sha(world.model), sha(world.icon)])

  def test_source_commit_of_a_worktree_with_unfetched_pointers_is_clean(self, world):
    """LFS filters make an untouched binary blob look modified; content equal to the commit is not dirty."""
    write(world.source / "fixture.npz", b"a real blob, committed before npz was routed to LFS")
    commit_all(world.source, "npz")
    write(world.source / ".gitattributes", (world.source / ".gitattributes").read_text() + "*.npz filter=lfs -text\n")
    commit_all(world.source, "route npz")
    cfg = Path(os.environ["GIT_CONFIG_GLOBAL"])
    cfg.write_text(cfg.read_text() + '[filter "lfs"]\n clean = echo changed\n required = true\n')
    os.utime(world.source / "fixture.npz", (0, 0))
    assert "fixture.npz" in git(world.source, "status", "--porcelain")
    world.build()

  def test_smudged_lfs_files_in_the_worktree_are_clean(self, world):
    write(world.source / "openpilot/selfdrive/assets/icon.png", world.icon)
    world.build()


class TestStacking:
  def test_later_release_stacks_on_the_previous_one(self, world):
    first = world.build()
    write(world.source / "README.md", "new\n")
    commit_all(world.source, "change")
    second = world.build(previous=first)
    source = git(world.source, "rev-parse", "HEAD").strip()
    assert git(world.out, "rev-list", "--parents", "-n1", second).split() == [second, first, source]
    assert git(world.out, "rev-parse", "release-v1.0").strip() == second
    assert world.show(second, "README.md") == b"new\n"
    m = json.loads(world.show(second, "payload/manifest.json"))
    assert m["source_commit"] == git(world.source, "rev-parse", "HEAD").strip()

  def test_previous_is_fetched_from_the_source_repo_into_a_new_scratch_clone(self, world):
    first = world.build()
    git(world.source, "fetch", "-q", str(world.out), "release-v1.0:refs/remotes/origin/release-v1.0")
    second = world.build(out=world.root / "out2", previous=first)
    assert git(world.root / "out2", "rev-list", "--parents", "-n1", second).split() == [second, first]

  def test_previous_may_be_a_ref_name_only_the_source_repo_knows(self, world):
    first = world.build()
    git(world.source, "fetch", "-q", str(world.out), "release-v1.0:refs/remotes/origin/release-v1.0")
    second = world.build(out=world.root / "out2", previous="origin/release-v1.0")
    assert git(world.root / "out2", "rev-list", "--parents", "-n1", second).split() == [second, first]

  def test_the_release_carries_the_source_history(self, world):
    write(world.source / "README.md", "second\n")
    commit_all(world.source, "second")
    history = git(world.source, "rev-list", "HEAD").split()
    commit = world.build()
    git(world.out, "push", "-q", world.remote.as_uri(), "release-v1.0")
    assert git(world.remote, "rev-list", "--topo-order", "release-v1.0").split() == [commit, *history]

  def test_a_shallow_source_gives_the_same_parent(self, world):
    write(world.source / "README.md", "second\n")
    commit_all(world.source, "second")
    git(world.root, "clone", "-q", "--depth=1", world.source.as_uri(), "shallow-source")
    commit = world.build(source=world.root / "shallow-source")
    source = git(world.source, "rev-parse", "HEAD").strip()
    assert git(world.out, "rev-list", "--parents", "-n1", commit).split() == [commit, source]

  def test_refuses_without_previous_when_the_remote_has_the_branch(self, world):
    git(world.source, "push", "-q", world.remote.as_uri(), "HEAD:refs/heads/release-v1.0")
    refused(world, "exists already on .*remote.git")

  def test_another_channels_branch_on_the_remote_does_not_count(self, world):
    git(world.source, "push", "-q", world.remote.as_uri(), "HEAD:refs/heads/release-v1.0.1",
        "HEAD:refs/heads/old/release-v1.0")
    world.build()

  def test_refuses_when_the_remote_cannot_be_asked(self, world):
    refused(world, "cannot ask .*--restart", remote=(world.root / "nowhere.git").as_uri())

  def test_previous_does_not_need_the_remote(self, world):
    first = world.build()
    world.build(previous=first, remote=(world.root / "nowhere.git").as_uri())

  def test_restart_begins_the_branch_again_at_the_source_commit(self, world):
    first = world.build()
    git(world.source, "push", "-q", world.remote.as_uri(), "HEAD:refs/heads/release-v1.0")
    git(world.source, "update-ref", "refs/remotes/origin/release-v1.0", "HEAD")
    write(world.source / "README.md", "again\n")
    commit_all(world.source, "change")
    again = world.build(restart=True)
    source = git(world.source, "rev-parse", "HEAD").strip()
    assert git(world.out, "rev-list", "--parents", "-n1", again).split() == [again, source]
    assert first not in git(world.out, "rev-list", again).split()
    world.build(restart=True, out=world.root / "out2", remote=(world.root / "nowhere.git").as_uri())

  def test_restart_and_previous_exclude_each_other(self, world):
    first = world.build()
    with pytest.raises(br.BuildError, match="--restart"):
      world.build(previous=first, restart=True)

  def test_the_remote_defaults_to_the_published_catpilot_repo(self):
    args = br.parse_args(["--plugins", "p", "--cod", "c", "--channel", "v1.0", "--out", "o"])
    assert args.remote == "https://github.com/catpilot-dev/catpilot.git"

  def test_refuses_to_rewrite_an_existing_release_branch(self, world):
    first = world.build()
    with pytest.raises(br.BuildError, match="--previous"):
      world.build()
    assert git(world.out, "rev-parse", "release-v1.0").strip() == first

  def test_refuses_without_previous_when_the_source_knows_the_published_branch(self, world):
    git(world.source, "update-ref", "refs/remotes/origin/release-v1.0", "HEAD")
    refused(world, "--previous")

  def test_refuses_a_previous_that_is_not_a_release_of_this_channel(self, world):
    refused(world, "not a generated release commit", previous=git(world.source, "rev-parse", "HEAD").strip())
    first = world.build()
    make_cod(world.cod, version="1.0.1")
    with pytest.raises(br.BuildError, match=r"channel v1\.0"):
      world.build(previous=first, channel="v1.0.1", out=world.out)


class TestRefusals:
  @pytest.mark.parametrize("channel", ["1.0", "v1", "v1.0-rc1", "v1.0.1.2", "v1.0 ", "release-v1.0"])
  def test_bad_channel_name(self, world, channel):
    refused(world, "channel", channel=channel)

  def test_modified_source(self, world):
    write(world.source / "README.md", "edited\n")
    refused(world, "uncommitted changes")

  def test_untracked_file_in_source(self, world):
    write(world.source / "forgotten.py", "x = 1\n")
    refused(world, "uncommitted changes")

  def test_staged_change_in_source(self, world):
    write(world.source / "README.md", "edited\n")
    git(world.source, "add", "README.md")
    git(world.source, "show", "HEAD:README.md")
    write(world.source / "README.md", "readme\n")
    refused(world, "uncommitted changes")

  def test_dirty_plugins(self, world):
    write(world.plugins / "install.sh", "#!/bin/bash\necho edited\n")
    refused(world, "uncommitted changes")

  def test_pointer_git_lfs_cannot_read(self, world):
    write(world.source / "odd.bin", pointer(b"x").replace(b"size 1", b"size 1\nextra yes"))
    commit_all(world.source)
    refused(world, "odd.bin: LFS pointer")

  def test_lfs_file_missing_on_the_server(self, world):
    """git-lfs would stop the install of every device there."""
    world.lfs.has.remove(sha(world.icon))
    refused(world, r"missing on .*icon\.png")

  def test_lfs_server_that_cannot_be_asked(self, world):
    write(world.source / ".lfsconfig", "[lfs]\n  url = http://127.0.0.1:9/lfs\n")
    commit_all(world.source)
    refused(world, "cannot ask http://127.0.0.1:9/lfs")

  def test_lfsconfig_without_a_server(self, world):
    """openpilot 1.0's own .lfsconfig: only lfs.py can work with it, which AGNOS 12.8's installer does not run."""
    write(world.source / ".lfsconfig", "[lfs]\n  fetchexclude = *\n")
    commit_all(world.source)
    refused(world, "names no lfs.url")

  def test_lfs_attributed_file_in_plugins(self, world):
    write(world.plugins / "lib.so", b"\x7fELF not a pointer")
    commit_all(world.plugins)
    refused(world, "lib.so")

  def test_pointer_file_in_plugins(self, world):
    write(world.plugins / "model.bin", pointer(b"weights"))
    commit_all(world.plugins)
    refused(world, "model.bin")

  def test_file_over_the_size_limit(self, world, monkeypatch):
    assert br.MAX_FILE_BYTES == 95_000_000
    write(world.source / "large.bin", b"x" * 20_000)
    commit_all(world.source)
    monkeypatch.setattr(br, "MAX_FILE_BYTES", 19_999)
    refused(world, "large.bin")

  def test_wheel_not_matching_the_lock(self, world):
    make_wheel(world.wheels, "alpha", "1.0").write_bytes(b"tampered")
    refused(world, "alpha.*sha256")

  def test_corrupt_wheel_cache_is_fetched_again(self, world):
    commit = world.build()
    name = world.lock_wheels["alpha"].name
    digest = sha(world.lock_wheels["alpha"].read_bytes())
    write(world.cache / "wheels" / digest / name, b"truncated")
    second = world.build(previous=commit)
    assert sha(world.show(second, f"payload/wheels/{name}")) == digest

  def test_cod_requirements_that_do_not_resolve_from_the_payload(self, world, monkeypatch):
    """The lock's wheel replaces the index's of the same version; what only it needs would be missing."""
    make_wheel(world.wheels, "alpha", "1.0", ("gamma",))
    write(world.source / "uv.lock", world.lock())
    commit_all(world.source)
    index = world.root / "index"
    make_wheel(index, "alpha", "1.0")
    make_wheel(index, "gamma", "1.0")
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(index))
    make_cod(world.cod, requirements="alpha\n")
    refused(world, "do not resolve from payload/wheels", pip=pip_312())

  def test_lock_without_the_pinned_pycapnp(self, world):
    write(world.source / "uv.lock", world.lock().replace('version = "2.1.0"', 'version = "2.2.2"'))
    commit_all(world.source)
    refused(world, "pycapnp")

  @pytest.mark.parametrize("version", ["1.0.1", "1.1", "0.11.2", "v1.0.1", "1.0rc"])
  def test_cod_of_another_channel(self, world, version):
    make_cod(world.cod, version=version)
    refused(world, "VERSION")

  def test_cod_without_requirements(self, world):
    make_cod(world.cod, requirements=None)
    refused(world, "requirements.txt")

  def test_source_that_is_already_a_release_commit(self, world):
    write(world.source / "payload/manifest.json", "{}")
    commit_all(world.source)
    refused(world, "payload")

  def test_shallow_plugins_repo(self, world):
    commit_all(world.plugins, "second")
    git(world.root, "clone", "-q", "--depth=1", world.plugins.as_uri(), "shallow")
    refused(world, "shallow", plugins=world.root / "shallow")


class TestBuildImports:
  """The release is refused when its build on a comma three would stop with ModuleNotFoundError."""

  def source(self, world, files: dict[str, str]):
    for path, text in files.items():
      write(world.source / path, text)
    commit_all(world.source, "build scripts")

  def submodule(self, world, path: str, files: dict[str, str]) -> Path:
    """A checked out submodule of the source, pinned by a gitlink."""
    repo = init_repo(world.source / path)
    for name, text in files.items():
      write(repo / name, text)
    oid = commit_all(repo, path)
    modules = world.source / ".gitmodules"
    write(modules, (modules.read_text() if modules.exists() else "") + f'[submodule "{path}"]\n  path = {path}\n  url = x\n')
    git(world.source, "add", ".gitmodules")
    git(world.source, "update-index", "--add", "--cacheinfo", f"160000,{oid},{path}")
    git(world.source, "commit", "-qm", f"submodule {path}")
    return repo

  def test_a_module_nothing_provides(self, world):
    self.source(world, {"SConstruct": "import os\nimport eigen\n"})
    refused(world, r"eigen \(SConstruct\)")

  def test_wheels_the_standard_library_and_the_tree_provide(self, world):
    self.submodule(world, "opendbc_repo", {"opendbc/__init__.py": ""})
    self.source(world, {
      "openpilot/common/x.py": "",
      "SConstruct": "import os, sysconfig\nimport alpha.sub\nfrom openpilot.common import x\nimport opendbc\n",
    })
    world.build()

  def test_follows_the_scripts_a_comma_three_runs(self, world):
    root = textwrap.dedent("""\
      SConscript(['a/SConscript'])
      if arch == "comma_arm64":
        SConscript(["cam/SConscript"])
      if GetOption('extras') and arch != "comma_arm64":
        import desktop
        SConscript(['tools/SConscript'])
    """)
    self.source(world, {
      "SConstruct": root,
      "a/SConscript": "SConscript('sub/SConscript')\n",
      "a/sub/SConscript": "import deep\n",
      "cam/SConscript": "from camlib import x\n",
      "tools/SConscript": "import desktop_tool\n",
    })
    with pytest.raises(br.BuildError) as e:
      world.build()
    assert "camlib (cam/SConscript)" in str(e.value) and "deep (a/sub/SConscript)" in str(e.value)
    assert "desktop" not in str(e.value)

  def test_imports_by_name(self, world):
    self.source(world, {"SConstruct": textwrap.dedent("""\
      import importlib
      pkg_names = ['alpha', 'ncurses']
      pkgs = [importlib.import_module(name) for name in pkg_names]
      importlib.util.find_spec("raylib")
    """)})
    with pytest.raises(br.BuildError) as e:
      world.build()
    assert "ncurses" in str(e.value) and "raylib" in str(e.value) and "alpha" not in str(e.value)

  @pytest.mark.parametrize("script", ["import importlib\nimportlib.import_module(name())\n",
                                      "SConscript(scripts())\n"], ids=["import", "SConscript"])
  def test_refuses_what_it_cannot_read(self, world, script):
    self.source(world, {"SConstruct": script})
    refused(world, "cannot tell")

  def test_submodule_build_scripts_and_tools(self, world):
    self.submodule(world, "rednose_repo", {"rednose/SConscript": "import eigen\n",
                                           "site_scons/site_tools/filter.py": "import toolmod\n"})
    self.source(world, {"SConstruct": textwrap.dedent("""\
      env = Environment(toolpath=['#rednose_repo/site_scons/site_tools'])
      SConscript(['rednose_repo/rednose/SConscript'])
    """)})
    with pytest.raises(br.BuildError) as e:
      world.build()
    assert "eigen (rednose_repo/rednose/SConscript)" in str(e.value)
    assert "toolmod (rednose_repo/site_scons/site_tools/filter.py)" in str(e.value)

  def test_submodule_read_from_the_git_modules_directory(self, world):
    """A worktree of catpilot has its submodule folders empty; their commits are in the main repository."""
    repo = self.submodule(world, "msgq_repo", {"SConscript": "import eigen\n"})
    git(world.root, "clone", "-q", "--bare", repo, world.source / ".git" / "modules" / "msgq_repo")
    shutil.rmtree(repo)
    repo.mkdir()
    self.source(world, {"SConstruct": "SConscript(['msgq_repo/SConscript'])\n"})
    refused(world, r"eigen \(msgq_repo/SConscript\)")

  def test_refuses_a_build_script_in_a_submodule_it_cannot_read(self, world):
    self.source(world, {"SConstruct": "SConscript(['panda/SConscript'])\n"})
    refused(world, "cannot read submodule panda")

  def test_refuses_a_source_without_sconstruct(self, world):
    git(world.source, "rm", "-q", "SConstruct")
    commit_all(world.source)
    refused(world, "SConstruct")

  def test_a_module_of_the_stock_venv_must_be_listed(self, world, monkeypatch):
    self.source(world, {"SConstruct": "import eigen\n"})
    monkeypatch.setattr(br, "STOCK_VENV_MODULES", {"eigen": "a test"})
    world.build()


class TestDownloads:
  @pytest.fixture
  def flaky(self, monkeypatch):
    """urlopen that fails `failures` times with `error`, then works."""
    monkeypatch.setattr(br, "RETRY_DELAY_S", 0)
    real, calls = br.urllib.request.urlopen, []

    def install(failures, error):
      def urlopen(url, timeout):
        calls.append(url)
        if len(calls) <= failures:
          raise error
        return real(url, timeout=timeout)
      monkeypatch.setattr(br.urllib.request, "urlopen", urlopen)
      return calls
    return install

  @pytest.mark.parametrize("error", [TimeoutError("The read operation timed out"), ConnectionResetError("reset"),
                                     br.http.client.IncompleteRead(b"")])
  def test_a_network_failure_is_retried(self, tmp_path, flaky, error):
    data = write(tmp_path / "f", b"content")
    calls = flaky(3, error)
    assert br.fetch(data.as_uri(), sha(b"content"), tmp_path / "cache" / "f", "f").read_bytes() == b"content"
    assert len(calls) == 4

  def test_gives_up_after_four_attempts(self, tmp_path, flaky):
    calls = flaky(99, TimeoutError("timed out"))
    with pytest.raises(br.BuildError, match=r"download of .* failed"):
      br.fetch("file:///x", "0" * 64, tmp_path / "f", "f")
    assert len(calls) == 4
    assert list(tmp_path.glob("f*")) == []

  def test_a_missing_object_is_not_retried(self, tmp_path, flaky):
    calls = flaky(99, br.urllib.error.HTTPError("u", 404, "Not Found", None, None))
    with pytest.raises(br.BuildError):
      br.fetch("https://example.invalid/x", "0" * 64, tmp_path / "f", "f")
    assert len(calls) == 1


def test_command_line_reports_a_refusal(world):
  r = subprocess.run([sys.executable, br.__file__, *world.args(channel="nope")], capture_output=True, text=True)
  assert r.returncode == 1
  assert "channel" in r.stderr and "Traceback" not in r.stderr


def test_docstring_mentions_every_option():
  doc = textwrap.dedent(br.__doc__)
  for option in ("--plugins", "--cod", "--channel", "--out", "--previous", "--remote", "--restart"):
    assert option in doc
