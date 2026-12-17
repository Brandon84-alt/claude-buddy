"""claude_buddy: waiting-session detection, reminder timing, the list, "done",
the sync across computers; claude_buddy_qt with a fake tray and offscreen widgets."""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest import mock

import tests  # noqa: F401  (sys.path + temp data dir guard)
from tests.helpers import TempEnv

import claude_buddy as cb

try:
    from PyQt5.QtCore import QObject, pyqtSignal
    import claude_buddy_qt as cbq
except ImportError:                 # no PyQt5: the Qt tests are skipped
    cbq = None

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

NOW = 1_790_000_000_000
MIN = cb.MIN


def _session(**over):
    uid = str(uuid.uuid4())
    d = {"sessionId": "local_" + uuid.uuid4().hex[:8], "cliSessionId": str(uuid.uuid4()),
         "cwd": "C:\\Dev\\x", "title": "Fix the thing", "isArchived": False,
         "lastFocusedAt": NOW - 30 * MIN, "lastActivityAt": NOW - 10 * MIN,
         "latestUserFrameAt": NOW - 12 * MIN, "lastAssistantUuid": uid,
         "interruptedAwaitingPerson": None,
         "postTurnSummary": {"status_category": "blocked", "status_detail": "x",
                             "needs_action": "Approve the commit", "summarizes_uuid": uid}}
    d.update(over)
    return d


def _w(sid="local_a", since=NOW - 10 * MIN, kind=cb.KIND_NEEDS_YOU):
    return cb.Waiting(sid, "t", None, kind, since, None)


class ParseTest(unittest.TestCase):
    def test_blocked_turn_is_waiting(self):
        m = cb.parse_session(_session())
        self.assertEqual(m.waiting.kind, cb.KIND_NEEDS_YOU)
        self.assertEqual(m.waiting.since_ms, NOW - 10 * MIN)
        self.assertEqual(m.waiting.needs_action, "Approve the commit")

    def test_review_ready(self):
        d = _session()
        d["postTurnSummary"]["status_category"] = "review_ready"
        self.assertEqual(cb.parse_session(d).waiting.kind, cb.KIND_REVIEW)

    def test_completed_and_opened_since_is_not_listed(self):
        d = _session(lastFocusedAt=NOW - 5 * MIN)                     # opened after it finished
        d["postTurnSummary"]["status_category"] = "completed"
        self.assertIsNone(cb.parse_session(d).waiting)

    def test_completed_not_opened_since_is_finished(self):
        d = _session()                                                  # focused 30 min ago, done 10 min ago
        d["postTurnSummary"].update(status_category="completed", status_detail="Pushed the fix")
        w = cb.parse_session(d).waiting
        self.assertEqual((w.kind, w.needs_action, w.since_ms), (cb.KIND_FINISHED, "Pushed the fix", NOW - 10 * MIN))
        for extra in ({"scheduledTaskId": "t1"}, {"lastTurnCutShort": True}):   # cannot tell: left out
            d2 = dict(d, **extra)
            self.assertIsNone(cb.parse_session(d2).waiting, extra)

    def test_finished_chats_age_out_and_never_pop_up(self):
        d = _session()
        d["postTurnSummary"]["status_category"] = "completed"
        s = cb.parse_session(d)
        self.assertEqual(len(cb.waiting_list([s], now_ms=NOW, max_age_days=7)), 1)
        self.assertEqual(cb.waiting_list([s], now_ms=NOW + 25 * 60 * MIN, max_age_days=7), [])   # after 24 h
        self.assertEqual(cb.waiting_list([s], now_ms=NOW, max_age_days=7, include_finished=False), [])
        self.assertEqual(cb.Reminders(cb.Settings()).due([s.waiting], NOW + 60 * MIN), [])
        self.assertEqual(cb.actionable([s.waiting]), [])

    def test_stale_summary_is_not_waiting(self):
        # a newer turn is running: the summary is about an older assistant message
        self.assertIsNone(cb.parse_session(_session(lastAssistantUuid=str(uuid.uuid4()))).waiting)

    def test_user_answered(self):
        self.assertIsNone(cb.parse_session(_session(latestUserFrameAt=NOW - 1 * MIN)).waiting)

    def test_archived(self):
        m = cb.parse_session(_session(isArchived=True))
        self.assertTrue(m.archived)
        self.assertIsNone(m.waiting)

    def test_interrupted_awaiting_person(self):
        d = _session(postTurnSummary=None, interruptedAwaitingPerson={"kind": "x"})
        self.assertEqual(cb.parse_session(d).waiting.kind, cb.KIND_NEEDS_YOU)

    def test_bad_shapes(self):
        self.assertIsNone(cb.parse_session([]))
        self.assertIsNone(cb.parse_session({"sessionId": "cse_1"}))
        d = _session()
        d["postTurnSummary"]["needs_action"] = 5
        self.assertIsNone(cb.parse_session(d).waiting.needs_action)
        self.assertIsNone(cb.parse_session(_session(lastActivityAt="x")).waiting)

    def test_waiting_list_and_in_view(self):
        a = cb.parse_session(_session(lastActivityAt=NOW - 5 * MIN, lastFocusedAt=NOW - 1 * MIN))
        d = _session(lastActivityAt=NOW - 50 * MIN, latestUserFrameAt=NOW - 60 * MIN)
        d["postTurnSummary"]["status_category"] = "review_ready"
        b = cb.parse_session(d)
        self.assertEqual([w.desktop_id for w in cb.waiting_list([a, b])], [b.desktop_id, a.desktop_id])
        self.assertEqual([w.desktop_id for w in cb.waiting_list([a, b], include_review=False)], [a.desktop_id])
        self.assertEqual([w.desktop_id for w in cb.waiting_list([a, b], now_ms=NOW, max_age_days=30 / 1440)],
                         [a.desktop_id])
        self.assertEqual(cb.in_view([a, b]), a.desktop_id)
        self.assertIsNone(cb.in_view([]))


class ScanTest(unittest.TestCase):
    def test_scan_and_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "Packages", "Claude_abc", "LocalCache", "Roaming", "Claude",
                               "claude-code-sessions")
            os.makedirs(os.path.join(pkg, "u1", "o1"))
            d = _session()
            with open(os.path.join(pkg, "u1", "o1", d["sessionId"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(d, f)
            with open(os.path.join(pkg, "u1", "o1", "local_bad.json"), "w", encoding="utf-8") as f:
                f.write("{not json")
            roots = cb.session_roots({"LOCALAPPDATA": tmp, "APPDATA": os.path.join(tmp, "nope")})
            self.assertEqual([os.path.normcase(str(r)) for r in roots], [os.path.normcase(pkg)])
            sc = cb.SessionScanner(roots)
            now = int(time.time() * 1000)
            got = sc.scan(now)
            self.assertEqual([m.desktop_id for m in got], [d["sessionId"]])
            self.assertEqual(sc.scan(now)[0].desktop_id, d["sessionId"])      # cached path
            self.assertEqual(cb.SessionScanner(roots, max_age_days=0).scan(now + 60_000), [])

    def test_claude_data_folder_since_october_2026(self):
        with tempfile.TemporaryDirectory() as tmp:
            new = os.path.join(tmp, "Claude-Data", "claude_pzs8sxrjxfjjc", "claude-code-sessions")
            old = os.path.join(tmp, "Packages", "Claude_abc", "LocalCache", "Roaming", "Claude",
                               "claude-code-sessions")
            os.makedirs(new)
            self.assertEqual([os.path.normcase(str(r)) for r in cb.session_roots({"LOCALAPPDATA": tmp})],
                             [os.path.normcase(new)])
            os.makedirs(old)                                       # both: the new one first
            self.assertEqual([os.path.normcase(str(r)) for r in cb.session_roots({"LOCALAPPDATA": tmp})],
                             [os.path.normcase(new), os.path.normcase(old)])

    def test_same_session_in_two_roots_counts_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            roots = [os.path.join(tmp, "msix"), os.path.join(tmp, "appdata")]
            d = _session()
            for i, root in enumerate(roots):
                os.makedirs(os.path.join(root, "u1", "o1"))
                path = os.path.join(root, "u1", "o1", d["sessionId"] + ".json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(dict(d, isArchived=(i == 1)), f)     # only the stale copy is archived
                t = time.time() - (3600 if i == 1 else 0)
                os.utime(path, (t, t))
            got = cb.SessionScanner([cb.Path(r) for r in roots]).scan(int(time.time() * 1000))
            self.assertEqual([m.desktop_id for m in got], [d["sessionId"]])

    def test_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cb.session_roots({"TT_CLAUDE_SESSIONS_DIR": tmp}), [cb.Path(tmp)])
            self.assertEqual(cb.session_roots({"TT_CLAUDE_SESSIONS_DIR": os.path.join(tmp, "x")}), [])


def _ended(n, **over):
    """n chats whose turn ended an hour ago (Claude wrote last), as parse_session reads them."""
    now = int(time.time() * 1000)
    return [cb.parse_session(_session(lastActivityAt=now - 60 * MIN, latestUserFrameAt=now - 70 * MIN, **over))
            for _ in range(n)]


class ReadProblemTest(unittest.TestCase):
    """A Claude app update that changes the session files shows as a warning, never as an empty list."""

    def setUp(self):
        self.now = int(time.time() * 1000)
        self.mtime = self.now / 1000 - 60                    # changed a minute ago

    def problem(self, metas, unseen=0):
        return cb.read_problem(cb.read_stats([(self.mtime, m) for m in metas], self.now), unseen)

    def test_files_as_claude_writes_them_today(self):
        self.assertIsNone(self.problem(_ended(5)))
        self.assertIsNone(self.problem(_ended(2, postTurnSummary=None) + _ended(1)))
        self.assertIsNone(self.problem([]))                   # no chat yet: nothing to say
        old = cb.read_stats([(self.mtime - 8 * 24 * 3600, None)], self.now)
        self.assertEqual((old["files"], old["recent"], cb.read_problem(old)), (1, 0, None))   # not used for a week

    def test_files_that_no_longer_read(self):
        self.assertEqual(self.problem([None, None]), cb.READ_UNREADABLE)
        self.assertIsNone(self.problem([None] + _ended(1)))   # one caught mid-write: the others read

    def test_status_moved(self):
        self.assertEqual(self.problem(_ended(3, postTurnSummary=None)), cb.READ_NO_STATUS)
        self.assertIsNone(self.problem(_ended(2, postTurnSummary=None)))     # too few to tell
        running = [cb.parse_session(_session(lastActivityAt=self.now - 60 * MIN, latestUserFrameAt=self.now - 60 * MIN,
                                             postTurnSummary=None)) for _ in range(4)]
        self.assertIsNone(self.problem(running))              # the user wrote last: no status yet
        fresh = [cb.parse_session(_session(lastActivityAt=self.now - MIN, latestUserFrameAt=self.now - 2 * MIN,
                                           postTurnSummary=None)) for _ in range(4)]
        self.assertIsNone(self.problem(fresh))                # its summary may come in a moment
        archived = _ended(4, postTurnSummary=None, isArchived=True)
        self.assertIsNone(self.problem(archived))

    def test_a_state_it_does_not_know(self):
        uid = str(uuid.uuid4())
        renamed = _ended(1, lastAssistantUuid=uid, postTurnSummary={"status_category": "needs_input",
                                                                     "needs_action": "x", "summarizes_uuid": uid})
        self.assertIsNone(renamed[0].waiting)                 # what made the list go quiet
        self.assertEqual(self.problem(_ended(2) + renamed), cb.READ_UNKNOWN.format("“needs_input”"))
        odd = _ended(1, postTurnSummary={"status_category": "<b>x</b>"})
        self.assertEqual(self.problem(odd), cb.READ_UNKNOWN.format("“?”"))

    def test_chats_claude_works_in_without_a_file(self):
        self.assertIsNone(self.problem(_ended(3), unseen=1))
        self.assertEqual(self.problem(_ended(3), unseen=2), cb.READ_NOT_FOUND)

    def test_unseen_desktop_chats(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = int(time.time() * 1000)

            def transcript(name, entrypoint, age_min=5, project="C--Dev-x"):
                os.makedirs(os.path.join(tmp, project), exist_ok=True)
                path = os.path.join(tmp, project, name + ".jsonl")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "queue-operation"}) + "\n{half a line\n")
                    f.write(json.dumps({"type": "user", "entrypoint": entrypoint}) + "\n")
                t = now / 1000 - age_min * 60
                os.utime(path, (t, t))

            transcript("a1", "claude-desktop")                 # a Code-tab chat with no session file
            transcript("a2", "claude-desktop", project="C--Dev-y")
            transcript("known", "claude-desktop")              # has one
            transcript("t1", "cli")                            # Claude Code in a terminal
            transcript("old", "claude-desktop", age_min=3 * 60)
            os.makedirs(os.path.join(tmp, "C--Dev-x", "a1", "subagents"))     # helpers' transcripts: not chats
            self.assertEqual(cb.unseen_desktop_chats({"known"}, now, dirs=[tmp]), 2)
            self.assertEqual(cb.unseen_desktop_chats({"known", "a1", "a2"}, now, dirs=[tmp]), 0)
            self.assertEqual(cb.unseen_desktop_chats(set(), now, dirs=[os.path.join(tmp, "nope")]), 0)

    def test_read_check_waits_before_it_counts(self):
        class Scanner:
            all, stats = [], cb.read_stats([], 0)

        sc = Scanner()
        check = cb.ReadCheck(dirs=[], polls=3)
        sc.stats = cb.read_stats([(self.mtime, None)], self.now)
        self.assertEqual([check.update(sc, self.now + i) for i in range(3)], [None, None, cb.READ_UNREADABLE])
        sc.stats = cb.read_stats([(self.mtime, m) for m in _ended(1)], self.now)
        self.assertIsNone(check.update(sc, self.now + 4))     # fixed: at once
        found = iter([2, 2, 0])
        with mock.patch.object(cb, "unseen_desktop_chats", lambda *a, **k: next(found)):
            check = cb.ReadCheck(polls=1, every_ms=10 * MIN)
            self.assertIsNone(check.update(sc, self.now))                 # one look: not yet
            self.assertIsNone(check.update(sc, self.now + MIN))           # no new look before every_ms
            self.assertEqual(check.update(sc, self.now + 10 * MIN), cb.READ_NOT_FOUND)   # two looks agree
            self.assertIsNone(check.update(sc, self.now + 20 * MIN))

    def test_other_computers_problems_are_listed_while_they_are_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, label, age, read in (("CPC-X", "Cloud PC", MIN, cb.READ_NO_STATUS),
                                           ("Old-Mac", "Mac", 30 * MIN, cb.READ_UNREADABLE),
                                           ("Fine", "Fine", MIN, "")):
                with open(os.path.join(tmp, cb.shared_file_name(name)), "w", encoding="utf-8") as f:
                    json.dump({"machine": name, "label": label, "updated_ms": NOW - age,
                               "status": {"update": "up to date", "read": read}}, f)
            self.assertEqual(cb.remote_read_problems(tmp, "Here", NOW), [("Cloud PC", cb.READ_NO_STATUS)])


def _chat_meta(sid, cwd, *, ago_min=10, parent=None, archived=False, cli=None, title=None):
    now = int(time.time() * 1000)
    return cb.SessionMeta(sid, archived, 0, None, title or sid, parent, now - ago_min * MIN, 0,
                          now - (ago_min + 5) * MIN, cwd=cwd, cli_id=cli or "cli_" + sid)


class ProjectTest(unittest.TestCase):
    """The Projects window: each chat under the folder it works in."""

    def test_folders_under(self):
        self.assertEqual(cb.folders_under("/w/Clients/Contoso/notes.md", "/w/Clients"), ["Contoso"])
        self.assertEqual(cb.folders_under("cat /w/Clients/a.md /w/Clients/.git/x /w/Clients/_old/y", "/w/Clients/"), [])
        self.assertEqual(cb.folders_under("cd /w/Clients/Contoso\\ Ltd/ && ls", "/w/Clients"), ["Contoso Ltd"])
        self.assertEqual(cb.folders_under('Get-Item "c:/w/clients/Fabrikam/x.txt"; dir C:\\W\\Clients\\Northwind\\',
                                          "C:\\W\\Clients"), ["Fabrikam", "Northwind"])
        self.assertEqual(cb.folders_under("/elsewhere/Contoso/x", "/w/Clients"), [])
        self.assertEqual(cb.folders_under(None, "/w"), [])

    def test_repo_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "northwind-app")
            os.makedirs(os.path.join(repo, ".git"))
            os.makedirs(os.path.join(repo, "src"))
            self.assertEqual(cb.repo_root(os.path.join(repo, "src")), repo)
            self.assertEqual(cb.repo_root(os.path.join(repo, ".claude", "worktrees", "fix-1a2b")), repo)
            wt = os.path.join(tmp, "elsewhere", "wt")
            os.makedirs(wt)
            with open(os.path.join(wt, ".git"), "w", encoding="utf-8") as f:
                f.write(f"gitdir: {repo}{os.sep}.git{os.sep}worktrees{os.sep}wt\n")
            self.assertEqual(cb.repo_root(wt), repo)
            plain = os.path.join(tmp, "Clients")
            os.makedirs(plain)
            self.assertIsNone(cb.repo_root(plain))
            self.assertIsNone(cb.repo_root(None))
            self.assertIsNone(cb.repo_root("Dev\\\\x"))         # relative, or another system's path: never "."

    def test_work_folders_reads_the_end_then_what_is_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.path.join(tmp, "Clients")
            os.makedirs(cwd)
            path = os.path.join(tmp, "t.jsonl")

            def call(folder, name="Read"):
                return json.dumps({"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": name, "id": "x",
                     "input": {"file_path": os.path.join(cwd, folder, "a.md"), "note": os.path.join(cwd, folder)}}]}}) + "\n"

            with open(path, "w", encoding="utf-8") as f:
                f.write(call("Fabrikam") * 50)              # long ago: before the end it reads
                f.write(json.dumps({"type": "user", "message": {"content": "x" * 300}}) + "\n")
                f.write(call("Contoso") * 2)
            s = _chat_meta("local_a", cwd, cli="cli_a")
            wf = cb.WorkFolders(find=lambda cli: path if cli == "cli_a" else None, tail=600)
            self.assertGreater(wf.poll([s], int(time.time() * 1000)), 0)
            self.assertEqual(wf.counts["cli_a"], {"Contoso": 2})   # one count per tool call
            self.assertEqual(wf.folder("cli_a"), "Contoso")
            with open(path, "a", encoding="utf-8") as f:
                f.write(call("Northwind") * 3 + '{"type": "assistant", "mess')   # the last line still being written
            wf.poll([s], int(time.time() * 1000))
            self.assertEqual((wf.folder("cli_a"), wf.counts["cli_a"]["Northwind"]), ("Northwind", 3))
            self.assertEqual(wf.poll([s], int(time.time() * 1000)), 0)       # nothing new
            self.assertIsNone(wf.folder("cli_none"))
            repo = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(repo, ".git"))
            asked = []
            cb.WorkFolders(find=lambda cli: asked.append(cli)).poll(
                [_chat_meta("local_r", repo), _chat_meta("local_old", cwd, ago_min=8 * 24 * 60)], int(time.time() * 1000))
            self.assertEqual(asked, [])                    # a repository's chats, and old ones: nothing to read

    def test_project_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            clients, other = os.path.join(tmp, "Clients"), os.path.join(tmp, "Copy", "Clients")
            repo = os.path.join(tmp, "northwind-app")
            os.makedirs(os.path.join(repo, ".git"))
            sessions = [_chat_meta("local_a", clients, ago_min=12, title="Invoice export"),
                        _chat_meta("local_side", clients, ago_min=5, parent="local_a", title="Check the totals"),
                        _chat_meta("local_b", other, ago_min=30, title="Renewal"),
                        _chat_meta("local_r", os.path.join(repo, ".claude", "worktrees", "x"), ago_min=60),
                        _chat_meta("local_none", clients, ago_min=90),
                        _chat_meta("local_scratch", os.path.join(tmp, "scratch-2026-01-01-1"), ago_min=95),
                        _chat_meta("local_nocwd", None, ago_min=96),
                        _chat_meta("local_arch", clients, archived=True),
                        _chat_meta("local_old", clients, ago_min=8 * 24 * 60)]
            folder = {"cli_local_a": "Contoso", "cli_local_b": "contoso", "cli_local_old": "Fabrikam"}.get
            listed = {"local_a": _w("local_a"), "local_b": replace(_w("local_b", kind=cb.KIND_REVIEW), read=True)}
            groups = cb.project_groups(sessions, folder, listed, int(time.time() * 1000))
            self.assertEqual([(g.name, [c.desktop_id for c in g.chats]) for g in groups],
                             [("Contoso", ["local_a", "local_side", "local_b"]),     # side chat under its parent
                              ("northwind-app", ["local_r"]), ("Clients", ["local_none"]),
                              ("Scratch", ["local_scratch"]), ("No folder", ["local_nocwd"])])
            contoso = groups[0]
            self.assertEqual([(c.kind, c.side, c.read) for c in contoso.chats],
                             [(cb.KIND_NEEDS_YOU, False, False), (None, True, False), (cb.KIND_REVIEW, False, True)])
            self.assertEqual(cb.project_head(contoso), "Contoso · 3 chats · 1 needs you")
            self.assertEqual(cb.project_head(groups[1]), "northwind-app · 1 chat")


class ReminderTest(unittest.TestCase):
    def setUp(self):
        self.r = cb.Reminders(cb.Settings(first_after_min=5, repeat_every_min=20, max_reminders=3,
                                          toast_max_age_h=12))

    def test_first_then_repeat_then_cap(self):
        w = _w(since=NOW)
        self.assertEqual(self.r.due([w], NOW + 4 * MIN), [])
        self.assertEqual(self.r.due([w], NOW + 5 * MIN), [w])
        self.assertEqual(self.r.due([w], NOW + 6 * MIN), [])
        self.assertEqual(self.r.due([w], NOW + 25 * MIN), [w])
        self.assertEqual(self.r.due([w], NOW + 45 * MIN), [w])
        self.assertEqual(self.r.due([w], NOW + 300 * MIN), [])            # max_reminders reached

    def test_looking_at_it_restarts_the_clock(self):
        w = _w(since=NOW)
        self.assertEqual(self.r.due([w], NOW + 5 * MIN), [w])
        self.assertEqual(self.r.due([w], NOW + 10 * MIN, viewing=w.desktop_id), [])
        self.assertEqual(self.r.due([w], NOW + 14 * MIN), [])
        self.assertEqual(self.r.due([w], NOW + 15 * MIN), [w])

    def test_other_session_in_view_does_not_count(self):
        w = _w(since=NOW)
        self.assertEqual(self.r.due([w], NOW + 5 * MIN, viewing="local_other"), [w])

    def test_too_old_never_pops(self):
        w = _w(since=NOW - 13 * 60 * MIN)
        self.assertEqual(self.r.due([w], NOW), [])

    def test_pause_and_snooze(self):
        a, b = _w("local_a", NOW), _w("local_b", NOW)
        self.r.paused_until_ms = NOW + 10 * MIN
        self.assertEqual(self.r.due([a, b], NOW + 5 * MIN), [])
        self.r.snooze("local_a", NOW + 60 * MIN)
        self.assertEqual(self.r.due([a, b], NOW + 11 * MIN), [b])

    def test_snooze_ends_with_a_popup(self):
        w = _w(since=NOW)
        for t in (5, 25, 45):
            self.assertEqual(self.r.due([w], NOW + t * MIN), [w])
        self.r.snooze(w.desktop_id, NOW + 60 * MIN)
        self.assertEqual(self.r.due([w], NOW + 59 * MIN), [])
        self.assertEqual(self.r.due([w], NOW + 60 * MIN), [w])          # past max_reminders: asked for
        self.assertEqual(self.r.due([w], NOW + 61 * MIN), [])
        self.assertEqual(self.r.due([w], NOW + 80 * MIN), [w])          # then the usual cycle
        old = _w("local_old", since=NOW - 13 * 60 * MIN)                 # past toast_max_age_h too
        self.r.snooze(old.desktop_id, NOW)
        self.assertEqual(self.r.due([old], NOW + MIN), [old])
        late = _w("local_late", since=NOW - 13 * 60 * MIN)               # ended long ago: no pop-up
        self.r.snooze(late.desktop_id, NOW - 2 * 60 * MIN)
        self.assertEqual(self.r.due([late], NOW), [])
        seen = _w("local_seen", since=NOW)                               # on screen as it wakes: seen
        self.r.snooze(seen.desktop_id, NOW + 10 * MIN)
        self.assertEqual(self.r.due([seen], NOW + 10 * MIN, viewing=seen.desktop_id), [])
        self.assertEqual(self.r.due([seen], NOW + 11 * MIN), [])
        quiet = _w("local_quiet", since=NOW - 13 * 60 * MIN)             # paused as it wakes: after the pause
        self.r.snooze(quiet.desktop_id, NOW + 10 * MIN)
        self.r.paused_until_ms = NOW + 20 * MIN
        self.assertEqual(self.r.due([quiet], NOW + 10 * MIN), [])
        self.assertEqual(self.r.due([quiet], NOW + 20 * MIN), [quiet])

    def test_new_turn_starts_fresh(self):
        w1 = _w(since=NOW)
        for t in (5, 25, 45):
            self.r.due([w1], NOW + t * MIN)
        w2 = _w(since=NOW + 60 * MIN)
        self.assertEqual(self.r.due([w2], NOW + 64 * MIN), [])
        self.assertEqual(self.r.due([w2], NOW + 65 * MIN), [w2])


