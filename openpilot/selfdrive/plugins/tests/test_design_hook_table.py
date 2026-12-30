"""DESIGN.md's hook tables must list exactly the hook names the tree dispatches: a hook removed or added
in code without the document (and the plugins repo's signatures that follow it) is how plugins go inert."""
import os
import re

from openpilot.common.basedir import BASEDIR

SKIP_DIRS = {"tests", "test", ".venv", "node_modules", "tinygrad_repo", "msgq_repo", "opendbc_repo", "panda", "rednose_repo",
             "teleoprtc_repo", "site_scons", "__pycache__", ".git"}


def dispatched_hooks() -> set[str]:
  names = set()
  for root, dirs, files in os.walk(os.path.join(BASEDIR, "openpilot")):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for f in files:
      if f.endswith(".py"):
        with open(os.path.join(root, f)) as fh:
          src = fh.read()
        names |= set(re.findall(r"hooks\.run\(\s*['\"]([a-z0-9_]+\.[a-z0-9_.]+)['\"]", src))
        names |= set(re.findall(r"hook_allows\(\s*['\"]([a-z0-9_]+\.[a-z0-9_.]+)['\"]", src))
  return names


def documented_hooks() -> set[str]:
  with open(os.path.join(BASEDIR, "DESIGN.md")) as f:
    text = f.read()
  section = text.split("## Where the call sites are", 1)[1].split("## Keeping cereal clean", 1)[0]
  return set(re.findall(r"^\| `([a-z0-9_]+\.[a-z0-9_.]+)` \|", section, re.M))


def test_design_md_lists_exactly_the_dispatched_hooks():
  code, doc = dispatched_hooks(), documented_hooks()
  assert code - doc == set(), f"dispatched but not in DESIGN.md: {sorted(code - doc)}"
  assert doc - code == set(), f"in DESIGN.md but not dispatched: {sorted(doc - code)}"


def test_hook_count_sentence_matches():
  with open(os.path.join(BASEDIR, "DESIGN.md")) as f:
    m = re.search(r"^(\d+) hooks\. (\d+) are dispatched from (\d+) upstream files", f.read(), re.M)
  assert m, "DESIGN.md lost its hook count sentence"
  total, upstream, _ = map(int, m.groups())
  assert total == len(documented_hooks())
  assert upstream == total - 1  # device.health_check is dispatched by plugind
