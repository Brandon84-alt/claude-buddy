"""Claude Buddy tests (stdlib unittest). Run from the repo root:

    python -m unittest discover -s tests -t .

Importing this package puts <repo>/src on sys.path and guarantees a temporary
TIMETRACKER_DATA_DIR, so no test can touch your real Claude Buddy data.
"""
import os
import sys
import tempfile

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO, "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

if not os.environ.get("TIMETRACKER_DATA_DIR"):
    os.environ["TIMETRACKER_DATA_DIR"] = tempfile.mkdtemp(prefix="cb_tests_")


def _refuse_live_dir() -> None:
    import claude_buddy as cb
    live = os.path.normcase(os.path.realpath(cb.data_dir(env={k: v for k, v in os.environ.items()
                                                               if k != "TIMETRACKER_DATA_DIR"})))
    cur = os.path.normcase(os.path.realpath(os.environ["TIMETRACKER_DATA_DIR"]))
    if cur == live or cur.startswith(live + os.sep):
        raise RuntimeError(f"Refusing to run tests against the live data dir: {cur}")


_refuse_live_dir()