class MiscTest(unittest.TestCase):
    def test_deep_link(self):
        self.assertEqual(cb.deep_link("local_ab-12"),
                         "claude://code/continue?session=local_ab-12&source=desktop_action")

    def test_age_text(self):
        self.assertEqual(cb.age_text(4 * MIN), "4 min")
        self.assertEqual(cb.age_text(60 * MIN), "1h")                       # a whole hour: no "00m"
        self.assertEqual(cb.age_text(135 * MIN), "2h 15m")                 # never "2 h 15": a clock time in French
        self.assertEqual(cb.age_text(915 * MIN), "15h 15m")
        self.assertEqual(cb.age_text(50 * 60 * MIN), "2 d")
        noon = int(time.mktime((2026, 10, 30, 12, 0, 0, 0, 0, -1)) * 1000)
        self.assertEqual(cb.since_text(noon - 90 * MIN, noon), "since 10:30")
        self.assertEqual(cb.since_text(noon - 14 * 60 * MIN, noon), "since yesterday 22:00")
        self.assertTrue(cb.since_text(noon - 3 * 24 * 60 * MIN, noon).startswith("since "))

    def test_load_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "s.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"first_after_min": 2, "max_reminders": 6.0, "include_review_ready": False,
                           "repeat_every_min": -1, "poll_s": "x", "unknown": 1}, f)
            s = cb.load_settings(p)
            self.assertEqual((s.first_after_min, s.max_reminders, s.include_review_ready), (2.0, 6, False))
            self.assertEqual((s.repeat_every_min, s.poll_s), (20, 15))
            self.assertEqual(cb.load_settings(os.path.join(tmp, "missing.json")), cb.Settings())

    def test_window_place(self):
        """Settings and the Desk open beside the list, on its screen; else in the middle."""
        main, side = (0, 25, 1920, 1055), (1920, 0, 1440, 900)        # two screens, the list on the second
        listed = (3000, 60, 340, 400)                                  # top right of the second screen
        self.assertEqual(cb.window_place(520, 700, side, listed), (2468, 60, 520, 700))   # to its left, level
        self.assertEqual(cb.window_place(520, 2000, side, listed), (2468, 40, 520, 860))  # never taller than the screen
        self.assertEqual(cb.window_place(520, 700, side, (1940, 60, 340, 400)), (2292, 60, 520, 700))   # list on the left
        self.assertEqual(cb.window_place(520, 700, main, listed), (700, 202, 520, 700))   # not on this screen: middle
        self.assertEqual(cb.window_place(520, 700, main), (700, 202, 520, 700))

    def test_setting_value(self):
        """What the Settings window writes is checked the way the file is read."""
        self.assertEqual(cb.setting_value("first_after_min", 10), 10.0)
        self.assertEqual(cb.setting_value("max_reminders", 3.0), 3)
        self.assertEqual(cb.setting_value("list_working", False), False)
        self.assertEqual(cb.setting_value("sync_dir", "~/Shared "), os.path.expanduser("~/Shared"))
        self.assertEqual(cb.setting_value("time_log_tickets", " TICKET-~\\d+ "), "TICKET-~\\d+")   # not a path
        for key, v in (("first_after_min", -1), ("first_after_min", True), ("list_working", 1),
                       ("sync_dir", None), ("nope", 1)):
            self.assertIsNone(cb.setting_value(key, v), (key, v))

    def test_ticket_test(self):
        self.assertEqual(cb.ticket_test(""), (True, "No pattern: the time log notes no ticket numbers"))
        ok, words = cb.ticket_test("TICKET-(\\d+")
        self.assertFalse(ok)
        self.assertTrue(words.startswith("Not a pattern Claude Buddy can read"), words)
        self.assertEqual(cb.ticket_test("TICKET-\\d+"), (True, "Type a ticket number below to try it"))
        self.assertEqual(cb.ticket_test("TICKET-\\d+", "see TICKET-1042, TICKET-1042 and TICKET-7"),
                         (True, "Finds TICKET-1042, TICKET-7"))
        self.assertEqual(cb.ticket_test("TICKET-\\d+", "ticket 1042"), (True, 'Finds no ticket number in "ticket 1042"'))

    def test_label_and_toast_text(self):
        self.assertEqual(cb.label(cb.Waiting("l", None, "C:\\Dev\\proj\\", cb.KIND_REVIEW, NOW, None)), "proj")
        self.assertEqual(cb.label(cb.Waiting("l", None, "/Users/sam/site/", cb.KIND_REVIEW, NOW, None)), "site")
        self.assertEqual(cb.label(cb.Waiting("l", None, None, cb.KIND_REVIEW, NOW, None)), "Untitled chat")
        self.assertEqual(cb.label(cb.Waiting("l", "x" * 80, None, cb.KIND_REVIEW, NOW, None), 10), "x" * 9 + "…")
        one = cb.Waiting("l", "Fix it", None, cb.KIND_NEEDS_YOU, NOW - 7 * MIN, "Approve the commit")
        self.assertEqual(cb.toast_text([one], NOW),
                         ("Claude is waiting on you", "Fix it · 7 min\nApprove the commit\nClick to open."))
        many = [_w(f"local_{i}", NOW - i * MIN) for i in range(6)]
        head, body = cb.toast_text(many, NOW)
        self.assertEqual(head, "6 Claude chats are waiting on you")
        self.assertTrue(body.endswith("+ 2 more\nClick to open."))

    def test_open_link_elevated_goes_through_explorer(self):
        calls = []
        self.assertTrue(cb.open_link("claude://x", elevated=True, popen=calls.append, startfile=None,
                                     platform="win32"))
        self.assertEqual(calls, ['explorer.exe "claude://x"'])
        # A real chat link, with a query: explorer.exe opens Documents if it is not quoted
        self.assertTrue(cb.open_link(cb.deep_link("local_abc"), elevated=True, popen=calls.append,
                                     startfile=None, platform="win32"))
        self.assertEqual(calls[-1],
                         'explorer.exe "claude://code/continue?session=local_abc&source=desktop_action"')
        self.assertTrue(cb.open_link("claude://y", elevated=False, startfile=calls.append, platform="win32"))
        self.assertEqual(calls[-1], "claude://y")

        def boom(_):
            raise OSError("no handler")
        self.assertFalse(cb.open_link("claude://z", elevated=False, startfile=boom, platform="win32"))

    def test_claim_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, cb.CLAIM_FILE)
            self.assertFalse(cb.claim_active(p, time.time(), 90))
            cb.touch_claim(p)
            self.assertTrue(cb.claim_active(p, time.time(), 90))
            self.assertFalse(cb.claim_active(p, time.time() + 91, 90))     # the tracker stopped touching it
            cb.clear_claim(p)
            cb.clear_claim(p)                                               # already gone: no error
            self.assertFalse(cb.claim_active(p, time.time(), 90))

    def test_panel_head_and_rows(self):
        need = cb.Waiting("local_old", "Old one", None, cb.KIND_NEEDS_YOU, NOW - 13 * 60 * MIN, None)
        review = cb.Waiting("local_new", "New one", None, cb.KIND_REVIEW, NOW - 3 * MIN, "Check the diff")
        self.assertEqual(cb.panel_head([need]), "Claude: 1 needs you")
        self.assertEqual(cb.panel_head([need, need, review]), "Claude: 2 need you, 1 to review")
        self.assertEqual(cb.panel_head([review], paused=True), "Claude: 1 to review (reminders paused)")
        rows, more = cb.panel_rows([need, review], NOW)
        self.assertEqual(more, 0)
        self.assertEqual([r.desktop_id for r in rows], ["local_new", "local_old"])      # newest first
        self.assertEqual((rows[0].detail, rows[0].age, rows[0].stale), ("Check the diff", "3 min", False))
        self.assertEqual((rows[1].detail, rows[1].stale), ("Waiting for your answer", True))   # > 12 h
        rows, more = cb.panel_rows([_w(f"local_{i}", NOW - i * MIN) for i in range(11)], NOW)
        self.assertEqual((len(rows), more), (8, 3))
        self.assertEqual(cb.Settings().panel, True)

    def test_finished_rows_come_last_in_grey(self):
        need = cb.Waiting("local_need", "Need", None, cb.KIND_NEEDS_YOU, NOW - 60 * MIN, None)
        done = cb.Waiting("local_done", "Done", None, cb.KIND_FINISHED, NOW - MIN, None)
        self.assertEqual(cb.panel_head([need, done]), "Claude: 1 needs you · 1 finished")
        self.assertEqual(cb.panel_head([done]), "Claude: 1 finished")
        rows, _ = cb.panel_rows([done, need], NOW)
        self.assertEqual([r.desktop_id for r in rows], ["local_need", "local_done"])    # newer, but after
        self.assertEqual((rows[1].detail, rows[1].stale), ("Finished, not opened yet", True))

    def test_panel_position_and_saved_state(self):
        scr = (0, 0, 1000, 700)
        self.assertEqual(cb.panel_position(300, 200, scr, None, margin=12, top=48), (688, 48))   # top-right
        left = cb.panel_anchor(100, 300, 300, scr)                  # dropped in the left half
        self.assertEqual(left, {"x": 100, "y": 300, "side": "left"})
        self.assertEqual(cb.panel_position(200, 40, scr, left, margin=12, top=48), (100, 300))   # left edge stays
        right = cb.panel_anchor(600, 10, 300, scr)
        self.assertEqual(right, {"x": 900, "y": 10, "side": "right"})
        self.assertEqual(cb.panel_position(200, 40, scr, right, margin=12, top=48), (700, 10))   # right edge stays
        self.assertEqual(cb.anchor_point(right), (899, 10))
        self.assertEqual(cb.panel_position(300, 500, scr, left, margin=12, top=48), (100, 200))  # up, above the taskbar
        second = (1000, 0, 800, 600)                                 # a second monitor
        far = {"x": 1900, "y": 50, "side": "right"}
        self.assertEqual(cb.panel_position(300, 200, second, far, margin=12, top=48), (1500, 50))  # kept on it
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "panel.json")
            self.assertEqual(cb.load_panel_state(p), {"anchor": None, "locked": False, "mode": None, "dock": {}, "color": None, "hidden": False, "desk_open": False, "theme": None, "usual": None, "size": "normal"})
            self.assertTrue(cb.save_panel_state({"anchor": left, "locked": True, "mode": "edge",
                                                 "dock": {"D1": "top", "D2": "nowhere"}, "theme": "light"}, p))
            self.assertEqual(cb.load_panel_state(p), {"anchor": left, "locked": True, "mode": "edge",
                                                      "dock": {"D1": "top"}, "color": None, "hidden": False, "desk_open": False, "theme": "light", "usual": None, "size": "normal"})
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"mode": "ghost"}')                         # saved by 1.17.0: the see-through list
            self.assertEqual(cb.load_panel_state(p)["mode"], "edge")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"anchor": {"x": "1", "y": 2, "side": "up"}, "locked": 1, "mode": "sideways", "dock": 3, "hidden": 1, "theme": "<b>"}')
            self.assertEqual(cb.load_panel_state(p), {"anchor": None, "locked": False, "mode": None, "dock": {}, "color": None, "hidden": False, "desk_open": False, "theme": None, "usual": None, "size": "normal"})
            self.assertTrue(cb.save_panel_state({"hidden": True}, p))
            self.assertTrue(cb.load_panel_state(p)["hidden"])
            self.assertTrue(cb.save_panel_state({"size": "larger"}, p))
            self.assertEqual(cb.load_panel_state(p)["size"], "larger")
            self.assertTrue(cb.save_panel_state({"size": "gigantic"}, p))
            self.assertEqual(cb.load_panel_state(p)["size"], "normal")      # unknown: back to normal


class MacAndSyncTest(unittest.TestCase):
    def test_mac_paths(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home}
            self.assertEqual(cb.data_dir(env, platform="darwin"),
                             os.path.join(home, "Library", "Application Support", "TimeTracker", "data"))
            self.assertEqual(cb.session_roots(env), [])
            root = os.path.join(home, "Library", "Application Support", "Claude", "claude-code-sessions")
            os.makedirs(root)
            self.assertEqual([str(p) for p in cb.session_roots(env)], [root])

    def test_mac_open_front_app_and_remote_window(self):
        calls = []
        self.assertTrue(cb.open_link("claude://x", popen=calls.append, platform="darwin"))
        self.assertEqual(calls, [["open", "claude://x"]])
        runs = []

        def run(cmd, **_k):
            runs.append(cmd)
            out = "ASN:0x0-0x1a01a:\n" if cmd[1] == "front" else '"LSDisplayName"="Windows App"\n'
            return subprocess.CompletedProcess(cmd, 0, out, "")
        self.assertEqual(cb.mac_front_app(run), "windows app")
        self.assertEqual(runs[1], ["lsappinfo", "info", "-only", "name", "ASN:0x0-0x1a01a:"])
        self.assertTrue(cb.remote_in_front("windows app"))
        self.assertEqual((cb.claude_in_front("claude"), cb.claude_in_front("windows app")), (True, False))
        opened = []

        def run_open(cmd, **_k):
            opened.append(cmd)
            return subprocess.CompletedProcess(cmd, 0 if cmd[2] == "Microsoft Remote Desktop" else 1)
        self.assertTrue(cb.show_remote(platform="darwin", run=run_open))
        self.assertEqual(opened, [["open", "-a", "Windows App"], ["open", "-a", "Microsoft Remote Desktop"]])
        self.assertFalse(cb.show_remote(platform="win32", run=run_open))

    def test_machine_label(self):
        self.assertEqual(cb.machine_label("CPC-user-AB12C", platform="win32"), "Cloud PC")
        self.assertEqual(cb.machine_label("Sams-MacBook", platform="darwin"), "Mac")
        self.assertEqual(cb.machine_label("DESKTOP-1", platform="win32"), "DESKTOP-1")
        self.assertEqual(cb.shared_file_name("Sam's Mac"), "Sam_s_Mac.json")

    def test_share_and_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            mine = cb.Waiting("local_pc", "Contoso printer", "C:\\x", cb.KIND_NEEDS_YOU, NOW - 9 * MIN, "Approve?")
            pc = cb.StatusShare(tmp, "CPC-X", "Cloud PC")
            self.assertTrue(pc.publish([mine], NOW))
            self.assertFalse(pc.publish([mine], NOW + MIN))                  # unchanged: no rewrite
            self.assertTrue(pc.publish([mine], NOW + 6 * MIN))               # heartbeat
            self.assertEqual(cb.read_shared(tmp, "MacBook", NOW + 6 * MIN),
                             [cb.Waiting("local_pc", "Contoso printer", None, cb.KIND_NEEDS_YOU,
                                         NOW - 9 * MIN, "Approve?", "Cloud PC")])
            self.assertEqual(cb.read_shared(tmp, "CPC-X", NOW), [])          # not its own file
            self.assertEqual(cb.read_shared(tmp, "MacBook", NOW + 22 * MIN), [])   # stale: the Cloud PC is off
            cb.StatusShare(tmp, "CPC-X", "Cloud PC", titles=False).publish([mine], NOW)
            self.assertEqual([(w.title, w.needs_action) for w in cb.read_shared(tmp, "MacBook", NOW)], [(None, None)])
            with open(os.path.join(tmp, "junk.json"), "w", encoding="utf-8") as f:
                f.write("{not json")
            with open(os.path.join(tmp, "odd.json"), "w", encoding="utf-8") as f:
                json.dump({"updated_ms": NOW, "waiting": [{"id": 1}, {"id": "x", "kind": "bad", "since_ms": 1}]}, f)
            self.assertEqual(len(cb.read_shared(tmp, "MacBook", NOW)), 1)
            self.assertEqual(cb.read_shared(os.path.join(tmp, "missing"), "MacBook", NOW), [])

    def test_with_shared_and_text(self):
        local = [_w("local_a", NOW - 5 * MIN)]
        remote = [cb.Waiting("local_b", None, None, cb.KIND_REVIEW, NOW - 20 * MIN, None, "Cloud PC"),
                  cb.Waiting("local_a", "dup", None, cb.KIND_NEEDS_YOU, NOW, None, "Cloud PC"),
                  cb.Waiting("local_old", "x", None, cb.KIND_NEEDS_YOU, NOW - 9 * 24 * 60 * MIN, None, "Cloud PC")]
        merged = cb.with_shared(local, remote, now_ms=NOW, max_age_days=7)
        self.assertEqual([w.desktop_id for w in merged], ["local_b", "local_a"])
        self.assertEqual([w.desktop_id for w in cb.with_shared(local, remote, include_review=False)],
                         ["local_old", "local_a"])
        self.assertEqual(cb.toast_text([remote[0]], NOW),
                         ("Claude: ready for your review", "Untitled chat · 20 min · Cloud PC\nClick to open."))
        rows, _ = cb.panel_rows(merged, NOW)
        self.assertEqual((rows[1].detail, rows[1].source), ("Cloud PC · Ready for your review", "Cloud PC"))

    def test_viewing_a_set(self):
        r = cb.Reminders(cb.Settings())
        a, b = _w("local_a", NOW - 30 * MIN), _w("local_b", NOW - 30 * MIN)
        self.assertEqual(r.due([a, b], NOW, viewing={"local_a", "local_b"}), [])
        self.assertEqual(r.due([a, b], NOW + 4 * MIN, viewing=set()), [])        # 5 min after you looked
        self.assertEqual([w.desktop_id for w in r.due([a, b], NOW + 5 * MIN)], ["local_a", "local_b"])

    def test_string_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "s.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"sync_dir": "  ~/OneDrive/Claude Buddy ", "sync_titles": False, "remind_remote": True}, f)
            s = cb.load_settings(p)
            self.assertEqual(s.sync_dir, os.path.expanduser("~/OneDrive/Claude Buddy"))
            self.assertEqual((s.sync_titles, s.remind_remote), (False, True))
            self.assertEqual(cb.Settings().sync_dir, "")


WEEK = 7 * 24 * 60 * MIN


def _turn(since, turn, sid="local_a", source=None):
    return cb.Waiting(sid, "t", None, cb.KIND_NEEDS_YOU, since, None, source, turn)


class ModeClientTreeTest(unittest.TestCase):
    def test_docked_rules(self):
        screens = [("D1", 2560, 1440, True), ("D2", 1080, 1920, False)]
        self.assertEqual(cb.default_dock(screens), {"D1": "right", "D2": "off"})
        self.assertEqual(cb.default_dock([("P", 1080, 1920, True)]), {"P": "top"})         # portrait: on top
        self.assertEqual(cb.dock_edges(screens, {"D2": "left"}, {"D1": "bottom", "D2": "top"}),
                         {"D1": "bottom", "D2": "left"})                                    # menu > setting > default
        self.assertEqual(cb.dock_edges(screens, {"D1": "sideways"}), {"D1": "right", "D2": "off"})
        self.assertEqual((cb.strip_size("right"), cb.strip_size("top"), cb.strip_size("left", 1.5)), (180, 28, 270))
        mon = (0, 0, 2560, 1440)
        self.assertEqual(cb.dock_rect(mon, "right", 180), (2380, 0, 2560, 1440))
        self.assertEqual(cb.dock_rect((-1080, 0, 0, 1920), "top", 28), (-1080, 0, 0, 28))
        self.assertEqual(cb.fit_rect((2380, 0, 2560, 1392), "right", 180), (2380, 0, 2560, 1392))  # off the taskbar
        self.assertEqual(cb.fit_rect((0, 40, 2560, 1440), "top", 28), (0, 40, 2560, 68))          # under a top bar
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "s.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"dock_edges": {"D1": "left", "D2": 3}, "docked_opacity": 0.8}, f)
            s = cb.load_settings(p)
            self.assertEqual((s.dock_edges, s.docked_opacity), ({"D1": "left"}, 0.8))

    def test_modes(self):
        self.assertEqual(cb.effective_mode("edge", "darwin"), "edge")
        self.assertEqual(cb.effective_mode("ghost", "win32"), "edge")           # the see-through list is gone
        self.assertEqual(cb.effective_mode("docked", "win32"), "docked")
        self.assertEqual(cb.effective_mode("docked", "darwin"), "floating")      # the Mac: its menu bar
        self.assertEqual(cb.effective_mode("sideways", "win32"), "floating")
        self.assertEqual(cb.Settings().panel_mode, "floating")
        self.assertFalse(hasattr(cb.Settings(), "ghost_opacity"))

    def test_edge_line_place(self):
        scr = (0, 0, 1920, 1040)                                     # without the taskbar
        self.assertEqual(cb.edge_line_rect(48, scr, "right", w=6, h=56), (1914, 48, 6, 56))
        self.assertEqual(cb.edge_line_rect(48, scr, "left", w=6, h=56), (0, 48, 6, 56))
        self.assertEqual(cb.edge_line_rect(1030, scr, "right", w=6, h=56), (1914, 984, 6, 56))   # kept on screen
        second = (1920, -200, 1080, 1920)                            # a portrait screen above-right
        self.assertEqual(cb.edge_line_rect(-500, second, "right", w=6, h=56), (2994, -200, 6, 56))

    def _write(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_current_client_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, cb.CURRENT_FILE)
            self.assertIsNone(cb.read_current(p, now_ms=NOW))                               # missing
            good = {"client": " Contoso ", "app": "Code", "status": "active", "today_seconds": 5100,
                    "updated_ms": NOW - 5000, "chats": {"local_a": "Contoso", "local_b": "", "local_c": 5},
                    "window_title": "never read"}
            self._write(p, good)
            cur = cb.read_current(p, now_ms=NOW)
            self.assertEqual(cur, {"client": "Contoso", "app": "Code", "status": "active", "today_seconds": 5100,
                                   "updated_ms": NOW - 5000, "chats": {"local_a": "Contoso"}})
            self.assertEqual(cb.current_text(cur), "Contoso · 1h 25m today")
            self.assertEqual(cb.shared_current(cur),                                        # what leaves
                             {"client": "Contoso", "app": "Code", "status": "active", "updated_ms": NOW - 5000})
            self.assertIsNone(cb.read_current(p, now_ms=NOW + 3 * MIN))                     # stale: not running
            self._write(p, dict(good, status="busy"))
            self.assertIsNone(cb.read_current(p, now_ms=NOW))
            self._write(p, '{"client": "SI')                                                 # mid-write
            self.assertIsNone(cb.read_current(p, now_ms=NOW))
            self._write(p, dict(good, status="private", client=None))
            self.assertEqual(cb.current_text(cb.read_current(p, now_ms=NOW)), "Private")
            self._write(p, dict(good, client=None, today_seconds=0))
            self.assertEqual(cb.current_text(cb.read_current(p, now_ms=NOW)), "No client")

    def test_current_and_chat_clients_travel(self):
        tagged = cb.with_clients([_w("local_a"), _w("local_b")], {"local_a": "Contoso"})
        self.assertEqual([w.client for w in tagged], ["Contoso", None])
        with tempfile.TemporaryDirectory() as tmp:
            mac = cb.StatusShare(tmp, "Sams-MacBook", "Mac")
            cur = {"client": "Internal", "app": "Safari", "status": "active", "updated_ms": NOW - MIN}
            self.assertTrue(mac.publish(tagged, NOW, current=cur))
            self.assertFalse(mac.publish(tagged, NOW + MIN, current=dict(cur, updated_ms=NOW)))  # its time alone: no
            self.assertEqual({w.desktop_id: w.client for w in cb.read_shared(tmp, "CPC-X", NOW)},
                             {"local_a": "Contoso", "local_b": None})
            self.assertEqual(cb.remote_current(tmp, "CPC-X", NOW), [("Mac", "Internal · 1 min ago")])
            self.assertEqual(cb.remote_current(tmp, "CPC-X", NOW + 20 * MIN), [])            # the Mac is off
            mac.publish(tagged, NOW, current=dict(cur, status="private", client=None))
            self.assertEqual(cb.remote_current(tmp, "CPC-X", NOW), [("Mac", "Private · 1 min ago")])
            mac.publish(tagged, NOW + 2 * MIN)                                                   # no tracker there
            self.assertEqual(cb.remote_current(tmp, "CPC-X", NOW), [])

    def test_chat_trees_like_the_sidebar(self):
        d = _session(spawnedFrom={"sessionId": "local_mid", "taskId": "t", "sideSession": True})
        self.assertEqual(cb.parse_session(d).parent, "local_mid")
        leaf = cb.Waiting("local_leaf", "Enter TIME", None, cb.KIND_NEEDS_YOU, NOW - MIN, None)
        lone = cb.Waiting("local_lone", "Printer", None, cb.KIND_NEEDS_YOU, NOW - 30 * MIN, None)
        sessions = [cb.SessionMeta("local_root", True, 0, None, "Website redesign", None),       # archived: still a parent
                    cb.SessionMeta("local_mid", False, 0, None, "Image cleanup", "local_root"),
                    cb.SessionMeta("local_leaf", False, 0, leaf, "Enter TIME", "local_mid"),
                    cb.SessionMeta("local_lone", False, 0, lone, "Printer", None),
                    cb.SessionMeta("local_x", False, 0, None, "x", "local_y"),                 # a loop: no hang
                    cb.SessionMeta("local_y", False, 0, None, "y", "local_x")]
        waiting = cb.with_paths([leaf, lone], sessions)
        self.assertEqual(waiting[0].path, (("local_root", "Website redesign"), ("local_mid", "Image cleanup")))
        rows, more = cb.panel_rows(waiting, NOW)
        self.assertEqual([(r.desktop_id, r.kind, r.depth) for r in rows],                  # one grey line
                         [("local_root", cb.KIND_GROUP, 0), ("local_leaf", cb.KIND_NEEDS_YOU, 1),
                          ("local_lone", cb.KIND_NEEDS_YOU, 0)])
        self.assertEqual((rows[0].title, more), ("Website redesign › Image cleanup", 0))
        rows, more = cb.panel_rows(waiting, NOW, limit=1)                                     # headers count
        self.assertEqual(([r.desktop_id for r in rows], more), (["local_root"], 2))
        other = cb.Waiting("local_other", "Other", None, cb.KIND_REVIEW, NOW - 2 * MIN, None,
                           path=(("local_root", "Website redesign"),))
        rows, _ = cb.panel_rows(cb.with_paths([leaf], sessions) + [other], NOW)
        self.assertEqual([(r.desktop_id, r.depth) for r in rows],                          # two chats under
                         [("local_root", 0), ("local_mid", 1), ("local_leaf", 2), ("local_other", 1)])   # the root: no merge
        parent = cb.Waiting("local_mid", "Image cleanup", None, cb.KIND_REVIEW, NOW - 60 * MIN, None)
        rows, _ = cb.panel_rows(cb.with_paths([leaf, parent], sessions), NOW)               # the parent waits too
        self.assertEqual([(r.desktop_id, r.depth) for r in rows],
                         [("local_root", 0), ("local_mid", 1), ("local_leaf", 2)])
        self.assertEqual([r.kind for r in rows], [cb.KIND_GROUP, cb.KIND_REVIEW, cb.KIND_NEEDS_YOU])
        with tempfile.TemporaryDirectory() as tmp:                                           # trees travel too
            cb.StatusShare(tmp, "Sams-MacBook", "Mac").publish(waiting, NOW)
            remote = {w.desktop_id: w.path for w in cb.read_shared(tmp, "CPC-X", NOW)}
            self.assertEqual(remote["local_leaf"], waiting[0].path)
            cb.StatusShare(tmp, "Sams-MacBook", "Mac", titles=False).publish(waiting, NOW + MIN)
            remote = {w.desktop_id: w.path for w in cb.read_shared(tmp, "CPC-X", NOW)}
            self.assertEqual(remote["local_leaf"], (("local_root", None), ("local_mid", None)))


