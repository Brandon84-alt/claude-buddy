"""claude_buddy.TimeLog: the Claude time log Time Tracker reads (stretches of work, on-screen
stretches), never a prompt or a title in it."""
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import tests  # noqa: F401  (sys.path + temp data dir guard)
from tests.helpers import TempEnv

import claude_buddy as cb

NOW = 1_790_000_000_000
MIN = cb.MIN
MACHINE = "CPC-TEST"
CLIENTS = "C:\\Users\\x\\Documents\\Clients"


def _ts(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + ".000Z"


def chat(cli="cli-1", **over):
    """A session as SessionScanner gives it (the fields the time log uses)."""
    d = dict(cli_id=cli, desktop_id="local_" + cli, parent=None, cwd=None, activity_ms=NOW, turn_start_ms=0)
    d.update(over)
    return SimpleNamespace(**d)


def ask(ms, text, origin="human", **extra):
    d = {"type": "user", "timestamp": _ts(ms), "cwd": CLIENTS, "turnOrigin": origin,
         "message": {"role": "user", "content": text}}
    d.update(extra)
    return d


def call(ms, tid, name, inp):
    return {"type": "assistant", "timestamp": _ts(ms),
            "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}],
                        "stop_reason": "tool_use"}}


def result(ms, tid):
    return {"type": "user", "timestamp": _ts(ms), "toolUseResult": {},
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}


