#!/usr/bin/env python3
"""Build the release branch of a catpilot channel: one generated commit on top of a source commit.

The branch release-<channel> carries the source tree, unchanged, and payload/: manifest.json, the plugins
repo as a git bundle, the COD release tarball and the Python wheels a comma three needs beyond AGNOS 12.8
(see payload_install.sh and DESIGN.md). LFS files stay pointers, as in openpilot. An install or update
downloads them from the server .lfsconfig names, so the build is refused if one is missing there. Nothing is pushed or published: the commit is left in a local repository.

  build_release.py --plugins <repo> [--plugins-commit <rev>] --cod <cod-vX.Y.tar.gz> \\
                   --channel vX.Y --out <scratch repo> [--source <repo>] [--source-commit <rev>]

  --out       a scratch clone or worktree; created if missing. The commit goes to its branch release-<channel>.
  --previous  the generated commit published before on this channel; the new one is stacked on it, so the
              branch is never force-pushed. The source commit is a parent of every release, so the branch
              shows openpilot's history, catpilot's commits on top, then the release.
  --remote    the catpilot repository releases are pushed to, only read (default the GitHub one). Without
              --previous the build is refused if release-<channel> exists there or in the source repo.
  --restart   rehearsals only: begin again at the source commit although release-<channel> exists already,
              without asking the remote
  --cache     downloads are kept here (default ~/.cache/catpilot-release)
  --report    sha256 report of the payload (default <out>.release-<channel>.sha256)
  --pip       pip command used to resolve COD's requirements; must run on Python 3.12
"""
import argparse
import ast
import concurrent.futures
import fnmatch
import hashlib
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

CHANNEL_RE = re.compile(r"v\d+\.\d+(\.\d+)?")
COD_VERSION_RE = re.compile(r"\d+\.\d+(\.\d+)?(-\d{4}\.\d{2}\.\d{2})?")
POINTER_RE = re.compile(rb"\Aversion https://git-lfs\.github\.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n\Z")
# anything that looks like a pointer, whether or not POINTER_RE reads it
POINTER_PREFIXES = (b"version https://git-lfs.github.com/spec/", b"version https://hawser.github.com/spec/")
POINTER_MAX_BYTES = 1024
MAX_FILE_BYTES = 95_000_000  # GitHub refuses 100 MiB
PYCAPNP_VERSION = "2.1.0"  # held there by c3_compat's boot_patch.sh
# build imports that only AGNOS 12.8's stock venv provides: {module: why that copy will do}
STOCK_VENV_MODULES: dict[str, str] = {}
ZERO = "0" * 40
CATPILOT_URL = "https://github.com/catpilot-dev/catpilot.git"
REMOTE_TIMEOUT_S = 60
DOWNLOAD_ATTEMPTS = 4
RETRY_DELAY_S = 2  # doubled after each failed attempt
LFS_BATCH = 100
# AGNOS 12.8: CPython 3.12 on aarch64, glibc 2.39
PIP_TARGET = ["--only-binary=:all:", "--python-version", "3.12", "--implementation", "cp",
              "--abi", "cp312", "--abi", "abi3", "--abi", "none", "--platform", "manylinux2014_aarch64",
              *[a for minor in range(17, 40) for a in ("--platform", f"manylinux_2_{minor}_aarch64")]]

# Runs the plugins commit's own venv_sync.py, the code that picks the wheels on the device: its
# list_wheels (what --list-wheels prints), or for a commit without it, the walk that function is made of.
LIST_WHEELS = """
import importlib.util, json, sys
plugins = sys.argv[1] + "/plugins"
sys.path.insert(0, plugins)
spec = importlib.util.spec_from_file_location("venv_sync", plugins + "/c3_compat/venv_sync.py")
venv_sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(venv_sync)
lock = sys.stdin.read()
if hasattr(venv_sync, "list_wheels"):
  wheels = [[w["name"], w["version"], w["url"], w["sha256"]] for w in venv_sync.list_wheels(lock)]
else:
  packages = venv_sync.parse_lock_packages(lock, runtime_only=True)
  wheels = [[p.name, p.version, p.wheel_url, p.wheel_hash] for p in packages.values() if p.wheel_url]
print(json.dumps(wheels))
"""


class BuildError(Exception):
  pass


# ── git ──────────────────────────────────────────────────────────────