@unittest.skipIf(cbq is None, "PyQt5 not installed")
class TreeBarTest(unittest.TestCase):
    def test_only_the_top_chat_of_a_tree_has_the_bar(self):
        top = cb.PanelRow("local_a", cb.KIND_NEEDS_YOU, "A", "", "", False, None, "Cloud PC", "#34d399", 0)
        sub = cb.PanelRow("local_b", cb.KIND_NEEDS_YOU, "B", "", "", False, None, "Cloud PC", "#34d399", 1)
        self.assertIn("solid #34d399", cbq._bar(top))
        idle = cb.PanelRow("local_c", cb.KIND_FINISHED, "C", "", "", True, None, "Cloud PC", "#34d399", 0, hot=False)
        self.assertIn(f"solid {cbq.BAR_IDLE}", cbq._bar(idle))                  # nothing for you: dim, not its colour
        need = cb.Waiting("local_n", "N", None, cb.KIND_NEEDS_YOU, NOW, None)
        fin = cb.Waiting("local_f", "F", None, cb.KIND_FINISHED, NOW, None)
        self.assertEqual([r.hot for r in cb.panel_rows([need, fin], NOW, here="Cloud PC")[0]], [True, False])
        self.assertIn("solid transparent", cbq._bar(sub))                 # its dot only; the text still lines up
        self.assertEqual(cbq._bar(cb.PanelRow("local_c", cb.KIND_REVIEW, "C", "", "", False)), "")   # no sync


class PollErrorTest(unittest.TestCase):
    def test_an_error_says_where_never_what(self):
        def inner():
            raise KeyError("Contoso: printer scans")                         # a chat's title in the message
        try:
            inner()
        except KeyError as e:
            text = cb.error_text(e)
        self.assertRegex(text, r"^KeyError at test_claude_buddy\.py:\d+ test_an_error_says_where_never_what"
                               r" > test_claude_buddy\.py:\d+ inner$")
        self.assertNotIn("Contoso", text)
        self.assertEqual(cb.error_text(ValueError("x")), "ValueError")       # never raised: no place


def _meta(sid, *, ended=True, start=NOW - 12 * MIN, end=NOW - 10 * MIN, sent=(), parent=None, created=None,
          notes=()):
    """A parsed chat: its latest turn from `start` to `end`, ended waiting on the user
    (else running), the messages it sent other chats [(id, ms)], its side chats' reports."""
    d = _session(sessionId=sid, title=sid[6:].upper(), latestUserFrameAt=start, lastActivityAt=end,
                 createdAt=start - 60 * MIN if created is None else created,
                 peerReceipts=[{"targetSessionId": t, "sentAt": at, "delivery": "delivered"} for t, at in sent],
                 sideSessionNotes=[{"sessionId": c, "at": at, "report": "x"} for c, at in notes])
    if parent:
        d["spawnedFrom"] = {"sessionId": parent, "sideSession": True}
    if not ended:
        del d["postTurnSummary"]
    return cb.parse_session(d)


def _follow(sessions, now=NOW):
    return {w.desktop_id: w for w in cb.with_handoffs(cb.waiting_list(sessions, now_ms=now), sessions, now)}


class HandoffTest(unittest.TestCase):
    def test_running_turns_and_sent_messages(self):
        busy = _meta("local_b", ended=False, start=NOW - 3 * MIN, end=NOW - MIN)
        self.assertEqual((busy.running, busy.waiting, busy.turn_start_ms), (True, None, NOW - 3 * MIN))
        self.assertTrue(cb.working(busy, NOW))
        self.assertFalse(cb.working(busy, NOW + 20 * MIN))                   # silent that long: not counted
        self.assertFalse(_meta("local_a").running)                          # ended with its summary
        self.assertTrue(cb.parse_session(_session(latestUserFrameAt=NOW, lastActivityAt=NOW)).running)  # user wrote last
        self.assertFalse(cb.parse_session(_session(interruptedAwaitingPerson={"x": 1})).running)
        d = _session(peerReceipts=[{"targetSessionId": "local_b", "sentAt": NOW}, {"sentAt": NOW}, "x",
                                   {"targetSessionId": "local_c", "sentAt": "soon"},
                                   {"targetSessionId": "local_d", "sentAt": NOW, "deliveredAt": NOW + MIN}],
                     sideSessionNotes=[{"sessionId": "local_k", "at": NOW - MIN, "report": "never read"}, {"at": 1}],
                     queuedSideSessionNotes=[{"sessionId": "local_k", "at": NOW}])
        m = cb.parse_session(d)
        self.assertEqual(m.sent, (("local_b", NOW), ("local_d", NOW)))
        self.assertEqual(m.notes, (("local_k", NOW - MIN), ("local_k", NOW)))
        self.assertEqual(cb.parse_session(_session(peerReceipts={"odd": 1})).sent, ())

    def test_a_message_in_its_last_turn_hands_the_work_on(self):
        a = _meta("local_a", sent=[("local_b", NOW - 11 * MIN)])
        b = _meta("local_b", ended=False, start=NOW - 3 * MIN, end=NOW - MIN)
        got = _follow([a, b])
        self.assertEqual((got["local_a"].kind, got["local_a"].to), (cb.KIND_HANDED, ("local_b", "B", "working")))
        self.assertEqual((got["local_b"].kind, got["local_b"].since_ms), (cb.KIND_WORKING, NOW - 3 * MIN))
        self.assertEqual(cb.actionable(list(got.values())), [])             # nothing to answer: no badge, no toast
        self.assertEqual(cb.panel_head(list(got.values())), "Claude: 1 working")
        rows = {r.desktop_id: r for r in cb.panel_rows(list(got.values()), NOW)[0]}
        self.assertEqual((rows["local_a"].detail, rows["local_a"].to, rows["local_a"].stale),
                         ("→ B · working now", "local_b", True))
        self.assertEqual((rows["local_b"].detail, rows["local_b"].to), ("Working now", None))
        later = _follow([a, b], NOW + 20 * MIN)                               # b silent since: still where the work went
        self.assertEqual((later["local_a"].to[2], "local_b" in later), ("quiet", False))
        self.assertEqual(cb.panel_rows([later["local_a"]], NOW)[0][0].detail, "→ B")

    def test_a_message_of_an_earlier_turn_does_not(self):
        a = _meta("local_a", sent=[("local_b", NOW - 30 * MIN), ("local_gone", NOW - 11 * MIN)])  # gone: unknown chat
        b = _meta("local_b", ended=False, start=NOW - 3 * MIN, end=NOW - MIN)
        got = _follow([a, b])
        self.assertEqual((got["local_a"].kind, got["local_a"].to), (cb.KIND_NEEDS_YOU, ()))
        self.assertNotIn("local_b", got)                                     # another tree: not listed

    def test_side_chats_it_started(self):
        a = _meta("local_a")
        c = _meta("local_c", parent="local_a", created=NOW - 11 * MIN, start=NOW - 9 * MIN, end=NOW - 8 * MIN)
        got = _follow([a, c])                                                # started in its last turn
        self.assertEqual(got["local_a"].to, ("local_c", "C", cb.KIND_NEEDS_YOU))
        self.assertEqual(got["local_c"].kind, cb.KIND_NEEDS_YOU)            # the one to answer
        self.assertEqual(cb.panel_rows([got["local_a"]], NOW)[0][0].detail, "→ C · needs you there")
        d = _meta("local_d", parent="local_a", created=NOW - 5 * 60 * MIN, ended=False,
                  start=NOW - 2 * MIN, end=NOW - MIN)
        got = _follow([a, d])                                                # an older side chat working now
        self.assertEqual(got["local_a"].to, ("local_d", "D", "working"))
        quiet = _meta("local_d", parent="local_a", created=NOW - 5 * 60 * MIN)
        self.assertEqual(_follow([a, quiet])["local_a"].kind, cb.KIND_NEEDS_YOU)   # older and idle: its own

    def test_hand_offs_are_followed_and_the_work_can_come_back(self):
        a = _meta("local_a", sent=[("local_b", NOW - 11 * MIN)])
        b = _meta("local_b", start=NOW - 9 * MIN, end=NOW - 8 * MIN, sent=[("local_c", NOW - 17 * MIN // 2)])
        c = _meta("local_c", ended=False, start=NOW - 8 * MIN, end=NOW - MIN)
        got = _follow([a, b, c])
        self.assertEqual((got["local_a"].to, got["local_b"].to), (("local_c", "C", "working"),) * 2)
        back = _meta("local_b", start=NOW - 9 * MIN, end=NOW - 8 * MIN, sent=[("local_a", NOW - 17 * MIN // 2)])
        got = _follow([a, back])                                             # b sent it back to a, later
        self.assertEqual((got["local_a"].kind, got["local_b"].to),
                         (cb.KIND_NEEDS_YOU, ("local_a", "A", cb.KIND_NEEDS_YOU)))
        early = _meta("local_b", start=NOW - 12 * MIN, end=NOW - 56 * MIN // 5, sent=[("local_c", NOW - 23 * MIN // 2)])
        got = _follow([a, early, c])                                         # b's own hand-off is older than a's
        self.assertEqual(got["local_a"].to, ("local_b", "B", cb.KIND_NEEDS_YOU))

    def test_a_turn_that_only_passed_a_report_on(self):
        kid = _meta("local_k", parent="local_p", start=NOW - 9 * MIN, end=NOW - 8 * MIN)   # waits on you
        p = _meta("local_p", start=NOW - 8 * MIN, end=NOW - 7 * MIN, notes=[("local_k", NOW - 8 * MIN)])
        self.assertEqual(_follow([p, kid])["local_p"].to, ("local_k", "K", cb.KIND_NEEDS_YOU))
        self.assertEqual(_follow([p, replace(kid, waiting=None)])["local_p"].kind, cb.KIND_NEEDS_YOU)  # kid done
        moved_on = replace(kid, waiting=None, activity_ms=NOW - 2 * MIN)    # done, but it worked after p relayed it
        self.assertEqual(_follow([p, moved_on])["local_p"].to, ("local_k", "K", "quiet"))
        queued = _meta("local_p", start=NOW - 30 * MIN, end=NOW - 29 * MIN, notes=[("local_k", NOW - 5 * MIN)])
        self.assertEqual(_follow([queued, kid])["local_p"].to[0], "local_k")   # news came after its turn
        older = _meta("local_p", notes=[("local_k", NOW - 40 * MIN)])
        self.assertEqual(_follow([older, kid])["local_p"].kind, cb.KIND_NEEDS_YOU)  # its question is its own

    def test_running_chats_of_a_listed_tree_show_working(self):
        parent = _meta("local_p", ended=False, start=NOW - 4 * MIN, end=NOW - MIN)
        kid = _meta("local_k", parent="local_p", created=NOW - 60 * MIN)
        other = _meta("local_z", ended=False, start=NOW - 4 * MIN, end=NOW - MIN)   # another tree, nothing listed
        got = cb.with_paths(list(_follow([parent, kid, other]).values()), [parent, kid, other])
        rows, _ = cb.panel_rows(got, NOW)
        self.assertEqual([(r.desktop_id, r.kind, r.depth) for r in rows],
                         [("local_p", cb.KIND_WORKING, 0), ("local_k", cb.KIND_NEEDS_YOU, 1)])

    def test_every_running_chat_shows_working(self):
        new = _meta("local_n", ended=False, start=NOW - 2 * MIN, end=NOW - MIN)   # just started, nothing waits
        old = _meta("local_o", ended=False, start=NOW - 40 * MIN, end=NOW - 30 * MIN)   # silent: stopped
        done = _meta("local_d")
        self.assertEqual(_follow([new, old, done]).keys(), {"local_d"})     # by default: only under a waiting chat
        got = {w.desktop_id: w for w in cb.with_handoffs(cb.waiting_list([new, old, done], now_ms=NOW),
                                                         [new, old, done], NOW, every_working=True)}
        self.assertEqual((got.keys(), got["local_n"].kind), ({"local_n", "local_d"}, cb.KIND_WORKING))
        self.assertEqual(cb.panel_head(list(got.values())), "Claude: 1 needs you · 1 working")
        self.assertEqual(cb.actionable(list(got.values())), [got["local_d"]])   # working: no badge, no toast
        archived = replace(new, archived=True)
        self.assertEqual(cb.with_handoffs([], [archived], NOW, every_working=True), [])

    def test_a_long_tool_call_keeps_it_working(self):
        busy = _meta("local_b", ended=False, start=NOW - 3 * MIN, end=NOW - MIN)
        later = NOW + 40 * MIN                                               # silent 41 min
        self.assertFalse(cb.working(busy, later))
        self.assertFalse(cb.working(replace(busy, doing="think"), later))   # reading a result: never that long
        self.assertTrue(cb.working(replace(busy, doing="build"), later))     # a build, a helper: still going
        self.assertTrue(cb.working(replace(busy, doing="agents"), later))
        self.assertFalse(cb.working(replace(busy, doing="build"), NOW + 3 * 60 * MIN))   # 3 hours: stopped

    def test_hand_offs_travel(self):
        a = _meta("local_a", sent=[("local_b", NOW - 11 * MIN)])
        b = _meta("local_b", ended=False, start=NOW - 3 * MIN, end=NOW - MIN)
        mine = list(_follow([a, b]).values())
        with tempfile.TemporaryDirectory() as tmp:
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish(mine, NOW)
            got = {w.desktop_id: w for w in cb.read_shared(tmp, "Sams-MacBook", NOW)}
            self.assertEqual((got["local_a"].kind, got["local_a"].to, got["local_a"].source),
                             (cb.KIND_HANDED, ("local_b", "B", "working"), "Cloud PC"))
            self.assertEqual(got["local_b"].kind, cb.KIND_WORKING)
            cb.StatusShare(tmp, "CPC-X", "Cloud PC", titles=False).publish(mine, NOW)
            self.assertEqual(cb.read_shared(tmp, "Sams-MacBook", NOW)[0].to, ("local_b", None, "working"))
            with open(os.path.join(tmp, "CPC-X.json"), "w", encoding="utf-8") as f:   # a hand-off without its chat
                json.dump({"machine": "CPC-X", "updated_ms": NOW, "waiting": [
                    {"id": "local_a", "kind": cb.KIND_HANDED, "since_ms": NOW, "to": ["local_b", "B"]}]}, f)
            self.assertEqual(cb.read_shared(tmp, "Sams-MacBook", NOW), [])

    def test_activity_of_a_tool_call(self):
        k = cb.activity_kind
        self.assertEqual([k("PowerShell", {"command": "python -m unittest discover"}),
                          k("Bash", {"command": "npm ci && ./installer/build_exe.ps1 -Zip"}),
                          k("Bash", {"command": "git status"}), k("Bash", {"command": "x", "run_in_background": True}),
                          k("Bash", {"command": "Start-Sleep 30"}), k("Edit", {}), k("Grep", {}),
                          k("mcp__Claude_Browser__navigate", {}), k("WebSearch", {}), k("Agent", {}),
                          k("mcp__ccd_session__start_session", {}), k("Monitor", {}),
                          k("mcp__579393b0__get_ticket_details", {}), k("ToolSearch", {}), k("Bash", None)],
                         ["build", "build", "shell", "wait", "wait", "edit", "read", "web", "web", "agents",
                          "agents", "wait", "tool", "think", "shell"])
        self.assertNotIn("git", json.dumps(cb.ACTIVITIES))                    # only kinds, never a command

    def test_activity_from_the_end_of_the_transcript(self):
        def call(i, name, **inp):
            return {"type": "assistant", "isSidechain": False, "message": {"content": [
                {"type": "tool_use", "id": i, "name": name, "input": inp}]}}

        def result(i):
            return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i}]}}
        thinking = {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "..."}]}}
        done = {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}}
        typed = {"type": "user", "message": {"content": [{"type": "text", "text": "next"}]}}
        hook = {"type": "system", "subtype": "stop_hook_summary"}
        cases = [
            ([call("1", "Read"), result("1"), call("2", "PowerShell", command="pytest -q")], "build"),   # running
            ([call("1", "Read"), result("1")], "think"),                                             # reading it
            ([call("1", "Edit"), call("2", "mcp__ccd_turn__update_plan"), result("2")], "edit"),     # plan: not it
            ([call("1", "Grep"), call("2", "Edit"), result("2")], "read"),                           # parallel calls
            ([{"type": "user", "message": {"content": [{"type": "text", "text": "go"}]}}], "think"),
            ([call("1", "Read"), thinking], "think"),
            ([call("9", "Agent"), {"type": "assistant", "isSidechain": True, "message": {"content": [
                {"type": "tool_use", "id": "s", "name": "Edit", "input": {}}]}}], "agents"),         # its helper's: not it
            ([{"type": "custom-title", "customTitle": "x"}], None),
            ([call("1", "Read"), result("1"), {"type": "assistant", "message": {
                "stop_reason": "end_turn", "content": [{"type": "text", "text": "done"}]}},
              {"type": "system", "subtype": "turn_duration"}], cb.ENDED),                             # turn over
            ([call("1", "Bash", command="npm run build"), {"type": "user", "message": {"content": [
                {"type": "text", "text": "[Request interrupted by user for tool use]"}]}}], cb.ENDED),   # stopped
            ([call("1", "Read"), result("1"), call("2", "AskUserQuestion")], cb.ASKING),             # a question card
            ([call("1", "Read"), result("1"), call("2", cb.BOX_TOOL, recap="x", ask="Ship it?"), result("2"),
              hook], cb.ASKING),                                       # older app: the box itself ends the turn
            ([call("2", cb.BOX_TOOL, recap="x", ask="Ship it?"), result("2"), done], cb.ASKING),   # newer app
            ([call("2", cb.BOX_TOOL, recap="x"), result("2"), done, hook], cb.ENDED),               # no question
            ([call("2", cb.BOX_TOOL, recap="x", ask=" "), result("2"), done], cb.ENDED),
            ([call("2", cb.BOX_TOOL, recap="x", ask="Ship it?"), result("2"), done, typed,
              call("3", "Read"), result("3"), done], cb.ENDED),       # that question was an earlier turn's
            ([call("2", cb.BOX_TOOL, recap="x", ask="Ship it?"), result("2")], "think"),   # its closing words to come
            ([call("1", "Read"), result("1"), hook], cb.ENDED),
            ([hook, typed, call("1", "Read")], "read"),                                     # a new turn since
        ]
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "t.jsonl")
            for lines, want in cases:
                with open(p, "w", encoding="utf-8") as f:
                    f.write('{"type": "summary"}\n' + "\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
                self.assertEqual(cb.chat_activity(p), want, lines)
            self.assertIsNone(cb.chat_activity(os.path.join(tmp, "missing.jsonl")))
            proj = os.path.join(tmp, "projects", "C--Dev-x")
            os.makedirs(proj)
            open(os.path.join(proj, "cli-1.jsonl"), "w").close()
            self.assertEqual(cb.find_transcript("cli-1", [os.path.join(tmp, "projects")]),
                             os.path.join(proj, "cli-1.jsonl"))
            self.assertIsNone(cb.find_transcript("cli-2", [os.path.join(tmp, "projects")]))
        self.assertEqual(cb.transcript_dirs({"CLAUDE_CONFIG_DIR": "/cfg"}), [os.path.join("/cfg", "projects")])

    def test_transcripts_tell_who_really_runs_and_doing_what(self):
        a = _meta("local_a", sent=[("local_b", NOW - 11 * MIN)])
        b = replace(_meta("local_b", ended=False, start=NOW - 40 * MIN, end=NOW - 30 * MIN), cli_id="cli-b")

        def check(kind, written=NOW - MIN):
            metas = cb.with_transcripts([a, b], NOW, find=lambda cli: "/t/" + cli, read=lambda path: kind,
                                        mtime=lambda path: written)
            return {w.desktop_id: w for w in cb.with_handoffs(cb.waiting_list(metas, now_ms=NOW), metas, NOW)}
        self.assertEqual(_follow([a, b])["local_a"].to[2], "quiet")          # session file alone: silent 30 min
        got = check("build")                                                 # its transcript: still building
        self.assertEqual((got["local_a"].to[2], got["local_b"].kind, got["local_b"].activity),
                         ("working", cb.KIND_WORKING, "build"))
        rows = {r.desktop_id: r for r in cb.panel_rows(list(got.values()), NOW)[0]}
        self.assertEqual((rows["local_b"].detail, rows["local_b"].activity), ("Building or testing", "build"))
        got = check(cb.ENDED)                                                # its turn is over: not working
        self.assertEqual((got["local_a"].to[2], "local_b" in got), ("quiet", False))
        got = check(cb.ASKING)                                               # a question card: needs you
        self.assertEqual((got["local_a"].to[2], got["local_b"].kind, got["local_b"].needs_action),
                         (cb.KIND_NEEDS_YOU, cb.KIND_NEEDS_YOU, "Claude asked you a question in this chat"))
        self.assertEqual(check("dancing")["local_b"].activity, None)         # working, doing what: unknown
        self.assertEqual(check(None)["local_a"].to[2], "quiet")              # no transcript: as before
        stuck = replace(b, activity_ms=NOW - 3 * 24 * 60 * MIN)              # "running" for 3 days
        reads = []

        def look(looks, written=NOW - 3 * 24 * 60 * MIN, kind=cb.ASKING):
            return {m.desktop_id: m for m in cb.with_transcripts(
                [stuck], NOW, find=lambda cli: "/t/" + cli, read=lambda path: reads.append(path) or kind,
                mtime=lambda path: written, looks=looks, old_ms=30 * 24 * 60 * MIN)}
        self.assertTrue(look(None)["local_b"].running)                       # no cache: too old to look at
        self.assertEqual(reads, [])
        looks = {}
        got = look(looks)["local_b"]                                         # it ended on a question long ago
        self.assertEqual((got.running, got.waiting.kind, reads), (False, cb.KIND_NEEDS_YOU, ["/t/cli-b"]))
        look(looks)
        self.assertEqual(len(reads), 1)                                      # unchanged: not read again
        look(looks, written=NOW - MIN)
        self.assertEqual(len(reads), 2)                                      # written since: read again
        cb.with_transcripts([], NOW, looks=looks)
        self.assertEqual(looks, {})                                          # no longer running: forgotten
        with tempfile.TemporaryDirectory() as tmp:                           # the kind travels, nothing else
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish(list(check("build").values()), NOW)
            remote = {w.desktop_id: w for w in cb.read_shared(tmp, "Mac", NOW)}
            self.assertEqual(remote["local_b"].activity, "build")

    def test_later_sets_a_chat_and_its_tree_aside(self):
        root = cb.Waiting("local_root", "Website", None, cb.KIND_HANDED, NOW - 20 * MIN, None)
        kid = cb.Waiting("local_kid", "Build", None, cb.KIND_NEEDS_YOU, NOW - 5 * MIN, None,
                         path=(("local_root", "Website"),))
        other = _w("local_o")
        pc, mac = cb.load_done("/nonexistent/done.json"), cb.load_done("/nonexistent/done.json")
        cb.set_later(pc, "local_root", True, NOW)
        later = cb.effective_later([pc, mac])
        self.assertEqual(cb.split_later([root, kid, other], later), ([other], [root, kid]))   # the whole tree
        cb.set_later(mac, "local_root", False, NOW + MIN)                   # brought back on the Mac
        self.assertEqual(cb.effective_later([pc, mac]), set())
        cb.set_later(pc, "local_kid", True, NOW + 2 * MIN)                  # only the side chat
        self.assertEqual(cb.split_later([root, kid, other], cb.effective_later([pc, mac])), ([root, other], [kid]))
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, cb.DONE_FILE)
            cb.mark_done(pc, kid, NOW, keep_ms=WEEK)                          # done marks keep the later ones
            cb.clear_done(pc, NOW + 3 * MIN)                                  # and so does "bring back"
            self.assertTrue(cb.save_done(pc, p))
            self.assertEqual(cb.load_done(p)["later"]["local_kid"], {"on": True, "at": NOW + 2 * MIN})
            cb.set_later(pc, "local_off", False, NOW + 3 * MIN)
            cb.set_later(pc, "local_new", True, NOW + 31 * 24 * 60 * MIN)     # a month on: old choices go,
            self.assertEqual(sorted(pc["later"]), ["local_kid", "local_new", "local_root"])   # not the pins
            cb.set_later(pc, "local_new", True, NOW + 181 * 24 * 60 * MIN)    # half a year on: those too
            self.assertEqual(sorted(pc["later"]), ["local_new"])
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"later": {"local_x": {"on": "yes", "at": 1}, "local_y": {"on": True, "at": 2}}}, f)
            self.assertEqual(cb.load_done(p)["later"], {"local_y": {"on": True, "at": 2}})

    def test_desk_pins_wake_up_and_go_quiet(self):
        day = 24 * 60 * MIN
        t = time.localtime(NOW / 1000)
        tomorrow = time.localtime(cb.wake_time("tomorrow", NOW) / 1000)
        self.assertEqual((tomorrow.tm_hour, tomorrow.tm_min, tomorrow.tm_yday), (9, 0, (t.tm_yday % 365) + 1))
        monday = cb.wake_time("monday", NOW)
        self.assertEqual(time.localtime(monday / 1000).tm_wday, 0)
        self.assertTrue(NOW < monday <= NOW + 7 * day + 9 * 60 * MIN)
        self.assertEqual(time.localtime(cb.wake_time("week", NOW) / 1000)[:4], time.localtime(NOW / 1000 + 7 * 86400)[:3] + (9,))
        self.assertEqual(time.localtime(cb.wake_time("date", NOW, (2026, 12, 1)) / 1000)[:4], (2026, 12, 1, 9))
        self.assertIsNone(cb.wake_time("none", NOW))
        self.assertEqual(cb.wake_text(None, NOW), "No date")
        self.assertEqual(cb.wake_text(cb.wake_time("tomorrow", NOW), NOW), "Wakes tomorrow 09:00")

        root = cb.Waiting("local_root", "Website", None, cb.KIND_HANDED, NOW - 4 * day, None)
        kid = cb.Waiting("local_kid", "Build", None, cb.KIND_NEEDS_YOU, NOW - 5 * day, "Which OU?",
                         path=(("local_root", "Website"),))
        fresh = _w("local_new", NOW - day)
        busy = cb.Waiting("local_busy", "Tests", None, cb.KIND_WORKING, NOW - 5 * day, None)
        self.assertEqual(cb.split_quiet([root, kid, fresh, busy], NOW, 3, idle_after_h=2), ([fresh, busy], [root, kid]))
        self.assertEqual(cb.split_quiet([root, kid, fresh], NOW, 3), ([root, fresh], [kid]))   # idle 0: hand-off stays
        self.assertEqual(cb.split_quiet([root, kid], NOW, 0), ([root, kid], []))           # 0: never quiet
        done3 = _w("local_f3", NOW - 3 * 60 * MIN, cb.KIND_FINISHED)                     # nothing for you: 2 hours
        done1 = _w("local_f1", NOW - 60 * MIN, cb.KIND_FINISHED)
        read = cb.Waiting("local_rd", "t", None, cb.KIND_REVIEW, NOW - 3 * 60 * MIN, None, read=True)
        ask = _w("local_ask", NOW - 3 * 60 * MIN)                                          # needs you: 3 days
        self.assertEqual(cb.split_quiet([done3, done1, read, ask], NOW, 3, idle_after_h=2),
                         ([done1, ask], [done3, read]))
        back = {"local_root": NOW - MIN}                                     # brought back: its tree too
        self.assertEqual(cb.split_quiet([root, kid, fresh], NOW, 3, back), ([root, kid, fresh], []))

        pc, mac = cb.load_done("/nonexistent/done.json"), cb.load_done("/nonexistent/done.json")
        cb.set_later(pc, "local_kid", True, NOW - 2 * day, note="Ask Jordan", wake=NOW - MIN, title="Build",
                     where="Cloud PC")
        cb.set_later(mac, "local_mac", True, NOW - day, title="Mac work", where="Mac")
        cb.set_later(pc, "local_soon", True, NOW - day, wake=NOW + day)
        cb.set_later(pc, "local_off", False, NOW - 2 * MIN)
        pins = cb.effective_pins([pc, mac])
        self.assertEqual(cb.effective_later([pc, mac], NOW), {"local_mac", "local_soon"})   # local_kid woke up
        self.assertEqual(cb.back_times(pins, NOW), {"local_kid": NOW - MIN, "local_off": NOW - 2 * MIN})
        due = cb.due_rows(pins, NOW, {"local_kid": kid}, local_ids={"local_kid"})
        self.assertEqual([(w.desktop_id, w.kind, w.since_ms, w.needs_action, w.source, w.path) for w in due],
                         [("local_kid", cb.KIND_DUE, NOW - MIN, "Ask Jordan", None, kid.path)])
        self.assertEqual(cb.due_rows(pins, NOW, {}, local_ids=set())[0].source, "Cloud PC")     # on the Mac
        self.assertEqual(cb.due_rows(pins, NOW, {}, local_ids=set(), include_remote=False), [])
        parked = [cb.Waiting("local_x", "x", None, cb.KIND_NEEDS_YOU, NOW, None,
                             path=(("local_mac", "Mac work"),), source="Mac")]
        desk = cb.desk_pins(pins, NOW, parked, titles={"local_soon": "Soon"}, local_ids={"local_soon"})
        self.assertEqual([(p.desktop_id, p.title, p.kind, p.source, p.wake) for p in desk],
                         [("local_soon", "Soon", None, None, NOW + day),            # a day first,
                          ("local_mac", "Mac work", cb.KIND_NEEDS_YOU, "Mac", None)])   # its tree needs you
        self.assertEqual([p.desktop_id for p in cb.desk_pins(pins, NOW, [], titles={}, local_ids={"local_soon"},
                                                             include_remote=False)], ["local_soon"])
        self.assertEqual(cb.desk_head(2, 3), "Desk · 2 pinned · 3 gone quiet")
        self.assertEqual(cb.desk_head(0, 0), "Desk")

        with tempfile.TemporaryDirectory() as tmp:                           # notes stay home without titles
            cb.StatusShare(tmp, "CPC-X", "Cloud PC", titles=False).publish([], NOW, pc)
            with open(os.path.join(tmp, "CPC-X.json"), encoding="utf-8") as f:
                shared = json.load(f)["done"]["later"]["local_kid"]
            self.assertEqual(shared, {"on": True, "at": NOW - 2 * day, "wake": NOW - MIN, "where": "Cloud PC"})
            p = os.path.join(tmp, cb.DONE_FILE)
            cb.save_done(pc, p)
            self.assertEqual(cb.load_done(p)["later"]["local_kid"]["note"], "Ask Jordan")

    def test_hand_offs_fold_into_where_the_work_is(self):
        a = cb.Waiting("local_a", "Website", None, cb.KIND_HANDED, NOW - 60 * MIN, None, to=("local_c", "Enter", "review"))
        b = cb.Waiting("local_b", "Build", None, cb.KIND_HANDED, NOW - 50 * MIN, None, to=("local_c", "Enter", "review"),
                       path=(("local_a", "Website"),))
        c = cb.Waiting("local_c", "Enter", None, cb.KIND_REVIEW, NOW - MIN, None,
                       path=(("local_a", "Website"), ("local_b", "Build")))
        lost = cb.Waiting("local_l", "Lost", None, cb.KIND_HANDED, NOW - MIN, None, to=("local_q", "Quiet one", "quiet"))
        everything = {"local_a", "local_b", "local_c", "local_l"}
        self.assertEqual(cb.fold_handed([a, b, c, lost], everything), [c, lost])   # lost: its work is listed nowhere
        rows, _more = cb.panel_rows(cb.fold_handed([a, b, c], everything), NOW)
        self.assertEqual([(r.kind, r.title, r.depth) for r in rows],
                         [(cb.KIND_GROUP, "Website › Build", 0), (cb.KIND_REVIEW, "Enter", 1)])
        self.assertEqual(cb.fold_handed([a, b], {"local_a", "local_b", "local_c"}), [])   # c marked done: all go

    def test_done_this_week_undo_and_focus(self):
        day = 24 * 60 * MIN
        a, b = _w("local_a", NOW - day), _w("local_b", NOW - 9 * day)
        pc, mac = cb.load_done("/nonexistent/done.json"), cb.load_done("/nonexistent/done.json")
        cb.mark_done(mac, a, NOW - MIN, keep_ms=30 * day)
        cb.mark_done(pc, b, NOW - 8 * day, keep_ms=30 * day)
        done = cb.effective_done([pc, mac])
        self.assertEqual(cb.recently_done([a, b], done, NOW), [(a, NOW - MIN)])       # b: last week
        cb.undo_done(pc, "local_a", NOW)                                     # undone here, marked on the Mac
        self.assertEqual(sorted(cb.effective_done([pc, mac])), ["local_b"])
        cb.mark_done(mac, a, NOW + MIN, keep_ms=30 * day)                     # marked again later: done again
        self.assertIn("local_a", cb.effective_done([pc, mac]))

        kid = cb.Waiting("local_kid", "Build", None, cb.KIND_NEEDS_YOU, NOW - MIN, None,
                         path=(("local_root", "Website"),))
        trees = [kid, _w("local_x", NOW - 3 * MIN), _w("local_y", NOW - 2 * MIN)]
        self.assertIsNone(cb.focus_excess(trees, 3))
        self.assertIsNone(cb.focus_excess(trees, 0))
        self.assertEqual(cb.focus_excess(trees, 2), (3, ("local_x", "t")))   # the least recently active tree
        self.assertEqual(cb.focus_excess([kid, _w("local_z", NOW)], 1), (2, ("local_root", "Website")))

    def test_fresh_times_and_header_counts(self):
        need = _w("local_n", NOW - 2 * MIN)
        review = _w("local_r", NOW - 40 * MIN, cb.KIND_REVIEW)
        read = cb.Waiting("local_x", "t", None, cb.KIND_REVIEW, NOW - 5 * MIN, None, read=True)
        old = _w("local_o", NOW - 9 * 60 * MIN)
        due = cb.Waiting("local_d", "t", None, cb.KIND_DUE, NOW - 10 * 1000, "Totals")
        busy = cb.Waiting("local_b", "t", None, cb.KIND_WORKING, NOW - MIN, None)
        rows = {r.desktop_id: r for r in cb.panel_rows([need, review, read, old, due, busy], NOW)[0]}
        self.assertEqual({k: (r.age, r.fresh) for k, r in rows.items()},
                         {"local_n": ("2 min", "fresh"), "local_r": ("40 min", "recent"),
                          "local_x": ("5 min", "recent"),                    # read: nothing new for you
                          "local_o": ("9h", "old"), "local_d": ("now", "fresh"), "local_b": ("1 min", "recent")})
        self.assertEqual(cb.head_counts([need, need, review, read, due, busy]),
                         [(2, "need you", cb.KIND_NEEDS_YOU), (1, "to review", cb.KIND_REVIEW),
                          (1, "back", cb.KIND_DUE), (1, "working", cb.KIND_WORKING)])
        self.assertEqual(cb.head_counts([need]), [(1, "needs you", cb.KIND_NEEDS_YOU)])
        self.assertEqual(cb.head_counts([]), [])

    def test_version_line(self):
        clock = time.strftime("%H:%M", time.localtime(NOW / 1000))
        v = cb.VERSION
        self.assertEqual(cb.version_text(""), f"Claude Buddy {v}")              # before the first check
        self.assertEqual(cb.version_text(f"up to date ({v}, GitHub v{v})", NOW),
                         f"Claude Buddy {v} · up to date (checked {clock})")
        self.assertEqual(cb.version_text("updated 1.12.0 -> 1.12.1 (GitHub)", NOW), f"Claude Buddy {v} · updated")
        self.assertEqual(cb.version_text("GitHub not reached: could not resolve host", NOW),
                         f"Claude Buddy {v} · update check: GitHub not reached: could not resolve host")
        self.assertTrue(cb.version_text("x" * 100).endswith("x…"))

    def test_a_review_you_opened_is_read(self):
        d = _session(lastActivityAt=NOW - 10 * MIN, lastFocusedAt=NOW - 5 * MIN,     # opened after it finished
                     postTurnSummary={"status_category": "review_ready", "needs_action": "Check the plan",
                                      "summarizes_uuid": "u1"}, lastAssistantUuid="u1")
        w = cb.parse_session(d).waiting
        self.assertEqual((w.kind, w.read), (cb.KIND_REVIEW, True))
        unread = cb.parse_session(dict(d, lastFocusedAt=NOW - 30 * MIN)).waiting
        self.assertFalse(unread.read)
        asked = cb.parse_session(_session(lastFocusedAt=NOW - 5 * MIN)).waiting   # a question: opening is not answering
        self.assertEqual((asked.kind, asked.read), (cb.KIND_NEEDS_YOU, False))
        self.assertEqual(cb.actionable([w, unread, asked]), [unread, asked])
        self.assertEqual(cb.panel_head([w]), "Claude: nothing waiting")
        self.assertEqual(cb.panel_head([w, unread]), "Claude: 1 to review")
        row = cb.panel_rows([w], NOW)[0][0]
        self.assertEqual((row.read, row.stale, row.detail), (True, True, "Read · ✓ when you are done with it"))
        r = cb.Reminders(cb.Settings(first_after_min=1))
        self.assertEqual(r.due([w, unread], NOW + 10 * MIN), [unread])        # never popped up once read
        with tempfile.TemporaryDirectory() as tmp:
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([w, unread], NOW)
            self.assertEqual(sorted(x.read for x in cb.read_shared(tmp, "Mac", NOW)), [False, True])

    def test_refused_update_read_says_how_far_it_got(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, cb.UPDATE_FILE)
            with open(p, "wb") as f:
                f.write(b"x" * 40000)
            self.assertEqual(cb._read_point(p), " (a second read worked: 40000 of 40000 bytes)")
            real_open = open

            def refuse_after_first_chunk(path, mode="r", *a, **k):
                f = real_open(path, mode, *a, **k)
                reads = iter([f.read(16384)])
                f.read = lambda n=-1: next(reads, None) or (_ for _ in ()).throw(PermissionError(1, "Operation not permitted"))
                return f
            with mock.patch("builtins.open", refuse_after_first_chunk):
                self.assertEqual(cb._read_point(p), " (read stops at 16384 of 40000 bytes)")
            self.assertEqual(cb._read_point(os.path.join(tmp, "missing.json")), "")