def say(ms, text, end=True):
    return {"type": "assistant", "timestamp": _ts(ms),
            "message": {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn" if end else None}}


class TimeLogTests(TempEnv, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.projects = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", "proj")
        os.makedirs(self.projects)
        self.out = os.path.join(self.tmp, "shared", "claude")
        self.chats = [chat()]

    def transcript(self, lines, cli="cli-1", tail=b""):
        path = os.path.join(self.projects, cli + ".jsonl")
        with open(path, "ab") as f:
            for d in lines:
                f.write((json.dumps(d) + "\n").encode("utf-8"))
            f.write(tail)
        return path

    def log(self, **kw):
        kw.setdefault("budget_s", 5.0)                                 # deterministic: the byte budget decides
        return cb.TimeLog(MACHINE, self.out, back_ms=kw.pop("back_ms", 30 * 24 * cb.H), **kw)

    def lines(self):
        out = []
        if os.path.isdir(self.out):
            for name in sorted(os.listdir(self.out)):
                self.assertRegex(name, r"^\d{4}-\d{2}-\d{2}_CPC-TEST\.jsonl$")
                with open(os.path.join(self.out, name), encoding="utf-8") as f:
                    out += [json.loads(x) for x in f if x.strip()]
        return out

    def raw(self) -> str:
        text = ""
        for name in os.listdir(self.out):
            with open(os.path.join(self.out, name), encoding="utf-8") as f:
                text += f.read()
        return text

    def test_two_turns_two_stretches_never_the_prompt(self):
        t = NOW - 3 * cb.H
        contoso = CLIENTS + "\\Contoso - Contoso Ltd\\2026 - Mappings\\STATUS.md"
        self.transcript([
            ask(t, "Secret words: fix the printer, ticket TICKET-1042"),
            call(t + 1 * MIN, "a", "Read", {"file_path": contoso}),
            result(t + 2 * MIN, "a"),
            say(t + 5 * MIN, "Done."),
            ask(t + 40 * MIN, "And now something else"),
            say(t + 45 * MIN, "Ok."),
        ])
        chats = [chat(desktop_id="local_abc", parent="local_top", cwd=CLIENTS)]
        self.assertEqual(self.log(tickets=r"TICKET-\d+").poll(chats, NOW), 2)
        first, second = self.lines()
        self.assertEqual((first["type"], first["origin"], first["outcome"], first["chat"], first["parent"]),
                         ("run", "you", "ended", "local_abc", "local_top"))
        self.assertEqual((first["start"], first["end"]), (cb._iso(t), cb._iso(t + 5 * MIN)))
        self.assertEqual(first["folders"], ["Contoso - Contoso Ltd"])
        self.assertEqual(first["tickets"], ["TICKET-1042"])
        self.assertEqual(sum(first["tools"].values()), 1)
        self.assertEqual(first["id"], f"cli-1:{t}")
        self.assertEqual(second["start"], cb._iso(t + 40 * MIN))
        raw = self.raw()
        for private in ("Secret words", "printer", "something else", "Done.", "STATUS.md"):
            self.assertNotIn(private, raw)          # ids, times, folders, tickets, tool kinds: nothing else
        self.assertNotIn("title", first)

    def test_open_turn_waits_then_is_written_once_even_after_a_restart(self):
        self.transcript([ask(NOW - 2 * MIN, "go"), call(NOW - 1 * MIN, "a", "Edit", {"file_path": "x.py"}),
                         result(NOW - 1 * MIN + 5000, "a")])
        self.assertEqual(self.log().poll(self.chats, NOW), 0)                  # still going
        self.assertEqual(self.log().poll(self.chats, NOW + 15 * MIN), 1)       # a new instance: the saved state
        self.assertEqual(self.log().poll(self.chats, NOW + 30 * MIN), 0)
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(self.lines()[0]["outcome"], "paused")

    def test_a_long_tool_keeps_the_stretch_a_question_ends_it(self):
        t = NOW - 4 * cb.H
        self.transcript([
            ask(t, "build it"),
            call(t + 1 * MIN, "b", "Bash", {"command": "build.ps1"}),
            result(t + 40 * MIN, "b"),                           # a 39-minute build: still working
            call(t + 41 * MIN, "q", "AskUserQuestion", {"questions": []}),
            result(t + 120 * MIN, "q"),                          # the user answered 79 minutes later
            say(t + 125 * MIN, "Thanks"),
        ])
        self.log().poll(self.chats, NOW)
        first, second = self.lines()
        self.assertEqual((first["start"], first["end"], first["outcome"]), (cb._iso(t), cb._iso(t + 41 * MIN), "asked"))
        self.assertEqual((second["start"], second["origin"], second["outcome"]),
                         (cb._iso(t + 120 * MIN), "resumed", "ended"))

    def test_origins(self):
        t = NOW - 5 * cb.H
        self.transcript([
            ask(t, "brief", origin="sdk"), say(t + MIN, "ok"),
            ask(t + 20 * MIN, "<task-notification>", origin="task_notification"), say(t + 21 * MIN, "ok"),
            ask(t + 40 * MIN, "note", origin="peer"), say(t + 41 * MIN, "ok"),
            ask(t + 60 * MIN, "daily", origin="scheduled"), say(t + 61 * MIN, "ok"),
            {**ask(t + 80 * MIN, "me", origin=None), "origin": {"kind": "human"}}, say(t + 81 * MIN, "ok"),
        ])
        self.log().poll(self.chats, NOW)
        self.assertEqual([r["origin"] for r in self.lines()], ["chat", "auto", "chat", "scheduled", "you"])

    def test_scripts_driving_claude_are_not_work_time(self):
        self.transcript([ask(NOW - cb.H, "summarize", entrypoint="sdk-py"), say(NOW - cb.H + MIN, "ok")])
        self.assertEqual(self.log().poll(self.chats, NOW), 0)
        self.assertFalse(os.path.isdir(self.out))

    def test_stopped_by_the_user(self):
        t = NOW - cb.H
        self.transcript([ask(t, "go"), call(t + MIN, "a", "Bash", {"command": "x"}),
                         ask(t + 3 * MIN, "[Request interrupted by user]")])
        self.log().poll(self.chats, NOW)
        (r,) = self.lines()
        self.assertEqual((r["outcome"], r["end"]), ("stopped", cb._iso(t + 3 * MIN)))

    def test_a_line_still_being_written_and_a_small_byte_budget(self):
        t = NOW - 2 * cb.H
        lines = [ask(t + i * 20 * MIN, f"turn {i}") for i in range(4)] + [say(t + 61 * MIN, "end")]
        self.transcript(lines, tail=b'{"type":"user","timestamp":"')       # cut: never read until complete
        small = self.log(read_bytes=150)
        for _ in range(20):
            small.poll(self.chats, NOW)
        self.assertEqual([r["start"] for r in self.lines()], [cb._iso(t + i * 20 * MIN) for i in range(4)])

    def test_no_time_left_still_moves_one_line_a_poll(self):
        t = NOW - 2 * cb.H
        self.transcript([ask(t + i * 20 * MIN, f"turn {i}") for i in range(3)] + [say(t + 41 * MIN, "end")])
        slow = self.log(budget_s=0.0)
        for _ in range(6):
            slow.poll(self.chats, NOW)
        self.assertEqual(len(self.lines()), 3)

    def test_only_the_transcripts_of_chats_it_knows(self):
        self.transcript([ask(NOW - cb.H, "go"), say(NOW - cb.H + MIN, "ok")], cli="cli-unknown")
        self.transcript([ask(NOW - cb.H, "go"), say(NOW - cb.H + MIN, "ok")], cli="cli-old")
        log = self.log(back_ms=24 * cb.H)
        log.poll([chat("cli-old", activity_ms=NOW - 3 * 24 * cb.H)], NOW)   # quiet since before the log began
        self.assertEqual(self.lines(), [])

    def test_a_quiet_chat_read_to_the_end_is_not_looked_at_again(self):
        self.transcript([ask(NOW - 3 * cb.H, "go"), say(NOW - 3 * cb.H + MIN, "ok")])
        log = self.log()
        log.poll([chat(activity_ms=NOW - 3 * cb.H)], NOW)
        found = []
        log.find = lambda cli: found.append(cli)
        with mock.patch.object(cb.os.path, "getmtime", wraps=os.path.getmtime) as stat:
            log.poll([chat(activity_ms=NOW - 3 * cb.H)], NOW + 3 * 24 * cb.H)  # quiet 3 days now
        self.assertEqual((stat.call_count, found), (0, []))

    def test_a_transcript_that_keeps_failing_is_set_aside_once(self):
        self.transcript([ask(NOW - cb.H, "go"), say(NOW - cb.H + MIN, "ok")])
        log = self.log()
        with mock.patch.object(cb.TimeLog, "_line", side_effect=RuntimeError("bad")):
            for _ in range(5):
                with open(os.path.join(self.projects, "cli-1.jsonl"), "ab") as f:
                    f.write((json.dumps(say(NOW, "more")) + "\n").encode())
                log.poll(self.chats, NOW)
        (f,) = log.state["files"].values()
        self.assertTrue(f["skip"])
        with open(os.path.join(self.data_dir, cb.UPDATE_LOG), encoding="utf-8") as fh:
            notes = [x for x in fh if "time log:" in x]
        self.assertEqual(len(notes), 1)
        self.assertIn("cli-1.jsonl", notes[0])

    def test_only_the_last_days_the_first_time(self):
        self.transcript([ask(NOW - 10 * 24 * cb.H, "old"), say(NOW - 10 * 24 * cb.H + MIN, "ok"),
                         ask(NOW - 2 * cb.H, "new"), say(NOW - 2 * cb.H + MIN, "ok")])
        cb.TimeLog(MACHINE, self.out, budget_s=5.0).poll(self.chats, NOW)    # default: 7 days back
        self.assertEqual([r["start"] for r in self.lines()], [cb._iso(NOW - 2 * cb.H)])

    def test_on_screen_stretches(self):
        log = self.log()
        for i in range(5):                                             # 0 to 60 s on screen
            log.poll([], NOW + i * 15000, "local_a")
        log.poll([], NOW + 75000, None)                                # Claude went to the back
        log.poll([], NOW + 90000, "local_b")
        log.poll([], NOW + 100000, None)                               # 10 s: too short to count
        (f,) = self.lines()
        self.assertEqual((f["type"], f["chat"], f["start"], f["end"]),
                         ("focus", "local_a", cb._iso(NOW), cb._iso(NOW + 60000)))

    def test_folder_that_cannot_be_written_loses_nothing(self):
        self.transcript([ask(NOW - cb.H, "go"), say(NOW - cb.H + MIN, "ok")])
        blocked = os.path.join(self.tmp, "a-file")
        open(blocked, "w").close()
        self.assertEqual(cb.TimeLog(MACHINE, os.path.join(blocked, "claude")).poll(self.chats, NOW), 0)
        self.assertEqual(self.log().poll(self.chats, NOW), 1)          # read again from the start

    def test_where_the_log_goes(self):
        self.assertIsNone(cb.timelog_dir(""))                           # no Time Tracker config
        shared = os.path.join(self.tmp, "TimeTracker-shared")
        cfg = os.path.join(self.data_dir, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"multi_pc_sync_path": shared}, f)
        self.assertIsNone(cb.timelog_dir(""))                           # the folder is not there
        os.makedirs(shared)
        self.assertEqual(cb.timelog_dir(""), os.path.join(shared, "claude"))
        self.assertEqual(cb.timelog_dir("D:\\elsewhere"), "D:\\elsewhere")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"multi_pc_sync_path": ""}, f)
        self.assertIsNone(cb.timelog_dir(""))

    def test_tool_marks(self):
        call_in = {"command": f'Get-Content "{CLIENTS}\\Fabrikam - Fabrikam Inc\\README.md" TICKET-2001',
                   "path": "C:\\x\\Team handbook\\README.md"}
        extra, tickets = cb.folder_res(" Team handbook ;; Admin "), cb.ticket_re(r"TICKET-\d+")
        self.assertEqual([name for name, _rx in extra], ["Team handbook", "Admin"])
        self.assertEqual(cb.tool_marks(call_in, extra, tickets),
                         ({"Fabrikam - Fabrikam Inc", "Team handbook"}, {"TICKET-2001"}))
        self.assertEqual(cb.tool_marks(call_in), ({"Fabrikam - Fabrikam Inc"}, set()))   # by default: no extra folder, no ticket
        self.assertIsNone(cb.ticket_re("("))                             # a broken pattern: no tickets, no error
        self.assertIsNone(cb.ticket_re("  "))
        _f, many = cb.tool_marks({"content": " ".join(f"TICKET-{i}" for i in range(5))}, (), tickets)
        self.assertEqual(many, set())                                   # a list of tickets is not the work
        quoted, _t = cb.tool_marks({"content": "see C:\\a\\Clients\\`notes`, `backup`\\x and C:\\a\\Clients\\Fabrikam - Radio, TV\\y"})
        self.assertEqual(quoted, {"Fabrikam - Radio, TV"})                # markdown quotes are not folders, commas are fine

    def test_marks_settings_are_read_as_written(self):
        path = os.path.join(self.tmp, "settings.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"time_log_folders": " Team handbook; ~Admin ", "time_log_tickets": r"^TICKET-\d+$"}, f)
        s = cb.load_settings(path)
        self.assertEqual((s.time_log_folders, s.time_log_tickets), ("Team handbook; ~Admin", r"^TICKET-\d+$"))
        log = cb.TimeLog(MACHINE, self.out, folders=s.time_log_folders, tickets=s.time_log_tickets)
        self.assertEqual(log.marks, (s.time_log_folders, s.time_log_tickets))

    def test_tick_guards_the_time_log(self):
        with open(os.path.join(os.path.dirname(cb.__file__), "claude_buddy_qt.py"), encoding="utf-8") as f:
            src = f.read()
        i = src.index("self.write_time_log(now, on_screen)")
        self.assertIn("try:", src[i - 120:i])
        self.assertIn("except Exception:", src[i:i + 80])
        self.assertTrue(cb.Settings().time_log)
        self.assertEqual(cb.Settings().time_log_dir, "")
        self.assertEqual((cb.Settings().time_log_folders, cb.Settings().time_log_tickets), ("", ""))


if __name__ == "__main__":
    unittest.main()