def run(argv, stdin: bytes | None = None, env=None) -> bytes:
  r = subprocess.run([str(a) for a in argv], input=stdin, capture_output=True, env=env)
  if r.returncode != 0:
    raise BuildError(f"{' '.join(str(a) for a in argv[:6])} failed: {r.stderr.decode(errors='replace').strip()[-600:]}")
  return r.stdout


def git(repo, *args, stdin: bytes | None = None, env=None) -> bytes:
  return run(["git", "-C", repo, *args], stdin=stdin, env=env)


def git_ok(repo, *args) -> bool:
  return subprocess.run(["git", "-C", str(repo), *args], capture_output=True).returncode == 0


def resolve(repo, rev: str) -> str:
  if not git_ok(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"):
    raise BuildError(f"{repo}: no commit '{rev}'")
  return git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()


def tree(repo, rev: str) -> dict[str, tuple[str, str, int]]:
  """{path: (mode, object id, size)}; a submodule has size 0."""
  out = {}
  for entry in filter(None, git(repo, "ls-tree", "-r", "-l", "-z", rev).split(b"\0")):
    meta, path = entry.split(b"\t", 1)
    mode, _type, oid, size = meta.split()
    out[os.fsdecode(path)] = (mode.decode(), oid.decode(), 0 if size == b"-" else int(size))
  return out


def blobs(repo, oids) -> dict[str, bytes]:
  oids = list(dict.fromkeys(oids))
  if not oids:
    return {}
  data = git(repo, "cat-file", "--batch", stdin=("\n".join(oids) + "\n").encode())
  out, pos = {}, 0
  for oid in oids:
    end = data.index(b"\n", pos)
    size = int(data[pos:end].split()[2])
    out[oid] = data[end + 1:end + 1 + size]
    pos = end + 2 + size
  return out


def small_blobs(repo, entries: dict) -> dict[str, bytes]:
  """{path: content} of the regular files small enough to be an LFS pointer."""
  small = {p: oid for p, (mode, oid, size) in entries.items() if mode in ("100644", "100755") and size <= POINTER_MAX_BYTES}
  data = blobs(repo, small.values())
  return {p: data[oid] for p, oid in small.items()}


def hash_objects(repo, paths: list[Path]) -> list[str]:
  if not paths:
    return []
  stdin = "".join(f"{p}\n" for p in paths).encode()
  return git(repo, "hash-object", "-w", "--no-filters", "--stdin-paths", stdin=stdin).decode().split()


# ── checks on the inputs ─────────────────────────────────────────────

def dirty_paths(repo) -> list[str]:
  """Uncommitted changes of a worktree. LFS filters are off: a file is clean when its bytes are the
  committed blob, or the content the committed pointer names."""
  if git(repo, "rev-parse", "--is-bare-repository").decode().strip() == "true":
    return []
  top = Path(git(repo, "rev-parse", "--show-toplevel").decode().strip())
  nofilter = [a for key in ("clean=", "smudge=", "process=", "required=false") for a in ("-c", f"filter.lfs.{key}")]
  status = run(["git", "--no-optional-locks", "-C", top, *nofilter, "status", "--porcelain", "-z", "--no-renames",
                "--untracked-files=all", "--ignore-submodules=dirty"])
  dirty = []
  for entry in filter(None, status.split(b"\0")):
    code, path = entry[:2].decode(), os.fsdecode(entry[3:])
    if code == " M" and not (top / path).is_symlink():
      match = POINTER_RE.match(git(top, "cat-file", "blob", f":{path}"))
      if match and hash_file(top / path) == match[1].decode():
        continue
    dirty.append(path)
  return dirty


def check_clean(repo, what: str):
  dirty = dirty_paths(repo)
  if dirty:
    raise BuildError(f"{what} {repo} has uncommitted changes: {', '.join(dirty[:10])}"
                     + (f" and {len(dirty) - 10} more" if len(dirty) > 10 else ""))


def read_cod(tarball: Path, channel: str) -> tuple[str, str]:
  """(VERSION, requirements.txt) of a COD release tarball of this channel."""
  try:
    with tarfile.open(tarball, "r:gz") as tar:
      members = {m.name.removeprefix("./"): m for m in tar.getmembers() if m.isfile()}
      tops = {name.split("/", 1)[0] for name in members if "/" in name}
      prefix = "" if "VERSION" in members or len(tops) != 1 else f"{tops.pop()}/"
      contents = {}
      for name in ("VERSION", "requirements.txt"):
        if prefix + name not in members:
          raise BuildError(f"COD tarball {tarball} has no {name}")
        contents[name] = tar.extractfile(members[prefix + name]).read().decode()
  except (OSError, tarfile.TarError) as e:
    raise BuildError(f"cannot read COD tarball {tarball}: {e}") from None
  version = contents["VERSION"].strip()
  if not COD_VERSION_RE.fullmatch(version) or f"v{version.split('-', 1)[0]}" != channel:
    raise BuildError(f"COD tarball {tarball} has VERSION '{version}', not one of channel {channel}")
  return version, contents["requirements.txt"]


def make_bundle(plugins: Path, commit: str, branch: str, work: Path) -> Path:
  """The plugins commit with its history as a bundle of refs/heads/<branch>. Works in a throwaway bare
  repo, so the input repo gets no new ref."""
  if git(plugins, "rev-parse", "--is-shallow-repository").decode().strip() == "true":
    raise BuildError(f"plugins repo {plugins} is shallow: a bundle from it would need history the device has not")
  bare = work / "plugins.git"
  git(work, "init", "-q", "--bare", bare)
  git(bare, "fetch", "-q", "--no-tags", plugins.resolve(), f"{commit}:refs/heads/{branch}")

  entries = tree(bare, commit)
  attrs = git(bare, "check-attr", f"--source={commit}", "-z", "--stdin", "filter",
              stdin=b"".join(os.fsencode(p) + b"\0" for p in entries)).split(b"\0")
  lfs = [os.fsdecode(attrs[i]) for i in range(0, len(attrs) - 2, 3) if attrs[i + 2] == b"lfs"]
  lfs += [p for p, data in small_blobs(bare, entries).items() if data.startswith(POINTER_PREFIXES)]
  if lfs:
    raise BuildError(f"the plugins commit has LFS files, which a bundle cannot carry: {', '.join(sorted(set(lfs)))}")

  bundle = work / "plugins.bundle"
  git(bare, "bundle", "create", "-q", bundle, f"refs/heads/{branch}")
  git(work, "init", "-q", "--bare", work / "empty.git")
  git(work / "empty.git", "bundle", "verify", "-q", bundle)  # no prerequisite commits
  return bundle


# ── downloads ────────────────────────────────────────────────────────

def hash_file(path: Path) -> str:
  with open(path, "rb") as f:
    return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(url: str, sha256: str, dest: Path, what: str) -> Path:
  """dest with the content of that sha256, downloading it when the cache does not have it."""
  if dest.is_file() and hash_file(dest) == sha256:
    return dest
  dest.parent.mkdir(parents=True, exist_ok=True)
  part = dest.with_name(dest.name + ".part")
  try:
    for attempt in range(DOWNLOAD_ATTEMPTS):
      try:
        with urllib.request.urlopen(url, timeout=60) as response, open(part, "wb") as out:
          shutil.copyfileobj(response, out, 1 << 20)
        break
      except (OSError, http.client.HTTPException) as e:
        refused = isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code not in (408, 429)
        if refused or attempt + 1 == DOWNLOAD_ATTEMPTS:
          raise BuildError(f"{what}: download of {url} failed: {e}") from None
        time.sleep(RETRY_DELAY_S * 2 ** attempt)
    got = hash_file(part)
    if got != sha256:
      raise BuildError(f"{what}: downloaded file has sha256 {got}, expected {sha256}")
    os.replace(part, dest)
  finally:
    part.unlink(missing_ok=True)
  return dest


def check_lfs(source: Path, commit: str, source_tree: dict, work: Path) -> int:
  """The number of LFS files an install downloads. Refused if the server .lfsconfig names lacks one: the
  git-lfs of AGNOS 12.8 would stop the clone or the update there."""
  config = work / "lfsconfig"
  config.write_bytes(git(source, "cat-file", "blob", f"{commit}:.lfsconfig") if ".lfsconfig" in source_tree else b"")
  url, exclude = (git(source, "config", "--file", config, "--default", "", "--get", f"lfs.{key}").decode().strip()
                  for key in ("url", "fetchexclude"))
  if not url:
    raise BuildError(".lfsconfig names no lfs.url: a comma three would keep the pointers instead of the files")
  patterns = [p.strip() for p in exclude.split(",") if p.strip()]
  objects = {}
  for path, data in small_blobs(source, source_tree).items():
    if not data.startswith(POINTER_PREFIXES) or any(fnmatch.fnmatchcase(path, p) for p in patterns):
      continue
    if not (match := POINTER_RE.match(data)):
      raise BuildError(f"{path}: LFS pointer that cannot be read")
    objects[match[1].decode()] = (int(match[2]), path)

  missing, oids = [], sorted(objects)
  for start in range(0, len(oids), LFS_BATCH):
    batch = [{"oid": oid, "size": objects[oid][0]} for oid in oids[start:start + LFS_BATCH]]
    request = urllib.request.Request(f"{url}/objects/batch", headers=dict.fromkeys(("Accept", "Content-Type"), "application/vnd.git-lfs+json"),
                                     data=json.dumps({"operation": "download", "transfers": ["basic"], "objects": batch}).encode())
    try:
      with urllib.request.urlopen(request, timeout=REMOTE_TIMEOUT_S) as response:
        served = {o["oid"] for o in json.load(response)["objects"] if "download" in o.get("actions", {})}
    except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
      raise BuildError(f"cannot ask {url} for the LFS files: {e}") from None
    missing += [objects[o["oid"]][1] for o in batch if o["oid"] not in served]
  if missing:
    raise BuildError(f"LFS files missing on {url}: {', '.join(sorted(missing)[:10])} ({len(missing)} in all)")
  return len(objects)


def normalise(name: str) -> str:
  return re.sub(r"[-_.]+", "-", name).lower()


def c3_runtime_wheels(plugins_repo: Path, commit: str, lock: bytes, work: Path) -> list[tuple[str, str, str, str]]:
  """(name, version, url, sha256) of uv.lock's runtime wheels for a comma three, picked by the plugins
  commit's venv_sync.py. The one place that depends on its interface."""
  root = work / "venv_sync"
  for path in ("plugins/config.py", "plugins/c3_compat/venv_sync.py"):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(git(plugins_repo, "cat-file", "blob", f"{commit}:{path}"))
  out = run([sys.executable, "-I", "-c", LIST_WHEELS, root], stdin=lock)
  return [tuple(w) for w in json.loads(out.decode().strip().splitlines()[-1])]


def lock_wheels(packages, cache: Path) -> dict[str, Path]:
  """{normalised name: cached wheel}."""
  versions = {normalise(name): version for name, version, _url, _sha in packages}
  if versions.get("pycapnp") != PYCAPNP_VERSION:
    raise BuildError(f"uv.lock has pycapnp {versions.get('pycapnp')}, c3_compat installs {PYCAPNP_VERSION}")

  def one(package):
    name, version, url, sha256 = package
    if not sha256:
      raise BuildError(f"uv.lock has no sha256 for the wheel of {name}")
    filename = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
    return normalise(name), fetch(url, sha256, cache / "wheels" / sha256 / filename, f"wheel of {name} {version} (sha256 of uv.lock)")

  with concurrent.futures.ThreadPoolExecutor(8) as pool:
    return dict(pool.map(one, packages))


def has_requirements(requirements: str) -> bool:
  return any(line.split("#", 1)[0].strip() for line in requirements.splitlines())


def cod_wheels(requirements: str, packages, pip: list[str], cache: Path, work: Path) -> list[Path]:
  """The wheels of COD's requirements and their dependencies that uv.lock does not already provide."""
  if not has_requirements(requirements):
    return []
  try:
    about = run([*pip, "--version"]).decode()
  except (BuildError, OSError) as e:
    raise BuildError(f"no pip to resolve COD's requirements with, pass --pip (a Python 3.12 pip): {e}") from None
  if "(python 3.12)" not in about:
    raise BuildError(f"COD's requirements must be resolved with a Python 3.12 pip (--pip), found: {about.strip()}")
  locked = {normalise(name): version for name, version, _url, _sha in packages}
  (work / "requirements.txt").write_text(requirements)
  (work / "constraints.txt").write_text("".join(f"{name}=={version}\n" for name, version in locked.items()))
  dest = work / "cod_wheels"
  run([*pip, "download", "-q", "--disable-pip-version-check", "--cache-dir", cache / "pip", *PIP_TARGET,
       "-d", dest, "-r", work / "requirements.txt", "-c", work / "constraints.txt"])
  extra = []
  for wheel in sorted(dest.glob("*.whl")):
    name, version = wheel.name.split("-")[:2]
    if normalise(name) not in locked:
      extra.append(wheel)
    elif locked[normalise(name)] != version:
      raise BuildError(f"COD needs {name} {version}, uv.lock pins {locked[normalise(name)]}")
  return extra


def check_offline_resolve(wheels: list[Path], pip: list[str], work: Path):
  """COD's requirements (written by cod_wheels) must resolve from the payload's wheels alone, for a comma
  three, as they have to on a device without network. No pip environment or configuration applies."""
  links = work / "links"
  links.mkdir()
  for wheel in wheels:
    (links / wheel.name).symlink_to(wheel.resolve())
  env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
  env["PIP_CONFIG_FILE"] = os.devnull
  try:
    run([*pip, "download", "-q", "--disable-pip-version-check", "--no-cache-dir", "--no-index",
         "--find-links", links, *PIP_TARGET, "-d", work / "resolved", "-r", work / "requirements.txt"], env=env)
  except BuildError as e:
    raise BuildError(f"COD's requirements do not resolve from payload/wheels alone: {e}") from None


# ── what the build on the device imports ─────────────────────────────

def device_walk(node):
  """ast.walk, without what SConstruct keeps off comma hardware: `if ... arch != "comma_arm64":`."""
  yield node
  skip = []
  if isinstance(node, ast.If):
    test = node.test
    parts = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else [test]
    if any(ast.unparse(part) == "arch != 'comma_arm64'" for part in parts):
      skip = node.body
  for child in ast.iter_child_nodes(node):
    if child not in skip:
      yield from device_walk(child)


def constants(node) -> list[str] | None:
  """The strings of a string literal or a list of them, else None."""
  elements = node.elts if isinstance(node, (ast.List, ast.Tuple)) else [node]
  if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elements):
    return [e.value for e in elements]
  return None