class ComputerColorTest(unittest.TestCase):
    def test_each_computer_has_its_colour(self):
        self.assertEqual((cb.computer_color("Cloud PC"), cb.computer_color("Mac")), ("#34d399", "#c084fc"))
        self.assertEqual(cb.computer_color("Mac", "#123abc"), "#123abc")
        self.assertEqual(cb.computer_color("Mac", "red"), "#c084fc")                  # not #rrggbb: ignored
        other = cb.computer_color("DESKTOP-7")
        self.assertIn(other, cb.OTHER_COLORS)
        self.assertEqual(cb.computer_color("DESKTOP-7"), other)                      # the same every time
        self.assertTrue(set(cb.OTHER_COLORS).isdisjoint(cbq.DOT_COLOURS.values()) if cbq else True)

    def test_rows_name_their_computer_when_sync_is_on(self):
        local = _w("local_a", NOW - 5 * MIN)
        remote = cb.Waiting("local_b", "x", None, cb.KIND_REVIEW, NOW - 9 * MIN, None, "Mac")
        rows, _ = cb.panel_rows([local, remote], NOW, here="Cloud PC", colors={"Mac": "#111111"})
        self.assertEqual([(r.computer, r.color, r.detail) for r in rows],
                         [("Cloud PC", "#34d399", "Waiting for your answer"),
                          ("Mac", "#111111", "Ready for your review")])
        rows, _ = cb.panel_rows([local], NOW)                                         # one computer: no tag
        self.assertEqual((rows[0].computer, rows[0].color), (None, None))

    def test_colour_travels_in_the_shared_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cb.StatusShare(tmp, "Sams-MacBook", "Mac", color="#ff00aa").publish([], NOW)
            cb.StatusShare(tmp, "DESKTOP-7", "DESKTOP-7").publish([], NOW)
            self.assertEqual(cb.shared_colors(tmp, "CPC-X"),
                             {"Mac": "#ff00aa", "DESKTOP-7": cb.computer_color("DESKTOP-7")})


class AutoUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb_upd_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sync = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        self.new = os.path.join(self.tmp, "new")
        self.old = os.path.join(self.tmp, "old")
        for d, tag in ((self.new, "new"), (self.old, "old")):
            os.makedirs(d)
            for name in cb.APP_FILES:
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(f"VERSION_OF_{name.split('.')[0].upper()} = {tag!r}\n")

    def test_versions(self):
        self.assertLess(cb.version_tuple("1.2.0"), cb.version_tuple("1.10.0"))
        self.assertEqual((cb.version_tuple("x"), cb.version_tuple(None)), ((), ()))

    def _bundle_path(self):
        return os.path.join(self.sync, cb.UPDATE_FILE)

    def test_publish_then_take_the_newer_version(self):
        self.assertTrue(cb.publish_app(self.new, self.sync, version="9.0.0"))
        self.assertEqual(os.listdir(self.sync), [cb.UPDATE_FILE])                   # one file, top level
        self.assertEqual(cb.published_manifest(self.sync)["version"], "9.0.0")
        self.assertIsNone(cb.pending_update(self.sync, version="9.0.0"))           # not newer
        bundle = cb.pending_update(self.sync, version="1.3.0")
        self.assertIsNotNone(bundle)
        self.assertEqual(cb.apply_update(bundle, self.old), "")                    # "": done
        for name in cb.APP_FILES:                                                   # byte for byte
            with open(os.path.join(self.old, name), "rb") as a, open(os.path.join(self.new, name), "rb") as b:
                self.assertEqual(a.read(), b.read())
        with open(os.path.join(self.old, "previous", "claude_buddy.py"), encoding="utf-8") as f:
            self.assertIn("'old'", f.read())                                        # kept for a rollback
        self.assertFalse(any(n.endswith(".new") for n in os.listdir(self.old)))
        not_a_dir = os.path.join(self.tmp, "a-file")
        with open(not_a_dir, "w", encoding="utf-8") as f:
            f.write("x")
        self.assertTrue(cb.apply_update(bundle, not_a_dir).startswith("previous/: "))     # says why

    def test_never_takes_a_damaged_or_broken_version(self):
        cb.publish_app(self.new, self.sync, version="9.0.0")
        with open(self._bundle_path(), encoding="utf-8") as f:
            raw = json.load(f)
        raw["files"]["claude_buddy_qt.py"]["text"] += "# changed\n"
        with open(self._bundle_path(), "w", encoding="utf-8") as f:
            json.dump(raw, f)
        self.assertEqual(cb.check_update(self.sync, version="1.3.0"),               # checksum differs
                         (None, "9.0.0 refused: claude_buddy_qt.py damaged (checksum)"))
        with open(os.path.join(self.new, "claude_buddy_qt.py"), "w", encoding="utf-8") as f:
            f.write("def broken(:\n")
        cb.publish_app(self.new, self.sync, version="9.0.0")
        self.assertEqual(cb.check_update(self.sync, version="1.3.0"),
                         (None, "9.0.0 refused: claude_buddy_qt.py is not valid Python"))
        self.assertEqual(cb.check_update(self.sync, version="9.0.0")[1], "up to date (9.0.0, sync folder 9.0.0)")
        with open(self._bundle_path(), "w", encoding="utf-8") as f:
            f.write('{"kind": "claude-buddy-update", "vers')                       # still syncing
        self.assertEqual(cb.check_update(self.sync)[1], f"{cb.UPDATE_FILE} not complete yet")
        with open(self._bundle_path(), "w", encoding="utf-8") as f:
            json.dump({"kind": "other"}, f)
        self.assertEqual(cb.check_update(self.sync)[1], f"{cb.UPDATE_FILE} malformed")
        os.remove(self._bundle_path())
        self.assertIsNone(cb.published_manifest(self.sync))
        self.assertEqual(cb.check_update(self.sync), (None, "no version in the sync folder yet"))

    def test_update_step(self):
        import claude_buddy_tray as cbt
        st = cb.Settings(sync_dir=self.sync)
        legacy = os.path.join(self.sync, cb.UPDATE_DIR)                             # what 1.3.x left there
        os.makedirs(legacy)
        with open(os.path.join(legacy, "manifest.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(cbt.update_step(cb.Settings(), self.old), (None, "no sync folder, no update_repo"))
        self.assertEqual(cbt.update_step(st, self.new), ("published", f"published {cb.VERSION}"))  # empty: ours
        self.assertFalse(os.path.exists(legacy))                                    # the old app folder goes
        self.assertEqual(cbt.update_step(st, self.new),
                         (None, f"up to date ({cb.VERSION}, sync folder {cb.VERSION})"))
        cb.publish_app(self.new, self.sync, version="9.0.0")
        with mock.patch.object(cb, "data_dir", return_value=self.tmp):              # the update log goes here
            self.assertEqual(cbt.update_step(st, self.old), ("updated", f"updated {cb.VERSION} -> 9.0.0"))
        with open(os.path.join(self.tmp, cb.UPDATE_LOG), encoding="utf-8") as f:
            self.assertIn(f"updated {cb.VERSION} -> 9.0.0", f.read())
        self.assertEqual(cbt.update_step(cb.Settings(sync_dir=self.sync, auto_update=False), self.old),
                         (None, "auto-update off"))
        with open(os.path.join(self.sync, cb.UPDATE_FILE), "w", encoding="utf-8") as f:
            f.write('{"kind": "claude-')                                           # mid-sync: never overwritten
        self.assertEqual(cbt.update_step(st, self.new), (None, f"{cb.UPDATE_FILE} not complete yet"))
        os.remove(os.path.join(self.sync, cb.UPDATE_FILE))
        self.assertEqual(cbt.update_step(st, self.new)[0], "published")             # gone: ours again

    def _fake_git(self, tags, files, *, fetch_rc=0):
        """A stand-in for git: fetch's result, the tag list, and `show <tag>:src/<name>`."""
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[3:])
            self.assertEqual(cmd[1:3], ["-C", self.repo])
            self.assertEqual((kw["env"]["GIT_TERMINAL_PROMPT"], kw["env"]["GCM_INTERACTIVE"]), ("0", "never"))
            if cmd[3] == "fetch":
                return subprocess.CompletedProcess(cmd, fetch_rc, b"", b"fatal: could not read Username\n")
            if cmd[3] == "tag":
                return subprocess.CompletedProcess(cmd, 0, "\n".join(tags).encode(), b"")
            name = cmd[4].split(":src/")[1]
            return subprocess.CompletedProcess(cmd, 0 if name in files else 128, files.get(name, b""), b"")
        return run, calls

    def test_github_release_tags(self):
        self.repo = os.path.join(self.tmp, "clone")
        self.assertEqual(cb.check_github(self.repo), (None, f"no git copy of the repo at {self.repo}"))
        os.makedirs(os.path.join(self.repo, ".git"))
        good = {"claude_buddy.py": b'VERSION = "1.10.0"\n', "claude_buddy_qt.py": b"X = 1\n",
                "claude_buddy_tray.py": b"Y = 2\n"}
        run, calls = self._fake_git(["v1.9.0", "v1.10.0", "v1.2.0", "nightly", "v2.0-beta"], good)
        b, why = cb.check_github(self.repo, version="1.9.0", run=run)
        self.assertEqual((b["version"], why), ("1.10.0", ""))                      # 1.10 > 1.9, not text order
        self.assertEqual(calls[0][:1] + calls[1][:1], ["fetch", "tag"])
        self.assertEqual(b["files"]["claude_buddy_qt.py"]["text"], "X = 1\n")
        self.assertEqual(cb.check_github(self.repo, version="1.10.0", run=run),
                         (None, "up to date (1.10.0, GitHub v1.10.0)"))
        self.assertEqual(cb.check_github(self.repo, run=self._fake_git([], good)[0]),
                         (None, "no release on GitHub yet"))
        self.assertEqual(cb.check_github(self.repo, run=self._fake_git(["v9.0.0"], good, fetch_rc=128)[0]),
                         (None, "GitHub not reached: fatal: could not read Username"))
        self.assertEqual(cb.check_github(self.repo, version="1.0.0", run=self._fake_git(["v9.0.0"], good)[0]),
                         (None, "v9.0.0 refused: its claude_buddy.py says 1.10.0"))      # tag and code disagree
        broken = dict(good, **{"claude_buddy_qt.py": b"def broken(:\n"})
        self.assertEqual(cb.check_github(self.repo, version="1.0.0", run=self._fake_git(["v1.10.0"], broken)[0]),
                         (None, "1.10.0 refused: claude_buddy_qt.py is not valid Python"))
        missing = {k: v for k, v in good.items() if k != "claude_buddy_tray.py"}
        self.assertEqual(cb.check_github(self.repo, version="1.0.0", run=self._fake_git(["v1.10.0"], missing)[0]),
                         (None, "v1.10.0 refused: src/claude_buddy_tray.py missing"))

    def test_update_step_from_github(self):
        import claude_buddy_tray as cbt
        st = cb.Settings(update_repo=os.path.join(self.tmp, "clone"), sync_dir=self.sync)
        files = {n: {"sha256": "x", "text": Path(self.new, n).read_text(encoding="utf-8")} for n in cb.APP_FILES}
        with mock.patch.object(cb, "check_github", return_value=({"version": "9.9.0", "files": files}, "")), \
                mock.patch.object(cb, "data_dir", return_value=self.tmp):
            self.assertEqual(cbt.update_step(st, self.old), ("updated", f"updated {cb.VERSION} -> 9.9.0 (GitHub)"))
        with open(os.path.join(self.old, "claude_buddy.py"), encoding="utf-8") as f:
            self.assertIn("'new'", f.read())
        with mock.patch.object(cb, "check_github", return_value=(None, "up to date (x)")):
            self.assertEqual(cbt.update_step(st, self.old), (None, "up to date (x)"))
        self.assertFalse(os.path.exists(self.sync))                                 # nothing goes through OneDrive
        self.assertEqual(cbt.update_step(replace(st, auto_update=False), self.old), (None, "auto-update off"))

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_github_release_with_real_git(self):
        origin = os.path.join(self.tmp, "origin")
        self.repo = os.path.join(self.tmp, "clone")

        def git(cwd, *args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                            "-c", "tag.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True)
        os.makedirs(os.path.join(origin, "src"))
        for n in cb.APP_FILES:
            with open(os.path.join(origin, "src", n), "w", encoding="utf-8", newline="\n") as f:
                f.write('VERSION = "9.1.0"\n' if n == "claude_buddy.py" else f"N = {n!r}\n")
        git(origin, "init", "-q")
        git(origin, "add", "-A")
        git(origin, "commit", "-q", "-m", "9.1.0")
        git(origin, "tag", "v9.1.0")
        git(self.tmp, "clone", "-q", origin, self.repo)
        with open(os.path.join(origin, "src", "claude_buddy.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write('VERSION = "9.2.0"\n')
        git(origin, "commit", "-q", "-am", "9.2.0")                                 # released after the clone
        git(origin, "tag", "v9.2.0")
        b, why = cb.check_github(self.repo, version="9.0.0")
        self.assertEqual((b["version"], why, b["files"]["claude_buddy.py"]["text"]), ("9.2.0", "", 'VERSION = "9.2.0"\n'))
        self.assertEqual(cb.check_github(self.repo, version="9.2.0")[1], "up to date (9.2.0, GitHub v9.2.0)")

    def test_status_and_problems_travel_in_the_shared_file(self):
        os.makedirs(self.sync)
        cb.StatusShare(self.sync, "Sams-MacBook", "Mac").publish(
            [], NOW, status={"update": "9.0.0 waiting: claude_buddy.py unreadable: x", "problems": ["a.json: x"]})
        (_label, _name, _version, _age, status), = cb.shared_computers(self.sync, "CPC-X", NOW)
        self.assertEqual(status, {"update": "9.0.0 waiting: claude_buddy.py unreadable: x", "problems": ["a.json: x"]})
        self.assertEqual(cb.folder_problems(self.sync, "CPC-X"), [])                # all readable here
        self.assertEqual(cb.folder_problems(os.path.join(self.tmp, "nope"), "CPC-X"), [])

    def test_relaunch(self):
        calls = []
        popen = lambda cmd, **kw: calls.append((cmd, kw))                           # noqa: E731
        self.assertTrue(cb.relaunch("s.py", platform="win32", popen=popen))
        self.assertEqual(calls[-1][0], [sys.executable, "s.py"])
        self.assertEqual(calls[-1][1]["creationflags"], 0x208)
        self.assertTrue(cb.relaunch("s.py", platform="darwin", env={}, popen=popen))
        self.assertEqual(calls[-1], ([sys.executable, "s.py"], {"start_new_session": True}))
        if hasattr(os, "getuid"):
            cb.relaunch("s.py", platform="darwin", env={"XPC_SERVICE_NAME": cb.LAUNCH_LABEL}, popen=popen)
            self.assertEqual(calls[-1][0], ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{cb.LAUNCH_LABEL}"])
            cb.relaunch("s.py", platform="darwin", env={"XPC_SERVICE_NAME": "com.example.claudebuddy"}, popen=popen)
            self.assertEqual(calls[-1][0][-1], f"gui/{os.getuid()}/com.example.claudebuddy")    # an older install's label
            cb.relaunch("s.py", platform="darwin", env={"XPC_SERVICE_NAME": "com.apple.Terminal"}, popen=popen)
            self.assertEqual(calls[-1][0], [sys.executable, "s.py"])                                # not ours: a new process


class ClaudeAppOpenTest(unittest.TestCase):
    STORE = r"C:\Program Files\WindowsApps\Claude_4.29.0.0_x64__pzs8sxrjxfjjc\app\Claude.exe"
    CLASSIC = r"C:\Users\sam\AppData\Local\AnthropicClaude\app-0.14.10\claude.exe"
    BUNDLED = r"C:\Users\sam\AppData\Local\Claude-Data\claude_pzs8sxrjxfjjc\claude-code\2.1.309\abc\claude.exe"
    CLI = r"C:\Users\sam\.local\bin\claude.exe"

    def test_windows_tells_the_app_from_claude_code(self):
        self.assertTrue(cb.claude_app_open(platform="win32", paths=[self.CLI, self.STORE]))
        self.assertTrue(cb.claude_app_open(platform="win32", paths=[self.CLASSIC]))
        self.assertFalse(cb.claude_app_open(platform="win32", paths=[self.BUNDLED, self.CLI]))
        self.assertFalse(cb.claude_app_open(platform="win32", paths=[]))

    def test_mac_asks_pgrep_and_shows_when_unsure(self):
        def run_rc(rc):
            def run(cmd, **_k):
                self.assertEqual(cmd, ["pgrep", "-x", "Claude"])
                return subprocess.CompletedProcess(cmd, rc)
            return run

        def broken(*_a, **_k):
            raise OSError("no pgrep")
        self.assertTrue(cb.claude_app_open(platform="darwin", run=run_rc(0)))
        self.assertFalse(cb.claude_app_open(platform="darwin", run=run_rc(1)))
        self.assertTrue(cb.claude_app_open(platform="darwin", run=run_rc(2)))
        self.assertTrue(cb.claude_app_open(platform="darwin", run=broken))

    def test_mac_stays_up_while_windows_app_is_open(self):
        def run_with(remote_rc):
            def run(cmd, **_k):
                if cmd[:2] == ["pgrep", "-x"]:
                    return subprocess.CompletedProcess(cmd, 1)              # Claude closed on this Mac
                self.assertEqual(cmd, ["pgrep", "-f", cb.REMOTE_APP_PATTERN])
                return subprocess.CompletedProcess(cmd, remote_rc)
            return run
        self.assertTrue(cb.claude_app_open(platform="darwin", run=run_with(0), with_remote=True))
        self.assertFalse(cb.claude_app_open(platform="darwin", run=run_with(1), with_remote=True))
        self.assertFalse(cb.claude_app_open(platform="darwin", run=run_with(0)))  # only when asked
        self.assertTrue(re.search(cb.REMOTE_APP_PATTERN, "/Applications/Windows App.app/Contents/MacOS/Windows App"))
        self.assertTrue(re.search(cb.REMOTE_APP_PATTERN,
                                  "/Applications/Microsoft Remote Desktop.app/Contents/MacOS/Microsoft Remote Desktop"))
        self.assertEqual((cb.Settings().awake_with_remote, cb.Settings().update_repo), (cb.MAC, ""))

    @unittest.skipUnless(os.name == "nt", "Windows process list")
    def test_windows_process_list_reads(self):
        paths = cb._windows_claude_paths()
        self.assertIsInstance(paths, list)
        self.assertTrue(all(p.lower().endswith("claude.exe") for p in paths))


class SnoozeTest(unittest.TestCase):
    def test_one_chat_for_a_while_on_its_turn(self):
        a = cb.Waiting("local_a", "Invoice export", None, cb.KIND_NEEDS_YOU, NOW, None, None, "u1")
        b = cb.Waiting("local_b", "Price list", None, cb.KIND_REVIEW, NOW, None, None, "u2")
        mac = cb._done_state(None)
        cb.set_snooze(mac, a, NOW + 30 * MIN, NOW)
        snoozes = cb.effective_snoozes([mac])
        self.assertEqual(cb.split_snoozed([a, b], snoozes, NOW + 29 * MIN), ([b], [a]))
        self.assertEqual(cb.split_snoozed([a, b], snoozes, NOW + 30 * MIN), ([a, b], []))     # time is up
        answered = replace(a, kind=cb.KIND_WORKING, since_ms=NOW + 5 * MIN, turn=None)
        self.assertEqual(cb.split_snoozed([answered], snoozes, NOW + 6 * MIN), ([answered], []))
        new_turn = replace(a, since_ms=NOW + 9 * MIN, turn="u9")                  # Claude wrote again
        self.assertEqual(cb.split_snoozed([new_turn], snoozes, NOW + 10 * MIN), ([new_turn], []))
        self.assertIsNone(cb.snooze_of(new_turn, snoozes))
        opened = replace(a, read=True)                                            # opened, not answered
        self.assertEqual(cb.split_snoozed([opened], snoozes, NOW + 10 * MIN), ([], [opened]))
        self.assertTrue(cb.snooze_text(a, snoozes).startswith("back at "))
        self.assertEqual(cb.snooze_text(b, snoozes), "")
        saved = cb._done_state(json.loads(json.dumps(mac)))                      # a restart keeps it
        self.assertEqual(saved["snooze"], mac["snooze"])
        self.assertEqual(cb._done_state({"snooze": {"local_x": {"since": "x"}, 5: {}}})["snooze"], {})
        pc = cb._done_state(None)                                                # the other computer
        self.assertEqual(cb.split_snoozed([a], cb.effective_snoozes([pc, mac]), NOW + MIN), ([], [a]))
        cb.set_snooze(pc, a, NOW + 2 * MIN, NOW + 2 * MIN, back=True)             # brought back there
        both = cb.effective_snoozes([mac, pc])
        self.assertEqual(cb.split_snoozed([a], both, NOW + 3 * MIN), ([a], []))
        self.assertIsNone(cb.snooze_of(a, both))                                 # and no pop-up for it
        cb.set_snooze(mac, b, NOW + 60 * MIN, NOW + 25 * 60 * MIN)                # a day later: old marks go
        self.assertEqual(sorted(mac["snooze"]), ["local_b"])


class DoneTest(unittest.TestCase):
    def test_done_until_the_chat_ends_a_new_turn(self):
        d = _session()
        w = cb.parse_session(d).waiting
        self.assertEqual(w.turn, d["lastAssistantUuid"])
        self.assertEqual(cb.parse_session(_session(interruptedAwaitingPerson={}, lastAssistantUuid="u9"))
                         .waiting.turn, "u9")
        other = _w("local_b")
        state = cb.load_done(os.path.join(tempfile.gettempdir(), "no-such-dir", "done.json"))
        self.assertEqual(state, {"marks": {}, "cleared_ms": 0, "later": {}, "undone": {}, "snooze": {}})
        cb.mark_done(state, w, NOW, keep_ms=WEEK)
        done = cb.effective_done([state])
        self.assertEqual(cb.split_done([w, other], done), ([other], [w]))
        same_turn_later = cb.Waiting(w.desktop_id, "t", None, w.kind, NOW, None, None, w.turn)
        self.assertTrue(cb.is_done(same_turn_later, done))       # activity moved, no new answer
        new_turn = cb.Waiting(w.desktop_id, "t", None, w.kind, NOW, None, None, "u-new")
        self.assertFalse(cb.is_done(new_turn, done))             # Claude wrote something new: back
        state["marks"][w.desktop_id]["turn"] = None              # a computer that shares no turn id
        self.assertTrue(cb.is_done(_turn(w.since_ms, None, w.desktop_id), cb.effective_done([state])))
        self.assertFalse(cb.is_done(_turn(w.since_ms + 1, None, w.desktop_id), cb.effective_done([state])))

    def test_bring_back_on_any_computer(self):
        w = _turn(NOW - 10 * MIN, "u1", "local_pc")
        pc, mac = cb.load_done("/nonexistent/done.json"), cb.load_done("/nonexistent/done.json")
        cb.mark_done(pc, w, NOW, keep_ms=WEEK)
        self.assertTrue(cb.is_done(w, cb.effective_done([mac, pc])))     # the Mac hides it too
        cb.clear_done(mac, NOW + MIN)                                     # "bring back" on the Mac
        self.assertFalse(cb.is_done(w, cb.effective_done([mac, pc])))
        self.assertFalse(cb.is_done(w, cb.effective_done([pc, mac])))     # and on the Cloud PC
        cb.mark_done(pc, w, NOW + 2 * MIN, keep_ms=WEEK)                  # marked done again later
        self.assertTrue(cb.is_done(w, cb.effective_done([pc, mac])))

    def test_done_file_and_old_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "data", cb.DONE_FILE)
            st = cb.load_done(p)
            cb.mark_done(st, _turn(NOW - 8 * 24 * 60 * MIN, "u0", "local_old"), NOW, keep_ms=WEEK)
            cb.mark_done(st, _turn(NOW - 5 * MIN, "u1"), NOW, keep_ms=WEEK)
            self.assertEqual(sorted(st["marks"]), ["local_a"])           # older than the list: dropped
            self.assertTrue(cb.save_done(st, p))
            self.assertEqual(cb.load_done(p), st)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"marks": {"local_x": {"since": "a", "at": 1}, "local_y": [1],
                                     "local_z": {"since": 5, "at": 6, "turn": 3}}, "cleared_ms": "x"}, f)
            self.assertEqual(cb.load_done(p), {"marks": {"local_z": {"since": 5, "turn": None, "at": 6}},
                                               "cleared_ms": 0, "later": {}, "undone": {}, "snooze": {}})

    def test_shared_turns_and_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = cb.Waiting("local_pc", "x", None, cb.KIND_NEEDS_YOU, NOW - 9 * MIN, None, turn="u1")
            marks = cb.load_done(os.path.join(tmp, "none.json"))
            cb.mark_done(marks, _turn(NOW - 20 * MIN, None, "local_mac1", "Mac"), NOW, keep_ms=WEEK)
            share = cb.StatusShare(tmp, "CPC-X", "Cloud PC")
            self.assertTrue(share.publish([w], NOW, marks))
            self.assertEqual(cb.read_shared(tmp, "Mac", NOW)[0].turn, "u1")
            self.assertEqual(cb.read_shared(tmp, "Mac", NOW + 60 * MIN), [])         # stale for the list,
            self.assertEqual(cb.read_shared_done(tmp, "Mac"), [marks])               # its marks still hold
            self.assertEqual(cb.read_shared_done(tmp, "CPC-X"), [])
            cb.clear_done(marks, NOW + MIN)
            self.assertTrue(share.publish([w], NOW + MIN, marks))                    # changed: at once
            self.assertTrue(share.publish([w], NOW + 2 * MIN))                       # no marks: {} again

    def test_conflict_copies_are_ignored_and_removed_by_their_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = cb.Waiting("local_pc", "x", None, cb.KIND_NEEDS_YOU, NOW - 9 * MIN, None)
            pc = cb.StatusShare(tmp, "CPC-X", "Cloud PC")
            pc.publish([w], NOW)
            copy = os.path.join(tmp, "CPC-X-Sam's MacBook Pro.json")       # what OneDrive names it
            shutil.copyfile(pc.path, copy)
            self.assertEqual([x.desktop_id for x in cb.read_shared(tmp, "Mac", NOW)], ["local_pc"])   # once
            self.assertTrue(os.path.exists(copy))
            pc.publish([w], NOW + 6 * MIN)                                   # the owner cleans it up
            self.assertFalse(os.path.exists(copy))
            self.assertTrue(os.path.exists(pc.path))

    def test_versions_of_the_other_computers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([], NOW)
            with open(os.path.join(tmp, "Old-Mac.json"), "w", encoding="utf-8") as f:   # before 1.1.0
                json.dump({"machine": "Old-Mac", "label": "Mac", "updated_ms": NOW - 20 * MIN, "waiting": []}, f)
            self.assertEqual(cb.shared_computers(tmp, "Laptop", NOW + MIN),
                             [("Cloud PC", "CPC-X", cb.VERSION, MIN, {}), ("Mac", "Old-Mac", None, 21 * MIN, {})])
            self.assertEqual([c[1] for c in cb.shared_computers(tmp, "CPC-X", NOW)], ["Old-Mac"])


def _call(i, name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}


def _result(i, error=None):
    r = {"type": "tool_result", "tool_use_id": i}
    if error is not None:
        r.update(is_error=True, content=error)
    return {"type": "user", "message": {"content": [r]}}


_DONE = {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}}
_TYPED = {"type": "user", "message": {"content": [{"type": "text", "text": "go"}]}}


def _transcript(path, lines):
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"type": "summary"}\n' + "\n".join(json.dumps(x) for x in lines) + "\n")


