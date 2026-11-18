"""Test helpers: a throwaway data folder and Claude sessions folder per test."""
import os
import shutil
import tempfile

_ENV_KEYS = ("TIMETRACKER_DATA_DIR", "TT_CLAUDE_SESSIONS_DIR", "APPDATA", "LOCALAPPDATA", "CLAUDE_CONFIG_DIR")


class TempEnv:
    """unittest mixin: setUp points the data dir and the Claude sessions dir to a new
    temp folder (attributes tmp, data_dir, sessions_dir); tearDown restores the
    environment and deletes the folder."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="cb_env_")
        self.data_dir = os.path.join(self.tmp, "data")
        self.sessions_dir = os.path.join(self.tmp, "claude", "sessions")
        for d in (self.data_dir, self.sessions_dir,
                  os.path.join(self.tmp, "appdata"), os.path.join(self.tmp, "localappdata")):
            os.makedirs(d, exist_ok=True)
        self._saved_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        os.environ.update({
            "TIMETRACKER_DATA_DIR": self.data_dir,
            "TT_CLAUDE_SESSIONS_DIR": self.sessions_dir,
            "APPDATA": os.path.join(self.tmp, "appdata"),
            "LOCALAPPDATA": os.path.join(self.tmp, "localappdata"),
            "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "claude-cfg"),     # transcripts: never the real ones
        })

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()