def scan_script(path: str, text: str) -> tuple[set[str], list[str], list[str]]:
  """(top-level modules imported, scripts run, tool directories) of one SCons file, paths from the root."""
  nodes = list(device_walk(ast.parse(text, path)))
  assigned = {t.id: constants(n.value) for n in nodes if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
  loops = {n.target.id: n.iter.id for n in nodes
           if isinstance(n, (ast.comprehension, ast.For)) and isinstance(n.target, ast.Name) and isinstance(n.iter, ast.Name)}

  def from_root(name: str) -> str:
    return os.path.normpath(name[1:] if name.startswith("#") else os.path.join(os.path.dirname(path), name))

  def cannot_tell(node) -> BuildError:
    return BuildError(f"{path}: cannot tell what {ast.unparse(node)} refers to")

  modules, scripts, tool_dirs = [], [], []
  for node in nodes:
    if isinstance(node, ast.Import):
      modules += [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom) and not node.level:
      modules.append(node.module)
    elif isinstance(node, ast.Call):
      called = ast.unparse(node.func).rsplit(".", 1)[-1]
      if called in ("import_module", "find_spec", "__import__"):
        arg = node.args[0]
        names = constants(arg) or (assigned.get(loops.get(arg.id)) if isinstance(arg, ast.Name) else None)
        if not names:
          raise cannot_tell(node)
        modules += names
      elif called == "SConscript":
        names = constants(node.args[0]) if node.args else None
        if names is None:
          raise cannot_tell(node)
        scripts += map(from_root, names)
      for keyword in node.keywords:
        if keyword.arg == "toolpath":
          names = constants(keyword.value)
          if names is None:
            raise cannot_tell(node)
          tool_dirs += map(from_root, names)
  return {m.split(".")[0] for m in modules}, scripts, tool_dirs


def submodule_repo(source: Path, commit: str, path: str, oid: str) -> Path | None:
  """Where the source checkout has the submodule's pinned commit: checked out, or under .git/modules."""
  listed = subprocess.run(["git", "-C", str(source), "config", "--blob", f"{commit}:.gitmodules",
                           "--get-regexp", r"\.path$"], capture_output=True, text=True).stdout
  name = next((key[len("submodule."):-len(".path")] for key, value in (line.split(" ", 1) for line in listed.splitlines())
               if value == path), path)
  candidates = [source / path] if (source / path / ".git").exists() else []
  for which in ("--git-dir", "--git-common-dir"):
    candidates.append(Path(git(source, "rev-parse", "--path-format=absolute", which).decode().strip()) / "modules" / name)
  return next((c for c in candidates if c.is_dir() and git_ok(c, "cat-file", "-e", f"{oid}^{{commit}}")), None)


def python_names(paths) -> set[str]:
  """The top-level names importable from a directory holding these files."""
  return {p.split("/")[0].removesuffix(".py") for p in paths if p.endswith(".py")}


def wheel_modules(wheel: Path) -> set[str]:
  """The top-level names a wheel installs."""
  names = set()
  with zipfile.ZipFile(wheel) as z:
    for entry in z.namelist():
      parts = entry.split("/")
      if parts[0].endswith(".data"):
        parts = parts[2:] if parts[1] in ("purelib", "platlib") else []
      if len(parts) > 1:
        names.add(parts[0])
      elif parts and parts[0].endswith((".py", ".so")):
        names.add(parts[0].split(".")[0])
  return names


def check_build_imports(source: Path, commit: str, source_tree: dict, wheels: list[Path]):
  """Refuse a release whose SConstruct, SConscripts or SCons tools import, on a comma three, a module that
  is not in the payload's wheels, the standard library, the tree or STOCK_VENV_MODULES."""
  gitlinks = {path: oid for path, (mode, oid, _size) in source_tree.items() if mode == "160000"}
  found = {}

  def submodule(path: str) -> tuple[Path, dict] | None:
    if path not in found:
      repo = submodule_repo(source, commit, path, gitlinks[path])
      found[path] = (repo, tree(repo, gitlinks[path])) if repo else None
    return found[path]

  def locate(path: str) -> tuple[Path, dict, str]:
    """(repository, its tree, path in it) of a path of the source, which may lie in a submodule."""
    owner = next((s for s in gitlinks if path == s or path.startswith(s + "/")), None)
    if owner is None:
      return source, source_tree, path
    if submodule(owner) is None:
      raise BuildError(f"cannot read submodule {owner} at {gitlinks[owner][:10]}, needed for the build's imports: "
                       + "git submodule update --init")
    return *submodule(owner), path[len(owner):].lstrip("/")

  queue, seen, imported = ["SConstruct"], set(), {}
  while queue:
    path = queue.pop()
    if path in seen:
      continue
    seen.add(path)
    repo, entries, name = locate(path)
    if name not in entries:
      raise BuildError(f"the build script {path} is not in the source commit")
    oid = entries[name][1]
    modules, scripts, tool_dirs = scan_script(path, blobs(repo, [oid])[oid].decode())
    for module in modules:
      imported.setdefault(module, path)
    queue += scripts
    for directory in tool_dirs:
      _repo, entries, name = locate(directory)
      queue += [f"{directory}/{p.rsplit('/', 1)[-1]}" for p in entries
                if os.path.dirname(p) == name and p.endswith(".py")]

  provided = {*sys.stdlib_module_names, *STOCK_VENV_MODULES, *python_names(source_tree)}
  for wheel in wheels:
    provided |= wheel_modules(wheel)
  missing = set(imported) - provided
  unread = []
  for path in sorted(gitlinks):  # SConstruct puts these on the path
    if not missing:
      break
    if (sub := submodule(path)) is None:
      unread.append(path)
      continue
    missing -= python_names(sub[1]) | ({path} if "__init__.py" in sub[1] else set())
  if missing:
    named = ", ".join(f"{m} ({imported[m]})" for m in sorted(missing))
    note = f" (submodules not readable, so not searched: {', '.join(unread)})" if unread else ""
    raise BuildError("the build on a comma three imports modules that neither payload/wheels, the standard library "
                     + f"nor the tree provide: {named}{note}")


# ── the commit ───────────────────────────────────────────────────────

def prepare_out(out: Path, source: Path, commit: str):
  """out: an existing repository, or a new one holding the source commit's history."""
  if out.resolve() == source.resolve():
    raise BuildError("--out must be a scratch clone or worktree, not the source checkout")
  if not out.exists():
    out.mkdir(parents=True)
    git(out, "init", "-q")
  elif not ((out / ".git").exists() or (out / "HEAD").is_file()):
    raise BuildError(f"--out {out} exists and is not a git repository")
  if not git_ok(out, "cat-file", "-e", f"{commit}^{{commit}}"):
    git(out, "fetch", "-q", "--no-tags", "--update-shallow", source.resolve(), commit)


def remote_tip(url: str, branch: str) -> str:
  """The commit of the branch on the remote, or "" if it has none."""
  ask = "pass --restart to build without asking (rehearsals only)"
  try:
    r = subprocess.run(["git", "ls-remote", url, f"refs/heads/{branch}"], capture_output=True, text=True,
                       timeout=REMOTE_TIMEOUT_S, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
  except subprocess.TimeoutExpired:
    raise BuildError(f"cannot ask {url} whether {branch} exists: no answer in {REMOTE_TIMEOUT_S} s; {ask}") from None
  if r.returncode != 0:
    raise BuildError(f"cannot ask {url} whether {branch} exists: {" ".join(r.stderr.split())}; {ask}")
  # ls-remote matches the end of ref names: only the branch itself counts
  return next((line.split()[0] for line in r.stdout.splitlines() if line.split()[1] == f"refs/heads/{branch}"), "")


def previous_release(out: Path, source: Path, previous: str | None, channel: str, remote: str,
                     restart: bool) -> tuple[str | None, str]:
  """(the release commit to stack on or None, present value of the release branch in out)."""
  branch = f"release-{channel}"
  old = resolve(out, f"refs/heads/{branch}") if git_ok(out, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") else ZERO
  if previous is not None and restart:
    raise BuildError("--restart begins again at the source commit: it cannot go with --previous")
  published = git(source, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}",
                  f"refs/remotes/*/{branch}").decode().split()
  known = [tip for tip in [old, *published] if tip != ZERO]
  if previous is None:
    if not restart:
      stacked = "pass --previous <its generated commit>, or the branch would have to be force-pushed"
      if known:
        raise BuildError(f"{branch} exists already ({known[0][:10]}): {stacked}")
      if tip := remote_tip(remote, branch):
        raise BuildError(f"{branch} exists already on {remote} ({tip[:10]}): {stacked}")
    return None, old
  if not git_ok(out, "cat-file", "-e", f"{previous}^{{commit}}"):
    previous = resolve(source, previous)
    git(out, "fetch", "-q", "--no-tags", "--update-shallow", source.resolve(), previous)
  previous = resolve(out, previous)
  try:
    manifest = json.loads(git(out, "cat-file", "blob", f"{previous}:payload/manifest.json"))
  except (BuildError, ValueError):
    raise BuildError(f"--previous {previous[:10]} is not a generated release commit of channel {channel}") from None
  if manifest.get("channel") != channel:
    raise BuildError(f"--previous {previous[:10]} is not a generated release commit of channel {channel} "
                     + f"(its payload is for channel {manifest.get('channel')})")
  for tip in known:
    if tip != previous and not git_ok(out, "merge-base", "--is-ancestor", tip, previous):
      raise BuildError(f"--previous {previous[:10]} does not contain {tip[:10]}, the present {branch}")
  return previous, old


def write_tree(out: Path, commit: str, add: list[tuple[str, str, str]], work: Path) -> str:
  env = {**os.environ, "GIT_INDEX_FILE": str(work / "index")}
  git(out, "read-tree", commit, env=env)
  info = b"".join(os.fsencode(f"{mode} {oid}\t{path}") + b"\0" for mode, oid, path in add)
  git(out, "update-index", "-z", "--index-info", stdin=info, env=env)
  return git(out, "write-tree", env=env).decode().strip()


def verify_tree(source_tree: dict, new_tree: dict):
  """The result, checked as it will be committed: the source and payload/, nothing else."""
  for path in set(source_tree) | set(new_tree):
    if source_tree.get(path, ())[:2] != new_tree.get(path, ())[:2] and not (path.startswith("payload/") and path not in source_tree):
      raise BuildError(f"unexpected change in the release tree: {path}")
  for path, (_mode, _oid, size) in new_tree.items():
    if size > MAX_FILE_BYTES:
      raise BuildError(f"{path} is {size} bytes, over the limit of {MAX_FILE_BYTES}")


def build(args: argparse.Namespace) -> str:
  channel = args.channel
  if not CHANNEL_RE.fullmatch(channel):
    raise BuildError(f"bad channel name '{channel}': expected vN.N or vN.N.N")
  branch = f"release-{channel}"
  source, plugins, out = Path(args.source).resolve(), Path(args.plugins).resolve(), Path(args.out).resolve()
  cache, cod = Path(args.cache).expanduser().resolve(), Path(args.cod).resolve()

  check_clean(source, "source")
  check_clean(plugins, "plugins repo")
  commit = resolve(source, args.source_commit)
  plugins_commit = resolve(plugins, args.plugins_commit)
  source_tree = tree(source, commit)
  if any(p.startswith("payload/") for p in source_tree):
    raise BuildError(f"source commit {commit[:10]} already has payload/: build from a source commit, not a release")
  cod_version, requirements = read_cod(cod, channel)

  prepare_out(out, source, commit)
  previous, old = previous_release(out, source, args.previous, channel, args.remote, args.restart)
  parents = [previous] if previous else []
  if not previous or not git_ok(out, "merge-base", "--is-ancestor", commit, previous):
    parents.append(commit)

  with tempfile.TemporaryDirectory(prefix="release-") as tmp:
    work = Path(tmp)
    bundle = make_bundle(plugins, plugins_commit, branch, work)

    lfs_files = check_lfs(source, commit, source_tree, work)

    # payload
    lock = git(source, "cat-file", "blob", f"{commit}:uv.lock")
    packages = c3_runtime_wheels(plugins, plugins_commit, lock, work)
    wheels = list(lock_wheels(packages, cache).values())
    pip = shlex.split(args.pip) if args.pip else [sys.executable, "-m", "pip"]
    extra = cod_wheels(requirements, packages, pip, cache, work)
    wheels = sorted(wheels + extra, key=lambda p: p.name)
    if has_requirements(requirements):
      check_offline_resolve(wheels, pip, work)
    check_build_imports(source, commit, source_tree, wheels)
    cod_file = f"cod-{channel}.tar.gz"
    manifest = {
      "format": 1, "channel": channel, "source_commit": commit, "plugins_commit": plugins_commit,
      "plugins_branch": branch, "cod_version": cod_version, "cod_file": cod_file, "cod_sha256": hash_file(cod),
      "bundle_sha256": hash_file(bundle), "wheels": {w.name: hash_file(w) for w in wheels},
    }
    (work / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    payload = {"payload/manifest.json": work / "manifest.json", "payload/plugins.bundle": bundle,
               f"payload/{cod_file}": cod, **{f"payload/wheels/{w.name}": w for w in wheels}}

    add = [("100644", oid, p) for p, oid in zip(payload, hash_objects(out, list(payload.values())), strict=True)]
    new_tree_id = write_tree(out, commit, add, work)

    new_tree = tree(out, new_tree_id)
    verify_tree(source_tree, new_tree)

    message = (f"release {channel}: catpilot {commit[:10]} with its payload\n\n"
               + f"source: {commit}\nplugins: {plugins_commit} ({branch})\ncod: {cod_version} {manifest['cod_sha256']}\n\n"
               + "Generated by tools/release/build_release.py. Release branches only, never main or dev.\n")
    release = git(out, "commit-tree", new_tree_id, *[a for p in parents for a in ("-p", p)], "-F", "-", stdin=message.encode()).decode().strip()
    git(out, "update-ref", f"refs/heads/{branch}", release, old)

    total = sum(size for _mode, _oid, size in new_tree.values())
    report = Path(args.report) if args.report else out.parent / f"{out.name}.{branch}.sha256"
    lines = [f"# {branch} {release}", f"# parents {' '.join(parents)}", f"# source {commit}", f"# plugins {plugins_commit}",
             f"# cod {cod_version} {manifest['cod_sha256']}", f"# files {len(new_tree)}, {total} bytes",
             "#", "# sha256  size  path: payload",
             *[f"{hash_file(f)}  {f.stat().st_size}  {path}" for path, f in payload.items()]]
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n")

  print(f"{branch}: {release} in {out}")
  print(f"{lfs_files} LFS files on the server, {len(wheels)} wheels, tree of {len(new_tree)} files, {total} bytes")
  print(f"report: {report}")
  return release


def parse_args(argv=None) -> argparse.Namespace:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--source", default=str(Path(__file__).resolve().parents[2]))
  parser.add_argument("--source-commit", default="HEAD")
  parser.add_argument("--plugins", required=True)
  parser.add_argument("--plugins-commit", default="HEAD")
  parser.add_argument("--cod", required=True)
  parser.add_argument("--channel", required=True)
  parser.add_argument("--out", required=True)
  parser.add_argument("--previous")
  parser.add_argument("--remote", default=CATPILOT_URL)
  parser.add_argument("--restart", action="store_true")
  parser.add_argument("--cache", default="~/.cache/catpilot-release")
  parser.add_argument("--report")
  parser.add_argument("--pip")
  return parser.parse_args(argv)


def main(argv=None) -> int:
  try:
    build(parse_args(argv))
  except BuildError as e:
    print(f"build_release: {e}", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