class AttentionTest(unittest.TestCase):
    """The question a chat asks, a chat that looks stuck, and the phone when you are away."""

    def test_the_question_and_its_answers_from_the_transcript(self):
        card = {"questions": [{"question": "Which layout?", "options": [{"label": "Tabs"}, {"label": "Groups"}]},
                              {"question": "Which colours?", "options": [{"label": "Dark"}]}]}
        box = dict(recap="x", ask="Ship it?", actions=[{"label": "Yes"}, {"action": "commit"}, {"label": " "}])
        cases = [
            ([_TYPED, _call("1", "Read"), _result("1"), _call("2", "AskUserQuestion", **card)],
             ("Which layout? (+1 more question)", ("Tabs", "Groups"))),               # a card still open
            ([_TYPED, _call("2", "AskUserQuestion", **card), _result("2"), _call("3", cb.BOX_TOOL, **box),
              _result("3"), _DONE], ("Ship it?", ("Yes", "Commit"))),                  # the box's question
            ([_TYPED, _call("3", cb.BOX_TOOL, recap="x"), _result("3"), _DONE], None),   # a box with no question
            ([_TYPED, _call("4", "ExitPlanMode", plan="# Add phone alerts\n\n1. ...")],
             ("Approve the plan: Add phone alerts", ())),
            ([_call("3", cb.BOX_TOOL, **box), _result("3"), _DONE, _TYPED, _call("5", "Read"), _result("5"), _DONE],
             None),                                                                   # an earlier turn's question
            ([_TYPED, _call("6", cb.BOX_TOOL, recap="x", ask="Why? " * 80), _result("6"), _DONE],
             (("Why? " * 80).strip()[:cb.QUESTION_MAX - 1] + "…", ())),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.jsonl")
            for lines, want in cases:
                _transcript(path, lines)
                self.assertEqual(cb.chat_question(path), want, lines)
            self.assertIsNone(cb.chat_question(os.path.join(tmp, "missing.jsonl")))

    def test_questions_are_read_for_the_chats_that_need_you(self):
        need = replace(cb.parse_session(_session(sessionId="local_a")), cli_id="cli-a")
        review = replace(cb.parse_session(_session(sessionId="local_b", postTurnSummary={
            "status_category": "review_ready", "summarizes_uuid": "u"}, lastAssistantUuid="u")), cli_id="cli-b")
        waiting = cb.waiting_list([need, review], now_ms=NOW)
        reads, written = [], [NOW - MIN]

        def ask(cache):
            return {w.desktop_id: w for w in cb.with_questions(
                waiting, [need, review], find=lambda cli: "/t/" + cli, mtime=lambda path: written[0],
                read=lambda path: reads.append(path) or ("Ship it?", ["Yes", "Not now"]), cache=cache)}
        cache = {}
        got = ask(cache)
        self.assertEqual((got["local_a"].question, got["local_a"].choices, got["local_b"].question, reads),
                         ("Ship it?", ("Yes", "Not now"), None, ["/t/cli-a"]))   # a review asks nothing
        ask(cache)
        self.assertEqual(len(reads), 1)                                        # unchanged: not read again
        written[0] = NOW
        ask(cache)
        self.assertEqual(len(reads), 2)
        rows = {r.desktop_id: r for r in cb.panel_rows(list(got.values()), NOW)[0]}
        self.assertEqual((rows["local_a"].detail, rows["local_a"].choices), ("Ship it?", ("Yes", "Not now")))
        self.assertEqual(rows["local_b"].choices, ())
        head, body = cb.toast_text([got["local_a"]], NOW)
        self.assertIn("Ship it?\nYes · Not now", body)
        cb.with_questions([], [need], cache=cache)
        self.assertEqual(cache, {})                                            # no longer waiting: forgotten
        with tempfile.TemporaryDirectory() as tmp:                             # the other computers see it too
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([got["local_a"]], NOW)
            there = cb.read_shared(tmp, "Mac", NOW)[0]
            self.assertEqual((there.question, there.choices), ("Ship it?", ("Yes", "Not now")))
            cb.StatusShare(tmp, "CPC-X", "Cloud PC", titles=False).publish([got["local_a"]], NOW + 1)
            there = cb.read_shared(tmp, "Mac", NOW)[0]
            self.assertEqual((there.question, there.choices), (None, ()))       # titles kept here: questions too

    def test_the_same_error_again_and_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.jsonl")
            for lines, want in [
                ([_TYPED] + [x for i in range(4) for x in (_call(str(i), "Bash"), _result(str(i), f"exit {i}: no"))], 4),
                ([_TYPED, _call("1", "Bash"), _result("1", "no such file"), _call("2", "Bash"),
                  _result("2", "permission denied")], 1),                     # another error: one in a row
                ([_TYPED, _call("1", "Bash"), _result("1", "no"), _call("2", "Bash"), _result("2")], 0),
                ([_call("1", "Bash"), _result("1", "no"), _TYPED, _call("2", "Bash"), _result("2", "no")], 1),
            ]:
                _transcript(path, lines)
                self.assertEqual(cb.same_errors(path), want, lines)
            self.assertEqual(cb.same_errors(os.path.join(tmp, "missing.jsonl")), 0)

    def test_a_chat_that_looks_stuck(self):
        run = replace(_meta("local_r", ended=False, start=NOW - 3 * 24 * 60 * MIN, end=NOW - 3 * 24 * 60 * MIN),
                      cli_id="cli-r")                                         # the session file: written days ago

        def check(kind, quiet_min, errs=0, stuck=20):                         # its transcript: quiet_min ago
            metas = cb.with_transcripts([run], NOW, find=lambda cli: "/t/" + cli, read=lambda path: kind,
                                        mtime=lambda path: NOW - quiet_min * MIN, errors=lambda path: errs,
                                        stuck_ms=stuck * MIN, looks={}, old_ms=30 * 24 * 60 * MIN)
            return metas[0]
        got = check("think", 25)
        self.assertEqual((got.running, got.waiting.kind, got.waiting.needs_action, got.waiting.since_ms),
                         (False, cb.KIND_STUCK, cb.STUCK_QUIET, NOW - 25 * MIN))
        self.assertEqual(check("build", 25).waiting.needs_action, cb.STUCK_COMMAND)
        self.assertTrue(check("think", 10).running)                           # not long enough
        self.assertTrue(check("agents", 25).running)                          # a helper may take long
        self.assertEqual(check("agents", 150).waiting.kind, cb.KIND_STUCK)    # ... not this long
        self.assertTrue(check("think", 2 * 24 * 60).running)                  # an old turn left hanging
        self.assertEqual(check("build", 1, errs=3).waiting.needs_action, cb.STUCK_REPEAT.format(3))
        self.assertTrue(check("build", 1, errs=2).running)
        self.assertTrue(check("think", 25, stuck=0).running)                  # 0: never
        w = check("think", 25).waiting
        self.assertEqual(cb.head_counts([w, _w("local_b")]),
                         [(1, "needs you", cb.KIND_NEEDS_YOU), (1, "looks stuck", cb.KIND_STUCK)])
        self.assertEqual((cb.actionable([w]), cb.toast_text([w], NOW)[0]), ([w], "A Claude chat looks stuck"))
        self.assertIn("1 looks stuck", cb.panel_head([w]))
        with tempfile.TemporaryDirectory() as tmp:                           # the other computers see it too
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([w], NOW)
            self.assertEqual([x.kind for x in cb.read_shared(tmp, "Mac", NOW)], [cb.KIND_STUCK])

    def test_away_from_every_computer(self):
        after = 10 * MIN
        self.assertFalse(cb.away(None, [], after))                             # cannot tell: never away
        self.assertFalse(cb.away(5 * MIN, [], after))
        self.assertTrue(cb.away(11 * MIN, [], after))
        self.assertFalse(cb.away(11 * MIN, [(NOW, NOW - 2 * MIN)], after))      # busy on the other one
        self.assertTrue(cb.away(11 * MIN, [(NOW, NOW - 12 * MIN)], after))
        self.assertIsInstance(cb.idle_ms(), (int, type(None)))
        self.assertIsNone(cb.idle_ms("linux"))
        with tempfile.TemporaryDirectory() as tmp:
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([], NOW, input_ms=NOW - 3 * MIN)
            self.assertEqual(cb.remote_inputs(tmp, "Mac", NOW + MIN), [(NOW, NOW - 3 * MIN)])
            self.assertEqual(cb.remote_inputs(tmp, "Mac", NOW + 20 * MIN), [])  # off: its file is old
            self.assertEqual(cb.remote_inputs(tmp, "CPC-X", NOW), [])           # not its own
            cb.StatusShare(tmp, "CPC-X", "Cloud PC").publish([], NOW + 2 * MIN)   # cannot tell
            self.assertEqual(cb.remote_inputs(tmp, "Mac", NOW + 3 * MIN), [])

    def test_the_phone_hears_once_while_you_are_away(self):
        alerts, kw = cb.PhoneAlerts(), dict(after_ms=10 * MIN, max_age_ms=12 * 60 * MIN)
        old, new = _w("local_a", since=NOW - 15 * MIN), _w("local_b", since=NOW - 5 * MIN)
        there = replace(_w("local_c", since=NOW - 30 * MIN), source="Cloud PC")
        read = replace(_w("local_d", since=NOW - 30 * MIN, kind=cb.KIND_REVIEW), read=True)
        ancient = _w("local_e", since=NOW - 13 * 60 * MIN)
        chats = [old, new, there, read, ancient]
        self.assertEqual(alerts.due(chats, NOW, is_away=False, **kw), [])
        self.assertEqual(alerts.due(chats, NOW, is_away=True, **kw), [old])     # waited long enough, here
        self.assertEqual(alerts.due(chats, NOW, is_away=True, **kw), [])        # once
        self.assertEqual(alerts.due(chats, NOW + 6 * MIN, is_away=True, **kw), [new])
        again = replace(old, since_ms=NOW)                                      # answered, waits again
        self.assertEqual(alerts.due([again], NOW + 11 * MIN, is_away=True, **kw), [again])
        title, body = cb.phone_text([old, new], "Mac", NOW, titles=False)
        self.assertEqual((title, body), ("Claude: 2 chats need you on the Mac", "Open Claude when you are back."))
        q = replace(old, title="Contoso - Price list", question="Ship it?")
        self.assertEqual(cb.phone_text([q], "Mac", NOW, titles=True),
                         ("Claude: 1 chat needs you on the Mac", "• Contoso - Price list · needs your answer · 15 min\n"
                                                                 "   Ship it?"))
        teams = "https://prod-12.westus.logic.azure.com:443/workflows/abc/triggers/manual/paths/invoke?sig=x"
        self.assertEqual([cb.phone_titles(u) for u in (teams, "https://ntfy.sh/my-topic", "")], [True, False, False])
        data, headers = cb.phone_request(teams, "Claude: 1 chat needs you", "• A\n   B")
        card = json.loads(data)["attachments"][0]
        self.assertEqual((card["contentType"], [b["text"] for b in card["content"]["body"]]),
                         ("application/vnd.microsoft.card.adaptive", ["Claude: 1 chat needs you", "• A", "   B"]))
        data, headers = cb.phone_request("https://ntfy.sh/t", "Claude: on the Mac…", "Open Claude")
        self.assertEqual((data, headers["Title"]), (b"Open Claude", "Claude: on the Mac?"))   # a header: latin-1

        class Answer:
            def __init__(self, status):
                self.status = status

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        sent = []
        self.assertEqual(cb.send_phone("https://ntfy.sh/t", "T", "B", urlopen=lambda r, timeout: sent.append(r)
                                       or Answer(200)), "")
        self.assertEqual((sent[0].get_method(), sent[0].data), ("POST", b"B"))
        self.assertEqual(cb.send_phone("https://x/t", "T", "B", urlopen=lambda r, timeout: Answer(500)),
                         "The address answered 500")

        def refuse(r, timeout):
            raise cb.urllib.error.URLError("no route")
        self.assertEqual(cb.send_phone("https://x/t", "T", "B", urlopen=refuse), "Could not reach the address")
        self.assertEqual(cb.send_phone("ntfy.sh/t", "T", "B"), "Not a web address (https://…)")

    def test_the_widget_status(self):
        need = replace(_w("local_a", since=NOW - 20 * MIN), title="Contoso - Invoice export", question="Which format?")
        stuck = _w("local_b", since=NOW - 30 * MIN, kind=cb.KIND_STUCK)
        review = replace(_w("local_c", since=NOW - 90 * MIN, kind=cb.KIND_REVIEW), source="Cloud PC")
        busy = _w("local_d", since=NOW - MIN, kind=cb.KIND_WORKING)
        got = cb.widget_status([need, stuck, review, busy], NOW, "Mac", titles=False)
        self.assertEqual(got["counts"], {cb.KIND_NEEDS_YOU: 1, cb.KIND_STUCK: 1, cb.KIND_REVIEW: 1, cb.KIND_WORKING: 1})
        self.assertEqual([(c["kind"], c["computer"], c["title"]) for c in got["chats"]],
                         [(cb.KIND_STUCK, "Mac", None), (cb.KIND_NEEDS_YOU, "Mac", None),
                          (cb.KIND_REVIEW, "Cloud PC", None)])                  # urgent first, oldest first
        self.assertEqual((got["oldest_ms"], got["claude_open"], got["computer"]), (NOW - 90 * MIN, True, "Mac"))
        self.assertNotIn("local_", json.dumps(got))                            # no id: nothing to open from there
        self.assertNotIn("Contoso", json.dumps(got))                           # counts only, by default
        got = cb.widget_status([need], NOW, "Mac", titles=True)
        self.assertEqual((got["chats"][0]["title"], got["chats"][0]["question"]),
                         ("Contoso - Invoice export", "Which format?"))
        self.assertEqual(cb.widget_status([], NOW, "Mac", titles=False, claude_open=False)["claude_open"], False)

    def test_the_widget_files(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIsNone(cb.widget_folder("", home=home))                # no Scriptable yet
            self.assertIsNone(cb.widget_folder(os.path.join(home, "nope")))
            mac = cb.widget_dirs(home)[0]
            os.makedirs(mac)
            self.assertEqual(cb.widget_folder("", home=home), mac)              # the app made its folder
            self.assertEqual(cb.widget_folder(home), home)
            files = cb.WidgetFile()
            status = cb.widget_status([_w()], NOW, "Mac", titles=False)
            self.assertTrue(files.write(mac, status, NOW))
            with open(os.path.join(mac, cb.WIDGET_SCRIPT), encoding="utf-8") as f:
                self.assertEqual(f.read(), cb.WIDGET_JS)
            with open(os.path.join(mac, cb.WIDGET_STATUS), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["counts"], {cb.KIND_NEEDS_YOU: 1})
            self.assertFalse(files.write(mac, dict(status, updated_ms=NOW + MIN), NOW + MIN))   # unchanged
            self.assertTrue(files.write(mac, dict(status, updated_ms=NOW + 6 * MIN), NOW + 6 * MIN))   # heartbeat
            with open(os.path.join(mac, cb.WIDGET_SCRIPT), "w", encoding="utf-8") as f:
                f.write("// edited")
            self.assertTrue(files.write(mac, dict(status, paused=True), NOW + 7 * MIN))
            with open(os.path.join(mac, cb.WIDGET_SCRIPT), encoding="utf-8") as f:
                self.assertEqual(f.read(), cb.WIDGET_JS)                       # put back as it should be
        self.assertFalse(cb.WidgetFile().write(os.path.join(home, "gone"), status, NOW))   # never raises

    @unittest.skipIf(shutil.which("node") is None, "needs Node.js")
    def test_the_widget_script_draws(self):
        harness = r"""
const out = []
const text = (t) => { out.push(t); return {} }
globalThis.FileManager = { iCloud: () => ({ joinPath: (a, b) => a + "/" + b, documentsDirectory: () => "/d",
  fileExists: () => process.argv[3] !== "none", downloadFileFromiCloud: async () => {},
  readString: () => process.argv[3] }) }
globalThis.Color = class { static dynamic(a, b) { return b } }
globalThis.Font = { semiboldSystemFont: () => 0, systemFont: () => 0, boldSystemFont: () => 0 }
globalThis.ListWidget = class { setPadding() {} addText(t) { return text(t) } addSpacer() {}
  addStack() { return { centerAlignContent() {}, addText: (t) => text(t), addSpacer() {} } }
  async presentMedium() {} }
globalThis.config = { widgetFamily: process.argv[2], runsInWidget: true }
globalThis.Script = { setWidget: () => out.push("[widget]"), complete: () => {} }
const src = require("fs").readFileSync(process.argv[4], "utf8")
;(async () => { await (async () => {}).constructor(src)(); console.log(JSON.stringify(out)) })()
"""
        status = cb.widget_status([replace(_w(since=NOW - 20 * MIN), title="Contoso - Invoice export"),
                                   _w("local_b", kind=cb.KIND_STUCK)], int(time.time() * 1000), "Mac", titles=True)
        with tempfile.TemporaryDirectory() as tmp:
            js, h = os.path.join(tmp, "w.js"), os.path.join(tmp, "h.js")
            with open(js, "w", encoding="utf-8") as f:
                f.write(cb.WIDGET_JS)
            with open(h, "w", encoding="utf-8") as f:
                f.write(harness)

            def draw(family, data):
                p = subprocess.run(["node", h, family, data, js], capture_output=True, encoding="utf-8", timeout=60)
                self.assertEqual(p.returncode, 0, p.stderr)
                return json.loads(p.stdout)
            self.assertEqual(draw("medium", "none")[:2], ["CLAUDE", "Waiting for Claude Buddy on your computer"])
            got = draw("medium", json.dumps(status))
            self.assertEqual(got[1:3], ["1 needs you", "1 looks stuck"])
            self.assertIn("Contoso - Invoice export", got)
            self.assertEqual(got[-1], "[widget]")
            self.assertNotIn("Contoso - Invoice export", draw("small", json.dumps(status)))   # small: counts

    def test_phone_and_stuck_settings(self):
        self.assertEqual(cb.setting_value("phone_url", " https://x.test/a%20b%PATH%/~ "), "https://x.test/a%20b%PATH%/~")
        self.assertEqual((cb.setting_value("stuck_after_min", 0), cb.setting_value("show_questions", "yes")), (0.0, None))


if cbq is not None:
    class FakeTray(QObject):
        messageClicked = pyqtSignal()

        def __init__(self):
            super().__init__()
            self.shown = []
            self.last_message_tag = None

        def showMessage(self, *args):          # TrayIcon.showMessage resets the tag the same way
            self.last_message_tag = None
            self.shown.append(args[:2])

        def icon(self):
            return None


@unittest.skipIf(cbq is None, "PyQt5 not installed")
class ControllerTest(TempEnv, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.now = int(time.time() * 1000)
        d = _session(lastActivityAt=self.now - 10 * MIN, latestUserFrameAt=self.now - 12 * MIN,
                     lastFocusedAt=self.now - 30 * MIN)
        self.sid = d["sessionId"]
        path = os.path.join(self.sessions_dir, "u1", "o1", self.sid + ".json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.session, self.session_path = d, path
        self.claim = os.path.join(self.data_dir, cb.CLAIM_FILE)
        for name, value in (("claude_in_front", False), ("claude_app_open", True)):
            p = mock.patch.object(cb, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_the_question_in_the_list_and_the_phone_when_away(self):
        import http.server
        import threading
        cfg = os.environ["CLAUDE_CONFIG_DIR"]
        os.makedirs(os.path.join(cfg, "projects", "x"))
        _transcript(os.path.join(cfg, "projects", "x", self.session["cliSessionId"] + ".jsonl"),
                    [_TYPED, _call("1", cb.BOX_TOOL, recap="x", ask="Ship it?",
                                   actions=[{"label": "Yes"}, {"label": "Not now"}]), _result("1"), _DONE])
        got = []

        class Phone(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.headers.get("Title"), self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Phone)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        b = cbq.ClaudeBuddy(FakeTray(), integrated=False)
        self.addCleanup(b.release)
        with mock.patch.object(cb, "idle_ms", return_value=MIN):             # at your computer
            b.tick()
            self.assertEqual((b.waiting[0].question, b.waiting[0].choices), ("Ship it?", ("Yes", "Not now")))
            self.assertTrue(b.change_setting("phone_url", f"http://127.0.0.1:{server.server_port}/my-topic"))
            self.assertTrue(b.change_setting("phone_after_min", 5))
            time.sleep(0.3)
        self.assertEqual(got, [])                                             # ... nothing
        with mock.patch.object(cb, "idle_ms", return_value=30 * MIN):
            b.tick()
            for _ in range(50):
                if got:
                    break
                time.sleep(0.1)
            b.tick()
            time.sleep(0.3)
        self.assertEqual(len(got), 1, got)                                    # once, while you are away
        self.assertTrue(got[0][0].startswith("Claude: 1 chat needs you on the "), got)
        self.assertEqual(got[0][1], b"Open Claude when you are back.")       # ntfy: no title, no client
        b.change_setting("show_questions", False)
        self.assertIsNone(b.waiting[0].question)                              # off: Claude's summary only

    def test_the_widget_file_follows_the_list(self):
        folder = os.path.join(self.tmp, "Scriptable")
        os.makedirs(folder)
        b = cbq.ClaudeBuddy(FakeTray(), integrated=False)
        self.addCleanup(b.release)
        status = os.path.join(folder, cb.WIDGET_STATUS)
        b.tick()
        self.assertFalse(os.path.exists(status))                              # off by default
        b.change_setting("widget_dir", folder)
        b.change_setting("widget", True)
        with open(status, encoding="utf-8") as f:
            got = json.load(f)
        self.assertEqual((got["counts"], got["chats"][0]["title"]), ({cb.KIND_NEEDS_YOU: 1}, None))
        self.assertTrue(os.path.exists(os.path.join(folder, cb.WIDGET_SCRIPT)))
        b.change_setting("widget_titles", True)
        with open(status, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["chats"][0]["title"], "Fix the thing")
        with mock.patch.object(cb, "claude_app_open", return_value=False):   # Claude closed: the widget says so
            b.tick()
        with open(status, encoding="utf-8") as f:
            self.assertEqual((json.load(f)["claude_open"]), False)

    def test_tracker_takes_over_from_a_running_standalone(self):
        standalone = cbq.ClaudeBuddy(FakeTray(), integrated=False)
        self.assertFalse(standalone.tracker_active())
        self.assertTrue(standalone.has_lock())
        tray = FakeTray()
        tracker = cbq.ClaudeBuddy(tray, integrated=True)
        counts = []
        tracker.changed.connect(counts.append)
        tracker.tick()
        self.assertEqual(counts, [1])
        self.assertEqual(tray.shown, [])                   # the standalone still holds the lock
        gone = []
        standalone.superseded.connect(lambda: gone.append(1))
        standalone.tick()
        self.assertEqual(gone, [1])
        standalone.release()                               # what its app.quit does
        tracker.tick()
        self.assertEqual([h for h, _b in tray.shown], ["Claude is waiting on you"])
        late = cbq.ClaudeBuddy(FakeTray(), integrated=False)   # e.g. the Startup shortcut at the next login
        self.assertTrue(late.tracker_active())
        self.assertFalse(late.has_lock())
        tracker.stop()
        self.assertFalse(os.path.exists(self.claim))
        self.assertFalse(late.tracker_active())
        self.assertTrue(late.has_lock())
        late.release()

    def test_click_opens_the_chat_only_from_our_balloon(self):
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=True)
        buddy.tick()
        self.assertEqual(tray.last_message_tag, cbq.TOAST_TAG)
        with mock.patch.object(cb, "open_link") as op:
            tray.messageClicked.emit()
            op.assert_called_once_with(cb.deep_link(self.sid))
            tray.showMessage("Time Tracker", "Minimized to system tray.", None, 2000)
            tray.messageClicked.emit()
            op.assert_called_once()
        buddy.stop()

    def test_disabled_releases_everything(self):
        on = [True]
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=True, enabled=lambda: on[0])
        counts = []
        buddy.changed.connect(counts.append)
        buddy.tick()
        self.assertTrue(os.path.exists(self.claim))
        on[0] = False
        buddy.tick()
        self.assertEqual((counts, buddy.waiting, buddy.enabled()), ([1, 0], [], False))
        self.assertFalse(os.path.exists(self.claim))
        other = cbq.ClaudeBuddy(FakeTray(), integrated=False)
        self.assertTrue(other.has_lock())
        other.release()
        buddy.stop()

    def test_says_so_when_it_cannot_read_the_chats(self):
        with open(self.session_path, "w", encoding="utf-8") as f:
            f.write('{"sessionId": 42')                       # what an app update could leave
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=False)
        for _ in range(cb.READ_POLLS - 1):
            buddy.tick()
        self.assertEqual((buddy.read_problem, tray.shown), (None, []))   # maybe a file caught mid-write
        buddy.tick()
        buddy.tick()
        self.assertEqual(buddy.read_problem, cb.READ_UNREADABLE)
        self.assertEqual([h for h, _b in tray.shown], ["Claude Buddy can't read your Claude chats"])   # once
        self.assertIsNone(tray.last_message_tag)               # a click on it opens no chat
        self.assertEqual(buddy.summary(), "Can't tell which Claude chats wait on you")
        self.assertEqual(buddy.read_lines(), [(None, cb.READ_UNREADABLE)])
        with open(self.session_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        buddy.tick()
        self.assertEqual((buddy.read_problem, len(buddy.waiting)), (None, 1))
        with open(os.path.join(self.data_dir, cb.UPDATE_LOG), encoding="utf-8") as f:
            logged = [line.split(" ", 2)[2].strip() for line in f if "reading Claude's chats" in line]
        self.assertEqual(logged, [f"reading Claude's chats ({cb.VERSION}): {cb.READ_UNREADABLE}",
                                  f"reading Claude's chats ({cb.VERSION}): works again"])
        buddy.stop()

    def test_projects_tab(self):
        proj = os.path.join(self.tmp, "claude-cfg", "projects", "C--Dev-x")
        os.makedirs(proj)
        with open(os.path.join(proj, self.session["cliSessionId"] + ".jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "id": "t1",
                 "input": {"file_path": "C:\\Dev\\x\\Contoso\\notes.md"}}]}}) + "\n")
        quiet = _session(sessionId="local_quiet01", cwd="C:\\Dev\\Fabrikam", postTurnSummary=None,
                         lastActivityAt=self.now - 26 * 60 * MIN, latestUserFrameAt=self.now - 27 * 60 * MIN)
        with open(os.path.join(self.sessions_dir, "u1", "o1", "local_quiet01.json"), "w", encoding="utf-8") as f:
            json.dump(quiet, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "opened = []\n"
            "cb.open_link = lambda url, **k: opened.append(url) or True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "texts = lambda w: [l.text() for l in w.findChildren(QLabel)]\n"
            "out = {'tabs': {k: texts(t) for k, t in p.tabs.items()}, 'rows': len(p.rows)}\n"
            "out['edge'] = [p.edge == cbq.DOT_COLOURS[cb.KIND_NEEDS_YOU]]\n"
            "QTest.mouseClick(p.tabs['projects'], Qt.LeftButton)\n"
            "out['all'] = {'tab': p.tab, 'chips': list(p.chips), 'lines': {k: texts(v) for k, v in p.project_lines.items()},\n"
            "              'rows': len(p.rows)}\n"
            "out['all_chip'] = [texts(p.chips['All']), p.chips['All'].toolTip()]\n"
            "QTest.mouseClick(p.chips['Contoso'], Qt.LeftButton)\n"
            "out['contoso'] = [texts(r) for r in p.project_rows]\n"
            "QTest.mouseClick(p.project_rows[0], Qt.LeftButton)\n"
            "out['opened'] = opened\n"
            "b.tick()\n"
            "out['after_poll'] = [p.tab, p.project, len(p.project_rows)]\n"
            "QTest.mouseClick(p.chips['All'], Qt.LeftButton)\n"
            "out['back_to_all'] = sorted(p.project_lines)\n"
            "QTest.mouseClick(p.tabs['waiting'], Qt.LeftButton)\n"
            "out['waiting_again'] = [p.tab, len(p.rows), list(p.chips)]\n"
            "import dataclasses; b.waiting = [dataclasses.replace(b.waiting[0], kind=cb.KIND_REVIEW)]\n"
            "b.changed.emit(0)\n"
            "out['edge'].append(p.edge == cbq.DOT_COLOURS[cb.KIND_REVIEW])\n"
            "b.waiting = []\n"
            "b.changed.emit(0)\n"
            "out['empty_hides'] = p.isVisible()\n"
            "b.open_projects()\n"
            "out['menu_opens'] = [p.isVisible(), p.tab]\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out['menu'] = [a.text() for a in m.actions() if 'Projects' in a.text()]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {
            "tabs": {"waiting": ["Waiting 1"], "projects": ["Projects 2"], "settings": ["⚙"]}, "rows": 1,
            "edge": [True, True],
            "all": {"tab": "projects", "chips": ["All", "Contoso", "Fabrikam"], "rows": 0,
                    "lines": {"Contoso": ["Contoso", "1", "10 min", "›"], "Fabrikam": ["Fabrikam", "1 d", "›"]}},
            "all_chip": [["All", "1"], "All your projects, one line each\n1 for you"],
            "contoso": [["●", "Fix the thing", "10 min", "✓"]], "opened": [cb.deep_link(self.sid)],
            "after_poll": ["projects", "contoso", 1], "back_to_all": ["Contoso", "Fabrikam"],
            "waiting_again": ["waiting", 1, []], "empty_hides": False, "menu_opens": [True, "projects"],
            "menu": ["Projects: your chats by folder"]})

    def test_projects_done_tick(self):
        """A chat that is for you has a ✓ in the Projects tab too: answered somewhere else (Teams), one click."""
        proj = os.path.join(self.tmp, "claude-cfg", "projects", "C--Dev-x")
        os.makedirs(proj)
        with open(os.path.join(proj, self.session["cliSessionId"] + ".jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "id": "t1",
                 "input": {"file_path": "C:\\Dev\\x\\Contoso\\notes.md"}}]}}) + "\n")
        quiet = _session(sessionId="local_quiet01", cwd="C:\\Dev\\Fabrikam", postTurnSummary=None,
                         lastActivityAt=self.now - 26 * 60 * MIN, latestUserFrameAt=self.now - 27 * 60 * MIN)
        with open(os.path.join(self.sessions_dir, "u1", "o1", "local_quiet01.json"), "w", encoding="utf-8") as f:
            json.dump(quiet, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "opened = []\n"
            "cb.open_link = lambda url, **k: opened.append(url) or True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "kinds = lambda: [c.kind for pr in b.project_list() for c in pr.chats]\n"
            "QTest.mouseClick(p.tabs['projects'], Qt.LeftButton)\n"
            "QTest.mouseClick(p.chips['Contoso'], Qt.LeftButton)\n"
            "out = {'before': kinds(), 'ticks': len(p.project_done), 'tip': 'elsewhere' in p.project_done[0].toolTip() or\n"
            "       'somewhere else' in p.project_done[0].toolTip()}\n"
            "QTest.mouseClick(p.project_done[0], Qt.LeftButton)\n"
            "out['opened_by_it'] = opened\n"
            "out['after'] = [kinds(), len(b.hidden), len(cb.actionable(b.waiting))]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {"before": ["needs_you", None], "ticks": 1, "tip": True, "opened_by_it": [],
                               "after": [[None, None], 1, 0]})                    # grey now; its click opened nothing

    def test_panel_size(self):
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "pts = lambda: max(l.font().pointSizeF() for l in p.findChildren(QLabel))\n"
            "out = {'normal': [p.size_name, cbq.PANEL_W, cbq.ROW_H, p.frame.width() - 12]}\n"
            "small = pts()\n"
            "menu = {}\n"
            "orig = QMenu.exec_\n"
            "QMenu.exec_ = lambda self, *a: menu.update(items=[(a.text(), a.isChecked(), a.menu() is not None)\n"
            "                                                  for a in self.actions()]) or None\n"
            "from PyQt5.QtGui import QContextMenuEvent\n"
            "from PyQt5.QtCore import QPoint\n"
            "p.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(5, 5), p.mapToGlobal(QPoint(5, 5))))\n"
            "out['menu_has_size'] = ('Size', False, True) in menu['items']\n"
            "p.set_size('large')\n"
            "out['large'] = [p.size_name, cbq.PANEL_W, cbq.ROW_H, round(pts() / small, 2), cb.load_panel_state()['size']]\n"
            "p2 = cbq.ClaudePanel(b)\n"                                  # a restart: the size was remembered
            "out['restart'] = [p2.size_name, cbq.PANEL_W]\n"
            "p = p2; b.tick()\n"
            "p.set_size('nope')\n"
            "out['unknown'] = [p.size_name, cbq.PANEL_W]\n"
            "b.open_settings(); w = p.settings_form\n"
            "out['buttons'] = [btn.text() for btn in w.sizes.values()]\n"
            "w.sizes['huge'].click()\n"
            "out['huge'] = [p.size_name, cbq.PANEL_W, round(pts() / small, 2), cb.load_panel_state()['size'],\n"
            "               [k for k, btn in p.settings_form.sizes.items() if btn.isChecked()]]\n"
            "p.set_size('normal'); QTest.qWait(50)\n"                   # the old labels are deleted later
            "out['back'] = [cbq.PANEL_W, cbq.ROW_H, round(pts() / small, 2)]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["normal"][:3], ["normal", 380, 46])
        self.assertTrue(out["menu_has_size"])
        self.assertEqual(out["large"][:3] + out["large"][4:], ["large", 475, 58, "large"])   # 1.25 times 380 and 46 (57.5, rounded)
        self.assertAlmostEqual(out["large"][3], 1.25, places=1)                              # the letters grow too
        self.assertEqual(out["restart"], ["large", 475])                                      # remembered
        self.assertEqual(out["unknown"], ["normal", 380])                                     # an unknown name: normal
        self.assertEqual(out["buttons"], ["Normal", "Large", "Larger", "Huge"])
        self.assertEqual(out["huge"][0], "huge")
        self.assertEqual(out["huge"][1], 760)                                                 # twice 380, within the screen
        self.assertAlmostEqual(out["huge"][2], 2.0, places=1)
        self.assertEqual(out["huge"][3:], ["huge", ["huge"]])
        self.assertEqual(out["back"], [380, 46, 1.0])

    def test_snooze_one_chat(self):
        self.assertEqual(cbq.head_lines([], snoozed=1), ("Nothing waiting", "", "1 snoozed"))
        self.assertEqual(cbq.head_lines([_w()], True, snoozed=2)[2], "2 snoozed · reminders paused")
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def __init__(self): super().__init__(); self.shown = []\n"
            "    def showMessage(self, *a): self.shown.append(a[0])\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "sid = b.waiting[0].desktop_id\n"
            "m = QMenu(); cbq.add_chat_actions(m, b, sid)\n"
            "out = {'menu': [a.text() for a in m.actions()][:2]}\n"
            "b.snooze(sid, 30)\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out['snoozed'] = [len(b.waiting), [w.desktop_id for w in b.snoozed] == [sid],\n"
            "                  [a.text().split('  ·  ')[0] for a in m.actions() if 'nooze' in a.text() or '\u23f0' in a.text()]]\n"
            "b.stop()\n"
            "b2 = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b2.has_lock(); b2.tick()\n"
            "out['restart'] = [len(b2.waiting), len(b2.snoozed)]\n"
            "b2.wake()\n"
            "out['back'] = [len(b2.waiting), len(b2.snoozed), cb.snooze_of(b2.waiting[0], b2.snoozes)]\n"
            "b2.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {
            "menu": ["Remind me in 30 min", "Remind me in 1 h"],
            "snoozed": [0, True, ["Snoozed (1)", "\u23f0 Fix the thing", "Bring back 1 snoozed chat now"]],
            "restart": [0, 1],                                     # kept in the data folder
            "back": [1, 0, None]})                                 # brought back by hand: no pop-up for it

    def test_snap_to_the_side_pulse_and_themes(self):
        area = (0, 0, 1000, 800)
        self.assertEqual([cb.snap_side(x, 300, area, near=2) for x in (-20, 1, 100, 699, 702)],
                         ["left", "left", None, "right", "right"])
        self.assertEqual(cb.update_usual(None, 3, 10), 3.0)                   # no history yet: now is usual
        self.assertEqual(cb.update_usual(2.0, 5, 0), 2.0)
        self.assertAlmostEqual(cb.update_usual(2.0, 5, 10 ** 6), 2.0125, places=3)   # asleep: counts 2 min only
        self.assertEqual([cb.busier_than_usual(n, u) for n, u in ((3, None), (3, 1.5), (3, 2.5), (2, 0.0))],
                         [False, True, False, False])
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "out = {'pulse': [p._alert_timer.isActive(), p._pulse_at is not None, p._breathe]}\n"
            "QTest.qWait(400)\n"
            "out['glow'] = [p._glow > 0.5, p.head_dot.level == p._glow, p._busy, p._sweep]\n"
            "cbq.BUSY_MIN, p._usual, p._seen_urgent = 1, 0.0, set()\n"   # one chat, none usually: busier
            "p.refresh()\n"
            "QTest.qWait(300)\n"
            "out['busy'] = [p._busy, p._sweep is not None, p._sweeps_left]\n"
            "s = app.primaryScreen().availableGeometry()\n"
            "p.drag_start(); p.move(s.right() - p.width() + cbq.SHADOW + 10, 200); p.drag_end(True)\n"
            "out['snapped'] = [p.mode, p.anchor['side'], p.tucked, cb.load_panel_state()['mode']]\n"
            "p.drag_start(); p.move(s.left() + (s.width() - p.width()) // 2, 200); p.drag_end(True)\n"
            "out['floats'] = [p.mode, cb.load_panel_state()['mode']]\n"
            "b.open_settings(); w = p.settings_form\n"
            "out['colours'] = [btn.text() for btn in w.themes.values()]\n"
            "w.themes['light'].click()\n"
            "out['light'] = [cbq.THEME, cbq.DOT_COLOURS[cb.KIND_NEEDS_YOU], '#1f1e1d' in p.styleSheet(),\n"
            "                cb.load_panel_state()['theme'], '#1f1e1d' in w.styleSheet(),\n"
            "                [k for k, btn in w.themes.items() if btn.isChecked()]]\n"
            "p.set_theme('nope')\n"
            "out['unknown'] = [cbq.THEME, cbq.DOT_COLOURS[cb.KIND_NEEDS_YOU]]\n"
            "b.pause(60)\n"
            "p._seen_urgent, p._pulse_at = set(), None\n"
            "p.refresh()\n"
            "out['paused'] = [p._pulse_at is None, p._breathe, p._busy]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {
            "pulse": [True, True, True], "glow": [True, True, False, None],   # pulses, then breathes; no sweep
            "busy": [True, True, 2],                                   # busier than usual: the bar's light sweeps
            "snapped": ["edge", "right", False, "edge"],               # pushed against the side: tucks there
            "floats": ["floating", "floating"],                        # dragged well away: floats again
            "colours": ["Dark", "Orange", "Light", "Midnight"],
            "light": ["light", "#b7791f", True, "light", True, ["light"]], "unknown": ["claude", "#e9b44c"],
            "paused": [True, False, False]})                                  # reminders paused: no pulse

    def test_panel_shows_why_chats_may_be_missing(self):
        with open(self.session_path, "w", encoding="utf-8") as f:
            f.write("{not json")
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "out = {'first_poll': p.isVisible()}\n"
            "for _ in range(cb.READ_POLLS):\n"
            "    b.tick()\n"
            "texts = lambda w: [l.text() for l in w.findChildren(QLabel)]\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out.update(shown=p.isVisible(), waiting=len(b.waiting), lines=[texts(l) for l in p.warn_lines],\n"
            "           head='⚠' in texts(p.head), menu=m.actions()[0].text(), enabled=m.actions()[0].isEnabled(),\n"
            "           head_text=p.head_text, empty=m.actions()[2].text())\n"
            "p.toggle()\n"
            "out['folded'] = ['⚠' in texts(p.head), p.warn_lines]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {"first_poll": False, "shown": True, "waiting": 0,     # nothing waits, but it says why
                               "lines": [["⚠ " + cb.READ_UNREADABLE]], "head": True,
                               "menu": "⚠ " + cb.READ_UNREADABLE, "enabled": False,
                               "head_text": "Can't tell what waits", "empty": "No chat it can read waits on you",
                               "folded": [True, []]})

    def test_one_list_with_another_computer(self):
        shared = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        os.makedirs(shared)
        settings = os.path.join(self.data_dir, cb.SETTINGS_FILE)
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"sync_dir": shared, "list_remote": False}, f)
        with open(os.path.join(shared, "MacBook.json"), "w", encoding="utf-8") as f:
            json.dump({"machine": "MacBook", "label": "Mac", "updated_ms": self.now,
                       "waiting": [{"id": "local_mac1", "kind": cb.KIND_NEEDS_YOU, "since_ms": self.now - 10 * MIN,
                                    "title": "Mac chat", "ask": None}]}, f)
        with mock.patch.object(cb, "machine_name", return_value="CPC-TEST"):
            quiet = cbq.ClaudeBuddy(FakeTray(), integrated=False)
        quiet.tick()                                 # the Windows default: only the chats it can open
        self.assertEqual([w.desktop_id for w in quiet.waiting], [self.sid])
        quiet.release()
        self.assertFalse(cb.Settings().list_remote and os.name == "nt")
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"sync_dir": shared, "remind_remote": True, "list_remote": True}, f)
        tray = FakeTray()
        with mock.patch.object(cb, "machine_name", return_value="CPC-TEST"):
            buddy = cbq.ClaudeBuddy(tray, integrated=False)
        buddy.tick()
        self.assertEqual(sorted((w.desktop_id, w.source or "") for w in buddy.waiting),
                         sorted([("local_mac1", "Mac"), (self.sid, "")]))
        with open(os.path.join(shared, "CPC-TEST.json"), encoding="utf-8") as f:
            mine = json.load(f)
        self.assertEqual((mine["label"], [it["id"] for it in mine["waiting"]]), ("Cloud PC", [self.sid]))
        self.assertEqual([h for h, _b in tray.shown], ["2 Claude chats are waiting on you"])
        with mock.patch.object(cb, "show_remote") as show, mock.patch.object(cb, "open_link") as op:
            buddy.open("local_mac1")
            show.assert_called_once_with()
            op.assert_not_called()
            buddy.open(self.sid)
            op.assert_called_once_with(cb.deep_link(self.sid))
        with mock.patch.object(cb, "show_remote", return_value=False), mock.patch.object(cb, "open_link") as op:
            buddy.open("local_mac1")                 # Windows: no window to bring up, so say where it is
            op.assert_not_called()
            self.assertEqual(tray.shown[-1], ("This chat is on your Mac", "Mac chat\nOpen it there."))
        buddy.stop()

    def test_finished_chats_are_listed_not_counted_and_seen_on_screen(self):
        uid = str(uuid.uuid4())
        d = _session(lastActivityAt=self.now - 3 * MIN, latestUserFrameAt=self.now - 4 * MIN,
                     lastFocusedAt=self.now - 20 * MIN, lastAssistantUuid=uid,
                     postTurnSummary={"status_category": "completed", "summarizes_uuid": uid})
        path = os.path.join(self.sessions_dir, "u1", "o1", d["sessionId"] + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=False)
        counts = []
        buddy.changed.connect(counts.append)
        buddy.tick()
        self.assertEqual(sorted(w.kind for w in buddy.waiting), sorted([cb.KIND_NEEDS_YOU, cb.KIND_FINISHED]))
        self.assertEqual(counts, [1])                                   # only the one that needs you
        self.assertEqual(buddy.summary(), "1 Claude chat waiting on you")
        self.assertEqual([h for h, _b in tray.shown], ["Claude is waiting on you"])   # no pop-up for it
        with mock.patch.object(cb, "claude_in_front", return_value=True), \
                mock.patch.object(cb, "in_view", return_value=d["sessionId"]):
            buddy.tick()                                                # it is on screen: seen
        self.assertEqual([w.kind for w in buddy.waiting], [cb.KIND_NEEDS_YOU])
        buddy.tick()                                                    # and stays seen after
        self.assertEqual([w.kind for w in buddy.waiting], [cb.KIND_NEEDS_YOU])
        buddy.stop()

    def test_asleep_while_the_claude_app_is_closed(self):
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=False)
        states, counts = [], []
        buddy.awake.connect(states.append)
        buddy.changed.connect(counts.append)
        with mock.patch.object(cb, "claude_app_open", return_value=False):
            buddy.tick()
            buddy.tick()
        self.assertEqual((states, counts, buddy.waiting, tray.shown), ([False], [0], [], []))
        self.assertEqual(buddy.timer.interval(), cbq.ASLEEP_POLL_MS)       # checks often for Claude
        buddy.tick()                                                        # Claude opened
        self.assertEqual((states, [w.desktop_id for w in buddy.waiting]), ([False, True], [self.sid]))
        self.assertEqual(buddy.timer.interval(), int(buddy.settings.poll_s * 1000))
        self.assertEqual([h for h, _b in tray.shown], ["Claude is waiting on you"])
        with mock.patch.object(cb, "claude_app_open", return_value=False):
            buddy.tick()                                                    # Claude closed: all goes
        self.assertEqual((states[-1], counts[-1], buddy.waiting), (False, 0, []))
        buddy.settings.only_with_claude = False
        with mock.patch.object(cb, "claude_app_open", return_value=False):
            buddy.tick()                                                    # setting off: shown anyway
        self.assertEqual((states[-1], len(buddy.waiting)), (True, 1))
        buddy.stop()

    def _new_turn(self, minutes_ago):
        uid = str(uuid.uuid4())
        d = dict(self.session, lastActivityAt=self.now - minutes_ago * MIN,
                 latestUserFrameAt=self.now - (minutes_ago + 1) * MIN, lastAssistantUuid=uid,
                 postTurnSummary=dict(self.session["postTurnSummary"], summarizes_uuid=uid))
        with open(self.session_path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        t = time.time() + 5
        os.utime(self.session_path, (t, t))          # a new mtime for the scanner's cache

    def test_done_hides_until_a_new_turn(self):
        tray = FakeTray()
        buddy = cbq.ClaudeBuddy(tray, integrated=False)
        counts = []
        buddy.changed.connect(counts.append)
        buddy.tick()
        self.assertEqual((counts, len(tray.shown)), ([1], 1))
        buddy.mark_done(self.sid)
        self.assertEqual((counts[-1], buddy.waiting, [w.desktop_id for w in buddy.hidden]), (0, [], [self.sid]))
        buddy.release()
        tray2 = FakeTray()
        again = cbq.ClaudeBuddy(tray2, integrated=False)            # after a restart: still done
        again.tick()
        self.assertEqual((again.waiting, len(again.hidden), tray2.shown), ([], 1, []))
        self._new_turn(6)                                            # Claude wrote something new
        again.tick()
        self.assertEqual([w.desktop_id for w in again.waiting], [self.sid])
        self.assertEqual([h for h, _b in tray2.shown], ["Claude is waiting on you"])
        again.mark_done(self.sid)
        again.bring_back()
        self.assertEqual(([w.desktop_id for w in again.waiting], again.hidden), ([self.sid], []))
        again.stop()

    def test_done_on_the_other_computer(self):
        shared = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        os.makedirs(shared)
        with open(os.path.join(self.data_dir, cb.SETTINGS_FILE), "w", encoding="utf-8") as f:
            json.dump({"sync_dir": shared}, f)
        mac_marks = {"marks": {self.sid: {"since": self.now - 10 * MIN, "turn": self.session["lastAssistantUuid"],
                                          "at": self.now}}, "cleared_ms": 0}
        with open(os.path.join(shared, "MacBook.json"), "w", encoding="utf-8") as f:
            json.dump({"machine": "MacBook", "label": "Mac", "updated_ms": self.now - 60 * MIN,   # asleep
                       "waiting": [], "done": mac_marks}, f)
        tray = FakeTray()
        with mock.patch.object(cb, "machine_name", return_value="CPC-TEST"):
            buddy = cbq.ClaudeBuddy(tray, integrated=False)
        buddy.tick()
        self.assertEqual((buddy.waiting, len(buddy.hidden), tray.shown), ([], 1, []))
        with open(os.path.join(shared, "CPC-TEST.json"), encoding="utf-8") as f:
            mine = json.load(f)
        self.assertEqual([it["turn"] for it in mine["waiting"]], [self.session["lastAssistantUuid"]])
        buddy.bring_back()                                           # here: the Mac's mark goes too
        self.assertEqual([w.desktop_id for w in buddy.waiting], [self.sid])
        with open(os.path.join(shared, "CPC-TEST.json"), encoding="utf-8") as f:
            self.assertGreater(json.load(f)["done"]["cleared_ms"], 0)
        buddy.stop()

    def test_panel_in_the_top_right_corner(self):
        # a real widget needs a QApplication: run it in a child process, offscreen
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "opened = []\n"
            "cb.open_link = lambda url, **k: opened.append(url) or True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "other = cbq.ClaudeBuddy(Tray(), integrated=True)\n"
            "q = cbq.ClaudePanel(other)\n"
            "b.tick(); other.tick()\n"
            "from PyQt5.QtCore import QRect, QPoint\n"
            "vis = lambda: QRect(p.frame.mapToGlobal(QPoint(0, 0)), p.frame.size())\n"   # the list, not its shadow
            "g, s = vis(), app.primaryScreen().availableGeometry()\n"
            "out = {'shown': p.isVisible(), 'rows': len(p.rows), 'other_shown': q.isVisible(),\n"
            "       'other_waiting': len(other.waiting),\n"
            "       'top_right': s.contains(g) and s.right() - g.right() < 20 and g.top() - s.top() == cbq.PANEL_TOP}\n"
            "QTest.mouseClick(p.rows[0], Qt.LeftButton)\n"
            "out['opened'] = opened\n"
            "def box():\n"
            "    app.processEvents()\n"
            "    g = vis()\n"
            "    return [g.width(), g.height(), s.right() - g.right(), g.top() - s.top()]\n"
            "out['open_box'] = box()\n"
            "p.toggle()\n"
            "out['folded'] = [p.isVisible(), len(p.rows)]\n"
            "out['folded_box'] = box()\n"
            "p.toggle()\n"
            "out['reopened_box'] = box()\n"
            "from PyQt5.QtCore import QEvent, QPoint, QPointF\n"
            "from PyQt5.QtGui import QMouseEvent\n"
            "def mouse(w, kind, gp, button, buttons):\n"
            "    lp = QPointF(w.mapFromGlobal(gp))\n"
            "    QApplication.sendEvent(w, QMouseEvent(kind, lp, lp, QPointF(gp), button, buttons, Qt.NoModifier))\n"
            "def drag(dx, dy):\n"
            "    h = p.head\n"
            "    a = h.mapToGlobal(h.rect().center())\n"
            "    mouse(h, QEvent.MouseButtonPress, a, Qt.LeftButton, Qt.LeftButton)\n"
            "    mouse(h, QEvent.MouseMove, a + QPoint(dx // 2, dy // 2), Qt.NoButton, Qt.LeftButton)\n"
            "    mouse(h, QEvent.MouseMove, a + QPoint(dx, dy), Qt.NoButton, Qt.LeftButton)\n"
            "    mouse(h, QEvent.MouseButtonRelease, a + QPoint(dx, dy), Qt.LeftButton, Qt.NoButton)\n"
            "    app.processEvents()\n"
            "    return [p.pos().x(), p.pos().y(), p.collapsed]\n"
            "start = p.pos()\n"
            "out['dragged'] = drag(-300, 200)\n"
            "out['moved_by'] = [p.pos().x() - start.x(), p.pos().y() - start.y()]\n"
            "out['saved'] = cb.load_panel_state()\n"
            "p.toggle(); app.processEvents()\n"
            "out['folded_at'] = [p.pos().x(), p.pos().y()]\n"
            "p.toggle(); app.processEvents()\n"
            "out['restart_anchor'] = cbq.ClaudePanel(b).anchor\n"
            "p.set_locked(True)\n"
            "out['locked_drag'] = drag(150, 0)\n"
            "p.reset_position(); app.processEvents()\n"
            "out['reset_box'] = box()\n"
            "out['saved_after_reset'] = cb.load_panel_state()\n"
            "h = p.head\n"
            "mouse(h, QEvent.MouseButtonPress, h.mapToGlobal(h.rect().center()), Qt.LeftButton, Qt.LeftButton)\n"
            "before = p.content\n"
            "b.changed.emit(1)\n"                          # a poll during the press: deferred
            "out['pressed'] = [p.dragging(), p._stale, p.content is before]\n"
            "p._drag_at -= cbq.DRAG_MAX_S + 1\n"           # its release never came (window left mid-press)
            "b.changed.emit(1)\n"
            "out['release_lost'] = [p.dragging(), p.content is before]\n"
            "try:\n"
            "    raise KeyError('Contoso')\n"
            "except KeyError as e:\n"
            "    b.log_error(e); b.log_error(e)\n"
            "import os\n"
            "with open(os.path.join(cb.data_dir(), cb.UPDATE_LOG), encoding='utf-8') as f:\n"
            "    out['logged'] = [l.split(' ', 2)[2].strip() for l in f if 'poll failed' in l]\n"
            "p.toggle()\n"
            "b.waiting = []\n"
            "b.changed.emit(0)\n"
            "out['empty_shown'] = p.isVisible()\n"
            "b.stop(); other.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((out["shown"], out["rows"], out["top_right"]), (True, 1, True))
        self.assertEqual((out["other_waiting"], out["other_shown"]), (1, False))   # not the reminding process
        self.assertEqual(out["opened"], [cb.deep_link(self.sid)])
        self.assertEqual(out["folded"], [True, 0])
        w, h, right_gap, top = out["open_box"]
        self.assertGreaterEqual(w, cbq.PANEL_W)
        self.assertEqual((right_gap, top), (cbq.PANEL_MARGIN, cbq.PANEL_TOP))
        fw, fh, f_right_gap, f_top = out["folded_box"]       # a one-line pill, still in the corner
        self.assertLess((fw, fh), (w, h))
        self.assertLess(fh, 60)
        self.assertEqual((f_right_gap, f_top), (cbq.PANEL_MARGIN, cbq.PANEL_TOP))
        self.assertEqual(out["reopened_box"], out["open_box"])   # unfolds in place, fully on screen
        x, y, folded = out["dragged"]
        self.assertEqual((out["moved_by"], folded), ([-300, 200], False))   # a drag moves, does not fold
        anchor = {"x": x, "y": y, "side": "left"}                          # dropped in the left half
        self.assertEqual(out["saved"], {"anchor": anchor, "locked": False, "mode": "floating", "dock": {}, "color": None, "hidden": False, "desk_open": False, "theme": "claude", "usual": 1.0, "size": "normal"})
        self.assertEqual(out["folded_at"], [x, y])                         # folds against its left edge
        self.assertEqual(out["restart_anchor"], anchor)                    # still there after a restart
        self.assertEqual(out["locked_drag"], [x, y, False])                # locked: no move, no fold
        self.assertEqual(out["reset_box"], out["open_box"])                # back to the top-right corner
        self.assertEqual(out["saved_after_reset"], {"anchor": None, "locked": True, "mode": "floating", "dock": {}, "color": None, "hidden": False, "desk_open": False, "theme": "claude", "usual": 1.0, "size": "normal"})
        self.assertEqual(out["pressed"], [True, True, True])               # not rebuilt under the mouse
        self.assertEqual(out["release_lost"], [False, False])              # a lost release no longer freezes it
        self.assertEqual(len(out["logged"]), 1)                            # the same error once an hour
        self.assertRegex(out["logged"][0], r"^poll failed \(.+\): KeyError at <string>:\d+ <module>$")
        self.assertNotIn("Contoso", out["logged"][0])
        self.assertFalse(out["empty_shown"])

    def test_panel_done_button(self):
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "opened = []\n"
            "cb.open_link = lambda url, **k: opened.append(url) or True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "r = p.rows[0]\n"
            "out = {'buttons': len(p.done_buttons),\n"
            "       'row_id': p._row_id(r.mapTo(p, r.rect().center())),\n"
            "       'tick_id': p._row_id(p.done_buttons[0].mapTo(p, p.done_buttons[0].rect().center())),\n"
            "       'head_id': p._row_id(p.head.mapTo(p, p.head.rect().center()))}\n"
            "QTest.mouseClick(p.done_buttons[0], Qt.LeftButton)\n"
            "app.processEvents()\n"
            "out['opened'] = opened\n"
            "out['after'] = [len(b.waiting), len(b.hidden), p.isVisible()]\n"
            "out['saved'] = sorted(cb.load_done()['marks'])\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out['menu'] = [a.text() for a in m.actions()]\n"
            "b.bring_back(); app.processEvents()\n"
            "out['back'] = [len(b.waiting), len(b.hidden), p.isVisible(), len(p.rows)]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((out["buttons"], out["row_id"], out["tick_id"], out["head_id"]), (1, self.sid, self.sid, None))
        self.assertEqual(out["opened"], [])                       # the ✓ does not also open the chat
        self.assertEqual(out["after"], [0, 1, False])             # nothing else waits: the list goes
        self.assertEqual(out["saved"], [self.sid])
        self.assertIn("Bring back 1 chat marked done", out["menu"])
        self.assertEqual(out["back"], [1, 0, True, 1])

    def test_panel_follows_a_hand_off(self):
        self.session["peerReceipts"] = [{"targetSessionId": "local_busy", "sentAt": self.now - 11 * MIN}]
        with open(self.session_path, "w", encoding="utf-8") as f:
            json.dump(self.session, f)
        busy = _session(sessionId="local_busy", title="Enter TIME", latestUserFrameAt=self.now - 3 * MIN,
                        lastActivityAt=self.now - MIN, createdAt=self.now - 60 * MIN)
        del busy["postTurnSummary"]                                          # its turn is running
        with open(os.path.join(os.path.dirname(self.session_path), "local_busy.json"), "w", encoding="utf-8") as f:
            json.dump(busy, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, Qt, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "opened = []\n"
            "cb.open_link = lambda url, **k: opened.append(url) or True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "rows = {r.property('desktop_id'): r for r in p.rows}\n"
            "mark = lambda r: [l.text() for l in r.findChildren(QLabel) if l.text() in ('●', '○')]\n"
            "busy_ring = next(l for l in rows['local_busy'].findChildren(QLabel) if l.text() == '○')\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out = {'kinds': sorted(w.kind for w in b.waiting), 'marks': {k: mark(r) for k, r in rows.items()},\n"
            "       'buttons': len(p.done_buttons), 'fading': busy_ring.pulse.running(),\n"
            "       'head': p.head_text, 'menu': [a.text() for a in m.actions()]}\n"
            "QTest.mouseClick(rows['local_busy'], Qt.LeftButton)\n"
            "app.processEvents()\n"
            "out['opened'] = opened\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["kinds"], [cb.KIND_WORKING])                    # the hand-off folds into where
        self.assertEqual(out["marks"], {"local_busy": ["○"]})                # the work is: one row, a ring
        self.assertEqual((out["buttons"], out["fading"], out["head"]), (0, True, "1 working"))
        self.assertIn("Waiting on you (0), oldest first", out["menu"])
        self.assertFalse(any("[→" in t for t in out["menu"]), out["menu"])
        self.assertTrue(any(t.endswith("[working]") for t in out["menu"]), out["menu"])
        self.assertEqual(len(out["opened"]), 1)
        self.assertIn("session=local_busy", out["opened"][0])                # where the work is

    def test_panel_later_and_what_a_chat_is_doing(self):
        busy = _session(sessionId="local_kid", title="Build", cliSessionId="cli-kid", createdAt=self.now - 60 * MIN,
                        latestUserFrameAt=self.now - 3 * MIN, lastActivityAt=self.now - MIN,
                        spawnedFrom={"sessionId": self.sid, "sideSession": True})
        del busy["postTurnSummary"]                                          # running: a side chat of the waiting one
        with open(os.path.join(os.path.dirname(self.session_path), "local_kid.json"), "w", encoding="utf-8") as f:
            json.dump(busy, f)
        proj = os.path.join(self.tmp, "claude-cfg", "projects", "C--Dev-x")
        os.makedirs(proj)
        with open(os.path.join(proj, "cli-kid.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t1", "name": "PowerShell", "input": {"command": "pytest -q"}}]}}) + "\n")
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "texts = lambda w: [l.text() for l in w.findChildren(QLabel)]\n"
            "rows = {r.property('desktop_id'): r for r in p.rows}\n"
            "out = {'before': [len(b.waiting), len(b.later), p.desk_line is None],\n"
            "       'emoji': '🔨' in texts(rows['local_kid']),\n"
            "       'doing': any(t.startswith('Building') for t in texts(rows['local_kid'])),\n"
            "       'kid': texts(rows['local_kid'])}\n"
            f"m = QMenu(); cbq.add_chat_actions(m, b, {self.sid!r}); out['actions'] = [a.text() for a in m.actions()]\n"
            f"b.pin({self.sid!r}, 'Check the build', None)\n"
            "app.processEvents()\n"
            "out['aside'] = [len(b.waiting), len(b.later), len(p.rows), p.isVisible(), texts(p.desk_line)]\n"
            "out['badge'] = cb.actionable(b.waiting) == []\n"
            "b.open_desk(); app.processEvents()\n"
            "out['desk'] = [len(b.desk.rows['pinned']), texts(b.desk.rows['pinned'][0]), b.desk.isVisible()]\n"
            "m = QMenu(); b.fill_menu(m); out['menu'] = [a.text() for a in m.actions()]\n"
            "m = QMenu(); cbq.add_chat_actions(m, b, 'local_kid'); out['back_actions'] = [a.text() for a in m.actions()]\n"
            "b.set_aside('local_kid', False)\n"
            "app.processEvents()\n"
            "out['back'] = [len(b.waiting), len(b.later), p.desk_line is None, len(b.desk.rows['pinned'])]\n"
            "out['saved'] = cb.load_done()['later']\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "claude-cfg"))
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env,
                           encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["before"], [1, 0, True])                         # the hand-off folds into its working kid
        self.assertTrue(out["emoji"] and out["doing"], out)
        self.assertEqual(out["actions"], ["Pin for later…", "Open the Desk"])   # a grey line: no ✓ of its own
        self.assertEqual(out["aside"][:4], [0, 2, 0, True])                  # the whole tree, still on screen
        self.assertIn("Desk · 1 pinned", out["aside"][4])
        self.assertTrue(out["badge"])
        self.assertEqual(out["desk"][0], 1)                                  # one pin: the tree's top chat
        self.assertIn("Check the build", out["desk"][1])
        self.assertIn("No date", out["desk"][1])
        self.assertIn("Open the Desk · 1 pinned", out["menu"])
        self.assertEqual(out["back_actions"][0], "Back to the list")
        self.assertEqual(out["back"], [1, 0, True, 0])                        # its tree came back with it
        self.assertEqual({k: v["on"] for k, v in out["saved"].items()}, {self.sid: False, "local_kid": False})

    def test_desk_wake_up_quiet_done_and_focus(self):
        days = 24 * 60 * MIN
        old = _session(sessionId="local_old", title="Old ask", lastActivityAt=self.now - 5 * days,
                       latestUserFrameAt=self.now - 5 * days - MIN, lastFocusedAt=self.now - 6 * days)
        idle = _session(sessionId="local_idle", title="Idle chat", lastActivityAt=self.now - 2 * days,
                        latestUserFrameAt=self.now - 2 * days - MIN, lastFocusedAt=self.now - MIN)
        idle["postTurnSummary"]["needs_action"] = "Which client?"         # needs you: 3 days before quiet
        for d in (old, idle):
            with open(os.path.join(os.path.dirname(self.session_path), d["sessionId"] + ".json"), "w",
                      encoding="utf-8") as f:
                json.dump(d, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.settings.focus_limit = 1\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "texts = lambda w: [l.text() for l in w.findChildren(QLabel)]\n"
            "ids = lambda ws: sorted(w.desktop_id for w in ws)\n"
            "out = {'now': ids(b.waiting), 'quiet': ids(b.quiet), 'focus': texts(p.focus_line) if p.focus_line else None,\n"
            "       'desk_line': texts(p.desk_line) if p.desk_line else None}\n"
            "p.toggle_desk(); app.processEvents()\n"
            "out['unfolded'] = [sorted(r.property('desktop_id') for r in p.rows), cb.load_panel_state()['desk_open'],\n"
            "                   '▾' in texts(p.desk_line), any('open the Desk window' in t for t in texts(p))]\n"
            "p.toggle_desk(); app.processEvents()\n"
            "out['folded'] = [len(p.rows), cb.load_panel_state()['desk_open'], '▸' in texts(p.desk_line)]\n"
            "b.open_desk(); app.processEvents()\n"
            "out['desk_quiet'] = [r.property('desktop_id') for r in b.desk.rows['quiet']]\n"
            "b.set_aside('local_old', False); app.processEvents()\n"
            "out['brought_back'] = [ids(b.waiting), ids(b.quiet)]\n"
            f"b.pin({self.sid!r}, 'Answer Jordan', cbq.now_ms() - 60000)\n"
            "app.processEvents()\n"
            f"due = [w for w in b.waiting if w.desktop_id == {self.sid!r}]\n"
            "out['due'] = [due[0].kind, due[0].needs_action, cb.panel_head(b.waiting), b.later == []] if due else None\n"
            f"row = next(r for r in p.rows if r.property('desktop_id') == {self.sid!r})\n"
            "out['pin_mark'] = cbq.PIN_MARK in texts(row)\n"
            f"b.mark_done({self.sid!r}); app.processEvents()\n"
            f"out['done'] = [ids(w for w, _at in b.done_list), b.pins[{self.sid!r}]['on'],\n"
            "               len(b.desk.rows['done'])]\n"
            f"b.undo_done({self.sid!r}); app.processEvents()\n"
            f"out['undone'] = [{self.sid!r} in ids(b.waiting), ids(w for w, _at in b.done_list)]\n"
            "dlg = cbq.PinDialog('A chat', {'on': True, 'at': 1, 'note': 'Call back', 'wake': cb.wake_time('week', cbq.now_ms())})\n"
            "out['dialog'] = [dlg.note.text(), dlg.when.currentData(), dlg.date.isEnabled()]\n"
            "dlg.when.setCurrentIndex(dlg.when.findData('none'))\n"
            "out['dialog_values'] = list(dlg.values(cbq.now_ms()))\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env,
                           encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["now"], sorted([self.sid, "local_idle"]))       # opened 1 min ago, still 2 days
        self.assertEqual(out["quiet"], ["local_old"])                         # waiting 5 days: on the Desk
        self.assertTrue(out["focus"] and "2 on the go, more than 1" in out["focus"][0], out["focus"])
        self.assertIn("Desk · 1 gone quiet", out["desk_line"])
        self.assertEqual(out["unfolded"], [sorted([self.sid, "local_idle", "local_old"]), True, True, True])
        self.assertEqual(out["folded"], [2, False, True])                    # back to the chats of now
        self.assertEqual(out["desk_quiet"], ["local_old"])
        self.assertEqual(out["brought_back"], [sorted([self.sid, "local_idle", "local_old"]), []])
        self.assertEqual(out["due"], [cb.KIND_DUE, "Answer Jordan", "Claude: 2 need you, 1 back from Desk", True])
        self.assertTrue(out["pin_mark"])
        self.assertEqual(out["done"], [[self.sid], False, 1])                 # done: unpinned too
        self.assertEqual(out["undone"], [True, []])
        self.assertEqual(out["dialog"], ["Call back", "date", True])
        self.assertEqual(out["dialog_values"], ["Call back", None])

    def test_panel_client_lines_tags_tree_glow_and_edge(self):
        with open(os.path.join(self.data_dir, cb.CURRENT_FILE), "w", encoding="utf-8") as f:
            json.dump({"client": "Contoso", "app": "Code", "status": "active", "today_seconds": 3600,
                       "updated_ms": self.now, "chats": {self.sid: "Contoso"}}, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, QPoint, pyqtSignal\n"
            "from PyQt5.QtTest import QTest\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "labels = lambda w, name: [l.text() for l in w.findChildren(QLabel) if l.objectName() == name]\n"
            "dot = next(l for l in p.rows[0].findChildren(QLabel) if l.text() == '●')\n"
            "m = QMenu(); b.fill_menu(m)\n"
            "out = {'lines': [l.text() for l in p.client_lines], 'client_tags': labels(p.rows[0], 'client'),\n"
            "       'lit': dot.graphicsEffect() is not None and dot.pulse.running(), 'panel_ref': b.panel is p,\n"
            "       'menu': [a.text() for a in m.actions() if a.menu() or a.text() in\n"
            "                ('Back to the top-right corner', 'Settings…')]}\n"
            "b.open_settings()\n"
            "out['places'] = [btn.text() for btn in p.settings_form.modes.values()]\n"
            "p.show_tab('waiting')\n"
            "where = [QPoint(5, 5)]\n"                     # the pointer: far from the list
            "p._cursor = lambda: where[0]\n"
            "p.set_mode('edge')\n"
            "out['picked'] = [p.mode, p.isVisible(), p.tucked, cb.load_panel_state()['mode'], p._edge_timer.isActive()]\n"
            "QTest.qWait(cbq.EDGE_HIDE_MS + 800)\n"
            "line, s = p.line, app.primaryScreen().availableGeometry()\n"
            "g = line.frameGeometry()\n"
            "out['tucked'] = [p.tucked, p.isVisible(), line.isVisible(), g.right() == s.right(), [g.width() == line.tab_width(), line.text],\n"
            "                 g.top() == p.y() + cbq.SHADOW, line.colour == cbq.DOT_COLOURS[cb.KIND_NEEDS_YOU]]\n"
            "b.tick()\n"                                   # a poll while put away: still put away
            "out['tucked_after_poll'] = [p.isVisible(), line.isVisible()]\n"
            "where[0] = g.center()\n"
            "QTest.qWait(cbq.EDGE_SHOW_MS + 500)\n"
            "out['revealed'] = [p.tucked, p.isVisible(), line.isVisible(), round(p.windowOpacity(), 2)]\n"
            "where[0] = p.frameGeometry().center()\n"
            "QTest.qWait(cbq.EDGE_HIDE_MS + 500)\n"
            "out['stays_under_the_pointer'] = [p.tucked, p.isVisible()]\n"
            "p.set_mode('floating')\n"
            "out['floating'] = [p.mode, round(p.windowOpacity(), 2), p._edge_timer.isActive(), line.isVisible(),\n"
            "                   p.isVisible()]\n"
            "b.waiting = []\n"
            "b.changed.emit(0)\n"
            "out['shown_with_only_the_client'] = p.isVisible()\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["lines"], ["Here: Contoso · 1h today"])
        self.assertEqual((out["client_tags"], out["lit"], out["panel_ref"]), (["Contoso"], True, True))
        self.assertEqual(out["menu"], ["Back to the top-right corner", "Settings…"])   # no submenu left
        self.assertEqual(out["places"][:2], ["Floating", "On the edge"])     # docked: Windows only
        self.assertEqual(out["picked"], ["edge", True, False, "edge", True])   # picked: out until the pointer leaves
        self.assertEqual(out["tucked"], [True, False, True, True, [True, "1"], True, True])   # orange: needs you
        self.assertEqual(out["tucked_after_poll"], [False, True])
        self.assertEqual(out["revealed"], [False, True, False, 1.0])          # rested on the line: it came out
        self.assertEqual(out["stays_under_the_pointer"], [False, True])
        self.assertEqual(out["floating"], ["floating", 1.0, False, False, True])
        self.assertTrue(out["shown_with_only_the_client"])                  # the client stays in view

    @unittest.skipUnless(os.name == "nt", "docked mode is Windows only (the Mac keeps its menu bar)")
    def test_docked_strips(self):
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "p.set_mode('docked')\n"
            "app.processEvents()\n"
            "bar = lambda: next(iter(p.dock.bars.values()))\n"
            "name = next(iter(p.dock.bars))\n"
            "scale = app.primaryScreen().logicalDotsPerInch() / 96\n"
            "out = {'panel_shown': p.isVisible(), 'count': len(p.dock.bars),\n"
            "       'sizes': [cb.strip_size('right', scale), cb.strip_size('top', scale)],\n"
            "       'side': [bar().edge, bar().isVisible(), bar().registered, len(bar().rows), bar().width()]}\n"
            "p.set_dock_edge(name, 'top'); app.processEvents()\n"
            "out['top'] = [bar().edge, len(bar().rows), bar().height()]\n"
            "out['saved'] = cb.load_panel_state()['dock']\n"
            "b.claude_open = False; b.waiting = []; b.changed.emit(0)\n"
            "out['claude_closed'] = len(p.dock.bars)\n"
            "b.claude_open = True; b.tick()\n"
            "out['claude_back'] = len(p.dock.bars)\n"
            "p.set_hidden(True); app.processEvents()\n"
            "out['hidden'] = [len(p.dock.bars), p.isVisible()]\n"
            "p.set_hidden(False); app.processEvents()\n"
            "out['shown_again'] = len(p.dock.bars)\n"
            "p.set_dock_edge(name, 'off')\n"
            "out['off'] = len(p.dock.bars)\n"
            "p.set_mode('floating'); app.processEvents()\n"
            "out['floating'] = [len(p.dock.bars), p.isVisible()]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((out["panel_shown"], out["count"]), (False, 1))   # the strip instead of the list
        side_w, top_h = out["sizes"]                                         # 180 and 28 at 96 dpi, scaled
        self.assertEqual(out["side"], ["right", True, False, 1, side_w])     # landscape: right; offscreen: no app bar
        self.assertEqual(out["top"], ["top", 1, top_h])
        self.assertEqual(list(out["saved"].values()), ["top"])
        self.assertEqual((out["claude_closed"], out["claude_back"], out["off"]), (0, 1, 0))
        self.assertEqual((out["hidden"], out["shown_again"]), ([0, False], 1))   # hidden: the strip given back
        self.assertEqual(out["floating"], [0, True])

    def test_panel_names_each_chats_computer(self):
        shared = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        os.makedirs(shared)
        with open(os.path.join(self.data_dir, cb.SETTINGS_FILE), "w", encoding="utf-8") as f:
            json.dump({"sync_dir": shared, "list_remote": True}, f)
        with open(os.path.join(shared, "Sams-MacBook.json"), "w", encoding="utf-8") as f:
            json.dump({"machine": "Sams-MacBook", "label": "Mac", "color": "#ff00aa", "updated_ms": self.now,
                       "waiting": [{"id": "local_mac1", "kind": cb.KIND_REVIEW, "since_ms": self.now - MIN,
                                    "title": "Mac chat", "ask": None},
                                   {"id": "local_mac2", "kind": cb.KIND_NEEDS_YOU, "since_ms": self.now - 2 * MIN,
                                    "title": "Its side chat", "ask": None, "path": [["local_mac1", "Mac chat"]]}]}, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "cb.machine_name = lambda env=None: 'CPC-TEST'\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "tags = lambda w: [l.text() for l in w.findChildren(cbq.QLabel) if l.objectName() == 'tag']\n"
            "out = {'row_tags': [tags(r) for r in p.rows], 'head_tags': tags(p.head),\n"
            "       'edges': [r.styleSheet() for r in p.rows]}\n"
            "menu = cbq.color_menu(None, p)\n"
            "out['palette'] = [a.text() for a in menu.actions() if a.text()]\n"
            "next(a for a in menu.actions() if a.text() == 'Teal').trigger()\n"
            "import os\n"
            "mine = json.load(open(os.path.join(cb.load_settings().sync_dir, 'CPC-TEST.json'), encoding='utf-8'))\n"
            "head_tag = next(l for l in p.head.findChildren(cbq.QLabel) if l.objectName() == 'tag')\n"
            "out['teal'] = [cb.load_panel_state()['color'], mine['color'], 'teal' if '#2dd4bf' in head_tag.styleSheet() else '',\n"
            "               p.rows[2].styleSheet()]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["head_tags"], ["Cloud PC"])                   # the list is on the Cloud PC
        self.assertEqual(out["row_tags"], [["Mac"], ["Mac"], []])          # the other computer's chats: named
        self.assertIn("border-left: 3px solid #ff00aa", out["edges"][0])   # newest first: the Mac's, its colour
        self.assertIn("transparent", out["edges"][1])                      # its side chat: the tag, no bar
        self.assertIn("border-left: 3px solid #34d399", out["edges"][2])   # this computer's: a bar, no tag
        self.assertEqual(out["palette"][:2] + out["palette"][-1:], ["Green", "Violet", "Other colour…"])
        self.assertEqual(out["teal"][:3], ["#2dd4bf", "#2dd4bf", "teal"])  # kept, shared, shown
        self.assertIn("border-left: 3px solid #2dd4bf", out["teal"][3])    # this computer's chats too

    def test_chats_from_this_computer_or_all(self):
        shared = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        os.makedirs(shared)
        settings = os.path.join(self.data_dir, cb.SETTINGS_FILE)
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"sync_dir": shared, "list_remote": False, "poll_s": 20}, f)
        with open(os.path.join(shared, "Sams-MacBook.json"), "w", encoding="utf-8") as f:
            json.dump({"machine": "Sams-MacBook", "label": "Mac", "updated_ms": self.now,
                       "waiting": [{"id": "local_mac1", "kind": cb.KIND_NEEDS_YOU, "since_ms": self.now - MIN,
                                    "title": "Mac chat", "ask": None},
                                   {"id": "local_mac2", "kind": cb.KIND_WORKING, "since_ms": self.now - MIN,
                                    "title": "Mac build", "activity": "build"}]}, f)
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "cb.machine_name = lambda env=None: 'CPC-TEST'\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "def source():\n"
            "    b.open_settings(); sw = p.settings_form.fields['list_remote']\n"
            "    return [sw.isEnabled(), sw.isChecked()], sw\n"
            "out = {'only_here': sorted(r.property('desktop_id') for r in p.rows)}\n"
            "out['menu'], sw = source()\n"
            "sw.click(); p.show_tab('waiting'); app.processEvents()\n"
            "out['all'] = sorted(r.property('desktop_id') for r in p.rows)\n"
            "out['saved'] = json.load(open(sys.argv[1], encoding='utf-8'))\n"
            "out['menu_after'] = source()[0]\n"
            "out['reload'] = cb.load_settings().list_remote\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script, settings], capture_output=True, text=True, timeout=120,
                           env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["only_here"], [self.sid])                      # this computer only
        self.assertEqual(out["menu"], [True, False])                          # shared folder: the switch works
        self.assertEqual(out["all"], sorted([self.sid, "local_mac1", "local_mac2"]))   # both computers, working too
        self.assertEqual(out["saved"], {"sync_dir": shared, "list_remote": True, "poll_s": 20})   # the rest kept
        self.assertEqual(out["menu_after"], [True, True])
        self.assertTrue(out["reload"])

    def test_settings_tab(self):
        shared = os.path.join(self.tmp, "OneDrive", "Claude Buddy")
        os.makedirs(shared)
        script = (
            "import json, os, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "cb.machine_name = lambda env=None: 'CPC-TEST'\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "m = QMenu(); cbq.add_settings_lines(m, b)\n"
            "out = {'lines': [a.text() for a in m.actions() if a.text()][:1]}\n"
            "from PyQt5.QtCore import Qt\n"
            "focus = lambda: not (p.windowFlags() & Qt.WindowDoesNotAcceptFocus)\n"
            "out['before'] = [p.tab, focus()]\n"
            "b.open_settings(); w = p.settings_form\n"
            "out['shown'] = [p.tab, w.isVisible(), focus(), p.isVisible()]\n"
            "b.tick(); app.processEvents()\n"
            "out['kept'] = p.settings_form is w and w.isVisible()\n"
            "w.fields['first_after_min'].setValue(10); w.flush()\n"
            "out['number'] = [b.settings.first_after_min, b.reminders.settings.first_after_min,\n"
            "                 cb.load_settings().first_after_min]\n"
            "computers = lambda: [w.fields[k].isEnabled() for k in ('list_remote', 'remind_remote', 'sync_titles')]\n"
            "out['alone'] = [computers(), 'color' in w.fields]\n"
            "w.fields['list_working'].click()\n"
            "out['switch'] = [b.settings.list_working, cb.load_settings().list_working]\n"
            "tickets = w.fields['time_log_tickets']\n"
            "tickets.setText('TICKET-(\\\\d+'); w.flush()\n"
            "out['bad'] = [w.fields['ticket_said'].objectName(), cb.load_settings().time_log_tickets]\n"
            "tickets.setText('TICKET-\\\\d+'); w.fields['ticket_sample'].setText('see TICKET-1042'); w.flush()\n"
            "out['good'] = [w.fields['ticket_said'].text(), cb.load_settings().time_log_tickets]\n"
            "w.set_folder(sys.argv[1])\n"
            "out['shared'] = [b.share is not None, b.here, os.path.exists(os.path.join(sys.argv[1], 'CPC-TEST.json')),\n"
            "                 computers(), 'color' in w.fields]\n"
            "w.set_folder('')\n"
            "out['unshared'] = [b.share is None, b.here, cb.load_settings().sync_dir, computers()]\n"
            "w.fields['first_after_min'].setValue(7)\n"
            "p.tabs['settings'].clicked.emit()\n"
            "out['closed'] = [p.tab, p.settings_form is None, focus(), cb.load_settings().first_after_min]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script, shared], capture_output=True, text=True, timeout=120,
                           env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["lines"], ["Settings…"])
        self.assertEqual(out["before"], ["waiting", False])                   # the list never takes the keyboard
        self.assertEqual(out["shown"], ["settings", True, True, True])        # ... but in Settings, to type
        self.assertTrue(out["kept"])                                           # a poll keeps the form
        self.assertEqual(out["number"], [10.0, 10.0, 10.0])                 # in use at once, and kept
        self.assertEqual(out["alone"], [[False, False, False], False])     # no shared folder: nothing to share
        self.assertEqual(out["switch"], [False, False])
        self.assertEqual(out["bad"], ["bad", ""])                           # a broken pattern is never saved
        self.assertEqual(out["good"], ["Finds TICKET-1042", "TICKET-\\d+"])
        self.assertEqual(out["shared"], [True, "Cloud PC", True, [True, True, True], True])   # no restart
        self.assertEqual(out["unshared"], [True, None, "", [False, False, False]])
        self.assertEqual(out["closed"], ["waiting", True, False, 7.0])     # the gear again: back, typed saved

    def test_answers_in_the_list_and_a_test_message_from_settings(self):
        cfg = os.environ["CLAUDE_CONFIG_DIR"]
        os.makedirs(os.path.join(cfg, "projects", "x"))
        _transcript(os.path.join(cfg, "projects", "x", self.session["cliSessionId"] + ".jsonl"),
                    [_TYPED, _call("1", cb.BOX_TOOL, recap="x", ask="Ship it?",
                                   actions=[{"label": "Yes"}, {"label": "Not now"}]), _result("1"), _DONE])
        script = (
            "import http.server, json, os, sys, threading, time\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QLabel, QLineEdit\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "cb.idle_ms = lambda platform=None: 0\n"
            "got = []\n"
            "class Phone(http.server.BaseHTTPRequestHandler):\n"
            "    def do_POST(self):\n"
            "        got.append(self.rfile.read(int(self.headers['Content-Length'])).decode())\n"
            "        self.send_response(200); self.end_headers()\n"
            "    def log_message(self, *a): pass\n"
            "server = http.server.HTTPServer(('127.0.0.1', 0), Phone)\n"
            "threading.Thread(target=server.serve_forever, daemon=True).start()\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "out = {'choices': [l.text() for l in p.findChildren(QLabel) if l.objectName() == 'choice'],\n"
            "       'stuck': cbq._dot(cb.KIND_STUCK).text()}\n"
            "b.open_settings(); w = p.settings_form\n"
            "url = w.fields['phone_url']\n"
            "out['rows'] = [w.fields['phone_test'].isEnabled(), url.echoMode() == QLineEdit.PasswordEchoOnEdit,\n"
            "               'stuck_after_min' in w.fields, 'show_questions' in w.fields]\n"
            "url.setText(f'http://127.0.0.1:{server.server_port}/t')\n"
            "out['enabled'] = w.fields['phone_test'].isEnabled()\n"
            "w.fields['phone_test'].click()\n"
            "for _ in range(50):\n"
            "    app.processEvents()\n"
            "    if w.fields['phone_said'].text().startswith('Sent'): break\n"
            "    time.sleep(0.1)\n"
            "out['said'] = [w.fields['phone_said'].text(), bool(got) and 'Your phone alerts work' in got[0],\n"
            "               cb.load_settings().phone_url.endswith('/t')]\n"
            "url.setText('http://127.0.0.1:1/t'); w.fields['phone_test'].click()\n"
            "for _ in range(50):\n"
            "    app.processEvents()\n"
            "    if w.fields['phone_said'].text().startswith('Not sent'): break\n"
            "    time.sleep(0.1)\n"
            "out['failed'] = [w.fields['phone_said'].text(), w.fields['phone_said'].objectName()]\n"
            "names = w.fields['widget_titles']\n"
            "out['widget'] = [names.isEnabled()]\n"
            "w.fields['widget'].click()\n"
            "out['widget'] += [names.isEnabled(), cb.load_settings().widget]\n"
            "b.stop(); server.shutdown()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(out["choices"], ["Yes", "Not now"])                  # the answers, under the question
        self.assertEqual(out["stuck"], "⚠")
        self.assertEqual(out["rows"], [False, True, True, True])              # no address: nothing to test
        self.assertTrue(out["enabled"])
        self.assertEqual(out["said"], ["Sent. Check your phone.", True, True])
        self.assertEqual(out["failed"], ["Not sent: Could not reach the address.", "bad"])
        self.assertEqual(out["widget"], [False, True, True])                  # titles: only with the widget on

    def test_hide_the_list_and_bring_it_back(self):
        script = (
            "import json, os, sys\n"
            f"sys.path.insert(0, {_SRC!r})\n"
            "from PyQt5.QtCore import QObject, pyqtSignal\n"
            "from PyQt5.QtWidgets import QApplication, QMenu\n"
            "app = QApplication([])\n"
            "import claude_buddy as cb, claude_buddy_qt as cbq\n"
            "cb.claude_in_front = lambda exe=None: False\n"
            "cb.claude_app_open = lambda **k: True\n"
            "class Tray(QObject):\n"
            "    messageClicked = pyqtSignal()\n"
            "    def showMessage(self, *a): pass\n"
            "    def icon(self): return None\n"
            "b = cbq.ClaudeBuddy(Tray(), integrated=False)\n"
            "b.has_lock()\n"
            "p = cbq.ClaudePanel(b)\n"
            "b.tick()\n"
            "def tray_menu():\n"
            "    m = QMenu(); b.fill_menu(m)\n"
            "    return m, [a for a in m.actions() if 'the list' in a.text()]\n"
            "m, acts = tray_menu()\n"
            "b.update_status, b.update_checked_ms = 'up to date (x, GitHub vx)', cbq.now_ms()\n"
            "m2 = QMenu(); b.fill_menu(m2)\n"
            "out = {'shown': p.isVisible(), 'offer': [a.text() for a in acts],\n"
            "       'version': [(a.text(), a.isEnabled()) for a in m2.actions()][-1]}\n"
            "acts[0].trigger(); app.processEvents()\n"
            "m, acts = tray_menu()\n"
            "out['hidden'] = [p.isVisible(), cb.load_panel_state()['hidden'], [a.text() for a in acts], b.summary()]\n"
            "b.tick()\n"
            "out['stays_hidden'] = p.isVisible()\n"
            "p2 = cbq.ClaudePanel(b); b.tick()\n"
            "out['after_restart'] = [p2.list_hidden, p2.isVisible()]\n"
            "m, acts = tray_menu()\n"
            "acts[0].trigger(); app.processEvents()\n"
            "out['back'] = [p2.isVisible(), cb.load_panel_state()['hidden'], 'hidden' in b.summary()]\n"
            "b.stop()\n"
            "print(json.dumps(out))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        icon = "menu bar" if cb.MAC else "tray"
        click = "click" if cb.MAC else "right-click"
        self.assertTrue(out["shown"])
        self.assertEqual(out["offer"], [f"Hide the list ({icon} icon brings it back)"])
        self.assertTrue(out["version"][0].startswith(f"Claude Buddy {cb.VERSION} · up to date (checked "), out)
        self.assertFalse(out["version"][1])                                 # information, greyed out
        self.assertEqual(out["hidden"], [False, True, ["Show the list again"],
                                         f"1 Claude chat waiting on you · list hidden ({click} here to show it)"])
        self.assertFalse(out["stays_hidden"])                               # a new poll does not bring it back
        self.assertEqual(out["after_restart"], [True, False])               # nor a restart
        self.assertEqual(out["back"], [True, False, False])

if __name__ == "__main__":
    unittest.main()
