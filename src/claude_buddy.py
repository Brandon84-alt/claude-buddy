"""
claude_buddy.py - which Claude Desktop code sessions are waiting on the user,
and when to remind them.

Reads the Claude Desktop session files (local_*.json) for their metadata and
the app's own post-turn status (postTurnSummary). A session is waiting when
its latest turn ended with status "blocked" (Claude needs an answer, an
approval or an action) or "review_ready", or when the app flags it
interruptedAwaitingPerson, and the user has sent nothing since.

The title and the app's one-line "needs action" text stay in memory for the
user's own reminder: never logged. The one exception is opt-in: with sync_dir
set, this computer's waiting chats (titles included unless sync_titles is
false) go to <sync_dir>/<computer>.json, overwritten, no history, for the
user's own Claude Buddy on their other computers (a folder both sync, such as
their OneDrive): one list on the Mac with the Cloud PC's chats, and back.

Windows and macOS. Stdlib only. The Qt side is claude_buddy_qt.py, hosted by
the tracker's tray icon or by the standalone claude_buddy_tray.py.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

VERSION = "1.20.0"                       # also in each computer's shared file, so --check shows it
KIND_NEEDS_YOU = "needs_you"
KIND_REVIEW = "review"
KIND_FINISHED = "finished"                  # done, and not opened since: listed in grey, never popped up
STATUS_KINDS = {"blocked": KIND_NEEDS_YOU, "review_ready": KIND_REVIEW, "completed": KIND_FINISHED}
KIND_DUE = "due"                            # a pinned chat whose wake-up time came: back in the list
KIND_STUCK = "stuck"                        # a turn still running, yet nothing new for a while, or one error again and again
ACTIONABLE = (KIND_NEEDS_YOU, KIND_REVIEW, KIND_DUE, KIND_STUCK)   # what the count, the badge and the reminders are about
NEEDS_KINDS = (KIND_NEEDS_YOU, KIND_DUE, KIND_STUCK)   # counted as "needs you" (a project's count, the header's colour)
KIND_GROUP = "group"                        # a panel row only: the chat a waiting one was started from
KIND_HANDED = "handed"                      # its last turn passed the work to another chat: listed dim, never counted
KIND_WORKING = "working"                    # a turn running now (list_working: every one, else where a handed chat's work went)
SHARED_KINDS = (KIND_NEEDS_YOU, KIND_REVIEW, KIND_FINISHED, KIND_HANDED, KIND_WORKING, KIND_STUCK)
SETTINGS_FILE = "claude_buddy.json"
LOCK_FILE = "claude_buddy.lock"             # held by the one process that pops reminders
CLAIM_FILE = "claude_buddy.integrated"      # touched by the tracker on every poll while it reminds
PANEL_FILE = "claude_buddy_panel.json"      # where the user dragged the panel, and its lock
DONE_FILE = "claude_buddy_done.json"        # chats marked done: hidden until they end a new turn
MIN = 60 * 1000
H = 60 * MIN
WORKING_MAX_MS = 15 * MIN                   # a running turn silent for longer: stopped, or a long tool call
LONG_CALL_MS = 2 * H                        # ... one waiting on a tool call (a build, a helper, a long command)
HANDOFF_SLACK_MS = 2000                    # clock slack around a turn when matching what it sent
MAC = sys.platform == "darwin"
SYNC_HEARTBEAT_MS = 5 * MIN                 # rewrite the shared file this often, even unchanged
SYNC_STALE_MS = 15 * MIN                    # an older shared file: that computer is off or asleep
CLAUDE_APPS = {"claude.exe", "claude"}      # foreground_exe() of Claude Desktop (Windows, macOS)
REMOTE_CLIENTS = {"windows app", "microsoft remote desktop"}   # macOS clients of the Cloud PC
REMOTE_APPS = ("Windows App", "Microsoft Remote Desktop")       # brought to the front on macOS
APP_FILES = ("claude_buddy.py", "claude_buddy_qt.py", "claude_buddy_tray.py")
UPDATE_FILE = "claude-buddy-update.json"    # <sync_dir>/...: the newest version, for the user's other computers
UPDATE_KIND = "claude-buddy-update"
UPDATE_DIR = "app"                          # where 1.3.x put it: removed, a macOS background process could not read it
UPDATE_LOG = "claude_buddy_update.log"
LAUNCH_LABEL = "local.claudebuddy"          # the macOS LaunchAgent of install-claude-buddy-mac.sh
PANEL_MODES = ("floating", "docked", "edge")    # movable list / Windows app bar / tucked behind a line on the edge
OLD_MODES = {"ghost": "edge"}                   # 1.17.0 and before: the see-through list, replaced by edge
DOCK_EDGES = ("left", "top", "right", "bottom", "off")
PANEL_SIZES = {"normal": 1.0, "large": 1.25, "larger": 1.5, "huge": 2.0}   # the list's size, times its normal one
DOCK_SIDE_PX = 180                          # a strip on a side: its width at 96 dpi
DOCK_LINE_PX = 28                           # a strip on top or at the bottom: its height at 96 dpi
CURRENT_FILE = "current_client.json"        # written by Time Tracker: the client the user is on right now
CURRENT_STALE_MS = 2 * MIN                  # an older one: Time Tracker is not running
CURRENT_STATUSES = ("active", "private", "away", "paused")
COMPUTER_COLORS = {"Cloud PC": "#34d399", "Mac": "#c084fc"}     # tag of each computer in the list:
OTHER_COLORS = ("#f472b6", "#facc15", "#a3e635", "#22d3ee")     # never the orange or blue of the dots


def data_dir(env=None, platform=None) -> str:
    env = os.environ if env is None else env
    override = env.get("TIMETRACKER_DATA_DIR")
    if override:
        return override
    if (platform or sys.platform) == "darwin":
        home = env.get("HOME") or os.path.expanduser("~")
        return os.path.join(home, "Library", "Application Support", "TimeTracker", "data")
    base = env.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "TimeTracker", "data")


def session_roots(env=None) -> list:
    """Existing claude-code-sessions folders. Windows: %LOCALAPPDATA%\\Claude-Data\\<id>
    since the Claude app moved its data there (version 4.29, October 2026); before that,
    the Store build kept them under Packages\\Claude_*\\LocalCache, which a process outside
    the package does not see through %APPDATA%. macOS: ~/Library/Application Support/Claude."""
    env = os.environ if env is None else env
    override = env.get("TT_CLAUDE_SESSIONS_DIR")
    if override:
        return [Path(override)] if os.path.isdir(override) else []
    cands = []
    local = env.get("LOCALAPPDATA")
    if local:
        cands += sorted(Path(local, "Claude-Data").glob("*/claude-code-sessions"))
        cands += sorted(Path(local, "Packages").glob("Claude_*/LocalCache/Roaming/Claude/claude-code-sessions"))
    appdata = env.get("APPDATA")
    if appdata:
        cands.append(Path(appdata, "Claude", "claude-code-sessions"))
    home = env.get("HOME")
    if home:
        cands.append(Path(home, "Library", "Application Support", "Claude", "claude-code-sessions"))
    out, seen = [], set()
    for p in cands:
        key = os.path.normcase(str(p))
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


@dataclass(frozen=True)
class Waiting:
    desktop_id: str
    title: str | None            # memory only
    cwd: str | None
    kind: str                    # KIND_NEEDS_YOU or KIND_REVIEW
    since_ms: int                # when the turn ended
    needs_action: str | None     # the app's one-line ask, memory only
    source: str | None = None    # the other computer it waits on ("Cloud PC", "Mac"), None: this one
    turn: str | None = None      # lastAssistantUuid: one per assistant turn, what "done" marks
    client: str | None = None    # Time Tracker's client for this chat (current_client.json), None: unknown
    path: tuple = ()             # ((id, title), ...) of the chats it was started from, top one first
    to: tuple = ()               # KIND_HANDED: (id, title, state) of the chat its work is in now;
                                 # state "working", KIND_NEEDS_YOU, KIND_REVIEW or "quiet"
    activity: str | None = None  # KIND_WORKING: what it is doing (an ACTIVITIES key), None: unknown
    read: bool = False           # KIND_REVIEW, opened since its turn ended: listed dim, never counted or popped up
    question: str | None = None  # the question Claude asked in its latest turn (chat_question), memory only
    choices: tuple = ()          # ... and the answers it offered, memory only


@dataclass(frozen=True)
class SessionMeta:
    desktop_id: str
    archived: bool
    last_focused_ms: int
    waiting: Waiting | None
    title: str | None = None     # memory only
    parent: str | None = None    # the chat it was started from (spawnedFrom), as in Claude's sidebar
    activity_ms: int = 0         # lastActivityAt
    turn_start_ms: int = 0       # latestUserFrameAt: its latest turn began (the user, or a side chat's note)
    created_ms: int = 0
    running: bool = False        # its latest turn has no end-of-turn summary yet (see working())
    sent: tuple = ()             # ((chat id, sent ms), ...): the messages it sent other chats
    cwd: str | None = None
    cli_id: str | None = None    # cliSessionId: its transcript, <claude dir>/projects/*/<cli_id>.jsonl
    notes: tuple = ()            # ((chat id, ms), ...): reports its side chats sent it, delivered or queued
    doing: str | None = None     # while running: what it is doing (ACTIVITIES key), from its transcript
    status: str | None = None    # postTurnSummary's status_category as written (read_stats: a format change)


def parse_session(data) -> SessionMeta | None:
    """SessionMeta from a parsed session file, None when the shape is not the expected one."""
    if not isinstance(data, dict):
        return None
    sid = data.get("sessionId")
    if not isinstance(sid, str) or not sid.startswith("local_"):
        return None
    archived = data.get("isArchived") is True
    focused = _int(data.get("lastFocusedAt")) or 0
    spawned = data.get("spawnedFrom")
    parent = spawned.get("sessionId") if isinstance(spawned, dict) else None
    title = data.get("title") if isinstance(data.get("title"), str) else None
    receipts = data.get("peerReceipts") if isinstance(data.get("peerReceipts"), list) else []
    sent = tuple((r["targetSessionId"], r["sentAt"]) for r in receipts
                 if isinstance(r, dict) and isinstance(r.get("targetSessionId"), str)
                 and _int(r.get("sentAt")) is not None)
    notes = tuple((n["sessionId"], n["at"])
                  for key in ("sideSessionNotes", "queuedSideSessionNotes")
                  for n in (data.get(key) if isinstance(data.get(key), list) else [])
                  if isinstance(n, dict) and isinstance(n.get("sessionId"), str) and _int(n.get("at")) is not None)
    summary = data.get("postTurnSummary")
    status = summary.get("status_category") if isinstance(summary, dict) else None
    return SessionMeta(sid, archived, focused, None if archived else _waiting(sid, data), title,
                       parent if isinstance(parent, str) and parent.startswith("local_") else None,
                       _int(data.get("lastActivityAt")) or 0, _int(data.get("latestUserFrameAt")) or 0,
                       _int(data.get("createdAt")) or 0, not archived and _running(data), sent,
                       data.get("cwd") if isinstance(data.get("cwd"), str) else None,
                       data.get("cliSessionId") if isinstance(data.get("cliSessionId"), str) else None, notes,
                       status=status if isinstance(status, str) else None)


def _running(data: dict) -> bool:
    """A turn is under way: the user (or a side chat's note) wrote last, or the last
    assistant message has no end-of-turn summary yet. A chat stopped mid-turn looks the
    same, so working() also wants recent activity."""
    activity = _int(data.get("lastActivityAt"))
    if activity is None or data.get("interruptedAwaitingPerson") is not None:
        return False
    if (_int(data.get("latestUserFrameAt")) or 0) >= activity:
        return True
    summary, last = data.get("postTurnSummary"), data.get("lastAssistantUuid")
    return not (isinstance(summary, dict) and last and summary.get("summarizes_uuid") == last)


def working(s: SessionMeta, now_ms: int) -> bool:
    """A turn of this chat is running now: active in the last WORKING_MAX_MS, or in the last
    LONG_CALL_MS when its transcript shows it waiting on a tool call (a build or a helper can
    write nothing for longer than that)."""
    limit = LONG_CALL_MS if s.doing not in (None, "think") else WORKING_MAX_MS
    return s.running and now_ms - s.activity_ms <= limit


def handoff(s: SessionMeta, by_id: dict, kids: dict, now_ms: int) -> tuple | None:
    """(chat id, when) its latest turn passed the work to: a chat it sent a message to or
    started during that turn, or a chat it started that is working now (Claude continues
    it when that one is done). Also a side chat whose report started that turn, or came in
    after it (queued), when that side chat still waits on the user, works, or has worked
    since: the turn only passed its news on. The latest one; None when the work is still
    its own."""
    start, end = s.turn_start_ms - HANDOFF_SLACK_MS, s.activity_ms + HANDOFF_SLACK_MS
    hops = [(t, at) for t, at in s.sent if start <= at <= end]
    for k in kids.get(s.desktop_id, ()):
        if start <= k.created_ms <= end:
            hops.append((k.desktop_id, k.created_ms))
        elif working(k, now_ms):
            hops.append((k.desktop_id, k.turn_start_ms))
    for c, at in s.notes:
        src = by_id.get(c)
        if (abs(at - s.turn_start_ms) <= HANDOFF_SLACK_MS or at > s.activity_ms) and src is not None and (
                working(src, now_ms) or (src.waiting is not None and src.waiting.kind in ACTIONABLE)
                or src.activity_ms > s.activity_ms + HANDOFF_SLACK_MS):
            hops.append((c, at))                     # it relays that chat, which has the work or moved on since
    hops = [h for h in hops if h[0] != s.desktop_id and h[0] in by_id and not by_id[h[0]].archived]
    return max(hops, key=lambda h: h[1], default=None)


def with_handoffs(waiting, sessions, now_ms: int, *, every_working: bool = False) -> list:
    """These waiting chats, each one whose latest turn handed its work on (handoff())
    turned KIND_HANDED, `to` naming the chat the work is in now: the hand-offs followed
    while each is newer than the one before (so a chat the work came back to keeps it).
    Every running chat of these chats' trees joins the list as KIND_WORKING, so the tree
    shows where the work is; with every_working, every running chat does (a new chat shows
    as soon as it starts). `sessions`: every scanned session (SessionScanner.all)."""
    by_id = {s.desktop_id: s for s in sessions}
    kids: dict = {}
    for s in sessions:
        if s.parent:
            kids.setdefault(s.parent, []).append(s)
    listed = {w.desktop_id for w in waiting}
    out, extra = [], {}                              # extra: running chats, listed as KIND_WORKING
    for w in waiting:
        s = by_id.get(w.desktop_id)
        hop = handoff(s, by_id, kids, now_ms) if s is not None and w.kind in ACTIONABLE else None
        end, seen = None, {w.desktop_id}
        while hop is not None:
            end = by_id[hop[0]]
            if end.desktop_id in seen or len(seen) > 8:
                break                                # the work came back to a chat on the way
            seen.add(end.desktop_id)
            if working(end, now_ms) or end.waiting is None or end.waiting.kind not in ACTIONABLE:
                break                                # busy, or quiet: the work stops there
            nxt = handoff(end, by_id, kids, now_ms)
            hop = nxt if nxt is not None and nxt[1] > hop[1] else None
        if end is None or end.desktop_id == w.desktop_id:
            out.append(w)
            continue
        state = ("working" if working(end, now_ms) else
                 end.waiting.kind if end.waiting is not None else "quiet")
        out.append(replace(w, kind=KIND_HANDED, to=(end.desktop_id, end.title, state)))
        if state == "working" and end.desktop_id not in listed:
            extra[end.desktop_id] = Waiting(end.desktop_id, end.title, end.cwd, KIND_WORKING,
                                            end.turn_start_ms or end.activity_ms, None, activity=end.doing)

    def root(sid):
        seen = set()
        while sid in by_id and by_id[sid].parent and sid not in seen:
            seen.add(sid)
            sid = by_id[sid].parent
        return sid
    trees = {root(w.desktop_id) for w in waiting}
    for s in sessions:                               # running chats of these trees, so they show working
        if (s.desktop_id not in listed and s.desktop_id not in extra and not s.archived
                and working(s, now_ms) and (every_working or root(s.desktop_id) in trees)):
            extra[s.desktop_id] = Waiting(s.desktop_id, s.title, s.cwd, KIND_WORKING,
                                          s.turn_start_ms or s.activity_ms, None, activity=s.doing)
    return sorted(out + list(extra.values()), key=lambda w: w.since_ms)


# What a working chat is doing: one emoji on its row, the words on its detail line
ACTIVITIES = {
    "build": ("🔨", "Building or testing"),
    "edit": ("✏️", "Editing files"),
    "read": ("🔎", "Reading files"),
    "web": ("🌐", "In the browser"),
    "agents": ("👥", "Helpers at work"),
    "wait": ("⏳", "Waiting on a long job"),
    "shell": ("⌨️", "Running commands"),
    "tool": ("🔌", "Using a connector"),
    "think": ("💭", "Thinking"),
}
BUILD_WORDS = re.compile(r"\b(build\w*|tests?|pytest|unittest|npm|npx|pip|make|msbuild|dotnet|cargo|gradle|mvn|tsc|"
                         r"compile|setup\w*|install\w*)\b", re.I)
WAIT_WORDS = re.compile(r"\b(sleep|start-sleep|timeout /t)\b", re.I)
QUIET_TOOLS = ("mcp__ccd_turn__", "mcp__ccd_view__")   # its task list and panes: never what it is doing
ASK_TOOLS = ("AskUserQuestion", "ExitPlanMode")         # a card that waits for the user's answer
BOX_TOOL = "mcp__ccd_turn__wrap_up"                     # the next-step box: its "ask", a question for the user
TURN_ENDS = ("stop_hook_summary", "turn_duration")      # transcript lines written once a turn is over
ENDED, ASKING = "ended", "asking"                       # chat_activity: the turn is over / waits on a card
LIVE_LOOK_MS = 6 * H                                    # running chats this recent get their transcript read


def activity_kind(name: str, args) -> str:
    """The ACTIVITIES key of a tool call. Never the command itself: only the kind leaves."""
    args = args if isinstance(args, dict) else {}
    if name in ("Bash", "PowerShell"):
        cmd = args.get("command") if isinstance(args.get("command"), str) else ""
        if args.get("run_in_background") or WAIT_WORDS.search(cmd):
            return "wait"
        return "build" if BUILD_WORDS.search(cmd) else "shell"
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "edit"
    if name in ("Read", "Grep", "Glob", "LS"):
        return "read"
    if name in ("WebFetch", "WebSearch") or "Browser__" in name or "claude-in-chrome" in name:
        return "web"
    if name in ("Agent", "Task", "Workflow", "SendMessage") or name.startswith("mcp__ccd_session__"):
        return "agents"
    if name in ("Monitor", "ScheduleWakeup", "TaskOutput"):
        return "wait"
    return "tool" if name.startswith("mcp__") else "think"


def transcript_dirs(env=None) -> list:
    """Where Claude Code keeps its transcripts: <CLAUDE_CONFIG_DIR or ~/.claude>/projects."""
    env = os.environ if env is None else env
    base = env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return [os.path.join(base, "projects")]


_TRANSCRIPTS: dict = {}


def find_transcript(cli_id: str, dirs=None) -> str | None:
    """<dir>/<project>/<cli_id>.jsonl, remembered once found. Never raises."""
    hit = _TRANSCRIPTS.get(cli_id)
    if hit and os.path.exists(hit):
        return hit
    for d in dirs if dirs is not None else transcript_dirs():
        try:
            for p in Path(d).glob(f"*/{cli_id}.jsonl"):
                _TRANSCRIPTS[cli_id] = str(p)
                return str(p)
        except OSError:
            continue
    return None


def _interrupted(blocks, content) -> bool:
    texts = [content] if isinstance(content, str) else [c.get("text") for c in blocks if c.get("type") == "text"]
    return any(isinstance(t, str) and t.startswith("[Request interrupted") for t in texts)


def _tail_lines(path: str, tail: int) -> list | None:
    """The last `tail` bytes of a transcript, as lines (a line cut at the start left out);
    None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            start = max(0, os.path.getsize(path) - tail)
            f.seek(start)
            return f.read().splitlines()[1 if start else 0:]
    except OSError:
        return None


def _entries(lines):
    """The parsed transcript lines of the main chat (no helper's), newest first."""
    for raw in reversed(lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and not e.get("isSidechain"):
            yield e


def _blocks(e: dict) -> list:
    msg = e.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    return [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []


def chat_activity(path: str, tail: int = 65536) -> str | None:
    """What a chat whose turn looks running is doing, from the end of its transcript: the
    kind of the latest tool call without a result yet, else "think" (it is reading a result
    or writing). ASKING: that call is a question card waiting for the user, or the turn is
    over and its next-step box asked a question. ENDED: the last message ended the turn (or
    the Stop hooks ran: older Claude apps end a turn on the box itself), or the user stopped
    it (no summary written yet, or none coming). None when unreadable. Never raises."""
    lines = _tail_lines(path, tail)
    if lines is None:
        return None
    answered, saw, over = set(), False, False
    for raw in reversed(lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("type") == "system" and e.get("subtype") in TURN_ENDS and not saw:
            over = True                              # written once the turn was over
            continue
        msg = e.get("message")
        if not isinstance(msg, dict) or e.get("isSidechain"):
            continue
        content = msg.get("content")
        blocks = [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []
        if over:                                     # over: did its next-step box ask something?
            if e.get("type") == "user" and not any(c.get("type") == "tool_result" for c in blocks):
                return ENDED                         # the turn's first message: it did not
            asked = _box_ask(blocks) if e.get("type") == "assistant" else None
            if asked is not None:
                return ASKING if asked else ENDED
            continue
        saw = True
        if e.get("type") == "user":
            results = [c.get("tool_use_id") for c in blocks if c.get("type") == "tool_result"]
            if _interrupted(blocks, content):
                return ENDED                         # the user stopped it
            if not results:
                return "think"                       # the user (or a note) wrote: it is starting
            answered.update(results)
        elif e.get("type") == "assistant":
            calls = [c for c in blocks if c.get("type") == "tool_use" and isinstance(c.get("name"), str)
                     and not c["name"].startswith(QUIET_TOOLS)]
            pending = [c for c in calls if c.get("id") not in answered]
            if pending:
                name = pending[-1]["name"]
                return ASKING if name in ASK_TOOLS else activity_kind(name, pending[-1].get("input"))
            if msg.get("stop_reason") == "end_turn":
                over = True                          # it ended: on a question?
                continue
            if not any(c.get("type") == "tool_use" for c in blocks):
                return "think"                       # it is writing
                                                     # an answered call: an earlier one may still run
    if over:
        return ENDED
    return "think" if saw else None                  # every call answered: it is reading the results


def _box_ask(blocks) -> bool | None:
    """This assistant message called the next-step box: with a question (True) or not
    (False); None: it did not call it."""
    box = [c for c in blocks if c.get("type") == "tool_use" and c.get("name") == BOX_TOOL]
    if not box:
        return None
    args = box[-1].get("input") if isinstance(box[-1].get("input"), dict) else {}
    ask = args.get("ask")
    return isinstance(ask, str) and bool(ask.strip())


QUESTION_MAX = 200                                      # a question longer than this is cut
CHOICE_MAX = 40                                         # ... an answer's words
CHOICES_MAX = 6                                         # ... the answers kept
BOX_ACTIONS = {"commit": "Commit", "create_pr": "Create PR", "merge": "Merge", "verify": "Check it",
               "fix_ci": "Fix CI", "address_comments": "Address comments", "resolve_conflicts": "Resolve conflicts",
               "archive": "Archive", "new_session": "New session"}


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _card_question(args) -> tuple | None:
    """(question, answers) of a question card: its first question and that question's options."""
    qs = [q for q in (args.get("questions") or []) if isinstance(q, dict) and isinstance(q.get("question"), str)] \
        if isinstance(args, dict) else []
    if not qs:
        return None
    text = _cut(qs[0]["question"], QUESTION_MAX)
    if len(qs) > 1:
        text += f" (+{len(qs) - 1} more question{'s' if len(qs) > 2 else ''})"
    options = qs[0].get("options") if isinstance(qs[0].get("options"), list) else []
    labels = [_cut(o["label"], CHOICE_MAX) for o in options if isinstance(o, dict) and isinstance(o.get("label"), str)]
    return text, tuple(labels[:CHOICES_MAX])


def _box_question(args) -> tuple | None:
    """(question, answers) of the next-step box: its "ask" and its buttons; None without an ask."""
    ask = args.get("ask") if isinstance(args, dict) else None
    if not isinstance(ask, str) or not ask.strip():
        return None
    labels = []
    for a in args.get("actions") or [] if isinstance(args.get("actions"), list) else []:
        if not isinstance(a, dict):
            continue
        words = BOX_ACTIONS.get(a.get("action")) if a.get("action") else a.get("label")
        if isinstance(words, str) and words.strip():
            labels.append(_cut(words, CHOICE_MAX))
    return _cut(ask, QUESTION_MAX), tuple(labels[:CHOICES_MAX])


def chat_question(path: str, tail: int = 262144) -> tuple | None:
    """(question, answers) Claude asked in the latest turn of a chat, from the end of its
    transcript: a question card still waiting for an answer (its first question and that
    question's options), a plan waiting for approval, or the question of the next-step box
    and its buttons. None when that turn asked none, or it cannot be read. Never raises."""
    lines = _tail_lines(path, tail)
    if lines is None:
        return None
    answered = set()
    for e in _entries(lines):
        blocks = _blocks(e)
        if e.get("type") == "user":
            results = [c.get("tool_use_id") for c in blocks if c.get("type") == "tool_result"]
            if not results:
                return None                          # the turn's first message: it asked nothing
            answered.update(results)
        elif e.get("type") == "assistant":
            for c in reversed([c for c in blocks if c.get("type") == "tool_use"]):
                name, args = c.get("name"), c.get("input")
                if name == "AskUserQuestion" and c.get("id") not in answered:
                    return _card_question(args)
                if name == "ExitPlanMode" and c.get("id") not in answered:
                    plan = args.get("plan") if isinstance(args, dict) and isinstance(args.get("plan"), str) else ""
                    first = next((ln.strip("# ").strip() for ln in plan.splitlines() if ln.strip("# ").strip()), "")
                    return _cut(f"Approve the plan: {first}" if first else "Approve the plan?", QUESTION_MAX), ()
                if name == BOX_TOOL:
                    return _box_question(args)       # the box ends the turn: its question, or none
    return None


STUCK_ERRORS = 3                # the same error this many times in a row: the chat looks stuck


def _result_text(c: dict) -> str:
    content = c.get("content")
    if isinstance(content, list):
        content = " ".join(x.get("text", "") for x in content if isinstance(x, dict) and isinstance(x.get("text"), str))
    return re.sub(r"\d+", "#", " ".join(content.split()))[:300] if isinstance(content, str) else ""


def same_errors(path: str, tail: int = 65536) -> int:
    """How many of the latest tool results of a chat's current turn failed with the same
    error (digits aside), in a row; 0 when the latest one did not fail. Never raises."""
    lines = _tail_lines(path, tail)
    first, n = None, 0
    for e in _entries(lines or []):
        if e.get("type") != "user":
            continue
        results = [c for c in _blocks(e) if c.get("type") == "tool_result"]
        if not results:
            break                                    # the turn's first message
        for c in reversed(results):
            text = _result_text(c)
            if c.get("is_error") is not True or (first is not None and text != first):
                return n
            first, n = text, n + 1
    return n


def with_questions(waiting, sessions, *, find=find_transcript, read=chat_question, mtime=None,
                   cache: dict | None = None) -> list:
    """These waiting chats, each one of this computer that needs an answer with the question
    Claude asked and its answers (chat_question). `cache` (a dict kept from one call to the
    next: {path: (mtime, question)}): each transcript read again only once it changed."""
    mtime = mtime or _mtime_ms
    cli = {s.desktop_id: s.cli_id for s in sessions if s.cli_id}
    out, looked = [], set()
    for w in waiting:
        path = find(cli[w.desktop_id]) if w.kind == KIND_NEEDS_YOU and w.source is None \
            and w.desktop_id in cli else None
        if path:
            looked.add(path)
            written = mtime(path)
            hit = cache.get(path) if cache is not None else None
            if hit is not None and hit[0] == written:
                q = hit[1]
            else:
                q = read(path)
                if cache is not None:
                    cache[path] = (written, q)
            if q:
                w = replace(w, question=q[0], choices=tuple(q[1]))
        out.append(w)
    if cache is not None:
        for path in set(cache) - looked:
            del cache[path]
    return out


def _mtime_ms(path: str) -> int:
    try:
        return int(os.path.getmtime(path) * 1000)
    except OSError:
        return 0


STUCK_MAX_MS = 24 * H          # silent longer than this: an old turn left hanging, not one to flag
STUCK_QUIET = "Nothing new in it for a while"
STUCK_COMMAND = "A command runs long, or waits for your OK"
STUCK_REPEAT = "The same error {} times in a row"


def with_transcripts(sessions, now_ms: int, *, find=find_transcript, read=chat_activity, mtime=_mtime_ms,
                     looks: dict | None = None, old_ms: int = 0, stuck_ms: int = 0, errors=same_errors) -> list:
    """Each chat whose turn looks running, checked against the end of its transcript (Claude
    writes it at every step, the session file now and then): a turn that ended or was
    stopped is not running; one waiting on a question card needs the user; one still going
    keeps running, its last step counted as activity (a long build stays "working"), with
    what it is doing (`doing`). Others as they are. Chats active within LIVE_LOOK_MS; with
    `looks` (a dict kept from one call to the next: {path: (mtime, kind)}, each transcript
    read again only once it changed), also those up to `old_ms` old: a turn that ended
    without a summary otherwise stays "running", on no list, forever. With stuck_ms, a
    running turn that wrote nothing for that long (up to STUCK_MAX_MS; a helper or a long
    job: LONG_CALL_MS at least), or whose latest STUCK_ERRORS results failed the same way,
    waits on the user as KIND_STUCK. Never raises."""
    out, looked = [], set()
    for s in sessions:
        age = now_ms - s.activity_ms
        if s.running and s.cli_id and (age <= LIVE_LOOK_MS or (looks is not None and age <= old_ms)):
            path = find(s.cli_id)
            written = mtime(path) if path else 0
            hit = looks.get(path) if looks is not None and path else None
            if hit is not None and hit[0] == written and len(hit) == 3:
                kind, errs = hit[1], hit[2]
            else:
                kind = read(path) if path else None
                errs = errors(path) if stuck_ms and path and kind not in (None, ENDED, ASKING) else 0
                if looks is not None and path:
                    looks[path] = (written, kind, errs)
            looked.add(path)
            if kind == ENDED:
                s = replace(s, running=False)
            elif kind == ASKING:
                s = replace(s, running=False, waiting=Waiting(
                    s.desktop_id, s.title, s.cwd, KIND_NEEDS_YOU, max(s.activity_ms, written),
                    "Claude asked you a question in this chat"))
            elif kind is not None:
                last = max(s.activity_ms, written)
                s = replace(s, activity_ms=last, doing=kind if kind in ACTIVITIES else None)
                quiet = now_ms - last
                why = None
                if stuck_ms and errs >= STUCK_ERRORS:
                    why = STUCK_REPEAT.format(errs)
                elif stuck_ms and quiet <= STUCK_MAX_MS and quiet >= (
                        max(stuck_ms, LONG_CALL_MS) if kind in ("wait", "agents") else stuck_ms):
                    why = STUCK_COMMAND if kind in ("build", "shell") else STUCK_QUIET
                if why:
                    s = replace(s, running=False, waiting=Waiting(s.desktop_id, s.title, s.cwd, KIND_STUCK, last, why))
        out.append(s)
    if looks is not None:
        for path in set(looks) - looked:             # chats no longer running: forget them
            del looks[path]
    return out


def fold_handed(items, listed) -> list:
    """`items` without the chats that only passed their work on (KIND_HANDED) to a chat that
    is listed somewhere (`listed`: ids in the list, pinned, gone quiet or marked done): that
    chat stands for them, and the ones started above it show as a grey line over it. A
    hand-off whose work went to a chat listed nowhere keeps its row: the only way to it."""
    return [w for w in items if not (w.kind == KIND_HANDED and w.to and w.to[0] != w.desktop_id
                                     and w.to[0] in listed)]


def with_paths(waiting, sessions) -> list:
    """These waiting chats, each with the chats it was started from (path, top one first),
    from every scanned session, archived ones included (a parent stays a parent)."""
    by_id = {s.desktop_id: s for s in sessions}
    out = []
    for w in waiting:
        path, seen = [], {w.desktop_id}
        s = by_id.get(w.desktop_id)
        parent = s.parent if s else None
        while parent and parent not in seen and len(path) < 8:
            seen.add(parent)
            p = by_id.get(parent)
            path.append((parent, p.title if p else None))
            parent = p.parent if p else None
        out.append(replace(w, path=tuple(reversed(path))) if path else w)
    return out


def _waiting(sid: str, data: dict) -> Waiting | None:
    activity = _int(data.get("lastActivityAt"))
    user = _int(data.get("latestUserFrameAt")) or 0
    if activity is None or user >= activity:
        return None             # nothing yet, or the user has just answered
    title = data.get("title") if isinstance(data.get("title"), str) else None
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    last = data.get("lastAssistantUuid")
    turn = last if isinstance(last, str) and last else None
    if data.get("interruptedAwaitingPerson") is not None:
        return Waiting(sid, title, cwd, KIND_NEEDS_YOU, activity, None, turn=turn)
    summary = data.get("postTurnSummary")
    if not isinstance(summary, dict):
        return None
    kind = STATUS_KINDS.get(summary.get("status_category"))
    if kind is None or not last or summary.get("summarizes_uuid") != last:
        return None             # running, or the summary is about an older turn
    if kind == KIND_FINISHED:
        if (_int(data.get("lastFocusedAt")) or 0) >= activity:
            return None         # finished, and opened since
        if data.get("scheduledTaskId") or data.get("lastTurnCutShort"):
            return None         # a scheduled run (never "opened"), or a turn cut short: cannot tell
        ask = summary.get("status_detail")                   # what it did, in one line
    else:
        ask = summary.get("needs_action")
    read = kind == KIND_REVIEW and (_int(data.get("lastFocusedAt")) or 0) >= activity   # opened since: reviewed
    return Waiting(sid, title, cwd, kind, activity, (ask.strip() or None) if isinstance(ask, str) else None,
                   turn=turn, read=read)


class SessionScanner:
    """mtime-keyed cache of the parsed session files."""

    def __init__(self, roots=None, max_age_days: float = 7):
        self._roots = roots
        self.max_age_ms = int(max_age_days * 24 * H)
        self._files: dict = {}
        self.all: list = []                    # every session, archived and older ones too (chat trees)
        self.stats: dict = read_stats([], 0)   # how the files read (read_problem), after each scan

    def scan(self, now_ms: int) -> list:
        """SessionMeta of every unarchived session active within max_age_days, once each
        (the newest file wins when a session is in two roots). Every session read, older
        and archived ones included, stays in self.all. Never raises."""
        seen = {}
        try:
            roots = self._roots if self._roots is not None else session_roots()
            for root in roots:
                for p in Path(root).glob("*/*/local_*.json"):
                    try:
                        mtime = p.stat().st_mtime
                        key = str(p)
                        prev = self._files.get(key)
                        if prev is not None and prev[0] == mtime:
                            seen[key] = prev
                            continue
                        try:
                            meta = parse_session(json.loads(p.read_text(encoding="utf-8-sig")))
                        except (OSError, ValueError):
                            meta = None
                        seen[key] = (mtime, meta)
                    except Exception:
                        continue
        except Exception:
            pass
        self._files = seen
        self.all = newest_per_id(seen.values(), lambda m: m.desktop_id)
        self.stats = read_stats(seen.values(), now_ms)
        recent = [v for v in seen.values() if now_ms - v[0] * 1000 <= self.max_age_ms]
        return [m for m in newest_per_id(recent, lambda m: m.desktop_id) if not m.archived]


# --------------------------------------------------------------------------- #
# Can it still read Claude's chats? (the session files are not a public interface)
# --------------------------------------------------------------------------- #
READ_WINDOW_MS = 7 * 24 * H     # read_stats looks at the session files changed in this window
READ_ENDED_MS = 15 * MIN        # a turn this quiet, Claude writing last: it ended, so it has its status
READ_MIN_ENDED = 3              # this many such chats, none with a status: the status moved
READ_MIN_UNSEEN = 2             # Code-tab transcripts with no session file: the folder moved
READ_UNSEEN_MS = 2 * H          # ... active in this window
READ_POLLS = 3                  # a problem counts once seen this many polls in a row (a file caught mid-write)
READ_LOOK_MS = 10 * MIN         # the transcripts are looked at this often at most
READ_UNREADABLE = "Claude's chat files changed: Claude Buddy can't read them"
READ_NO_STATUS = "Claude's chats no longer say which ones wait on you"
READ_UNKNOWN = "Claude gives a chat a state Claude Buddy doesn't know ({})"
READ_NOT_FOUND = "Claude Buddy can't find the chats Claude is working in"
READ_HINT = ("Most likely a Claude app update changed its files. Chats waiting on you may be missing "
             "until Claude Buddy is updated. Run it with --check for details.")


def read_stats(entries, now_ms: int) -> dict:
    """How the session files read, from (mtime in s, SessionMeta or None) pairs: "files" in all,
    "recent" of them changed in READ_WINDOW_MS, "readable" of those, "ended" chats among those
    whose turn ended over READ_ENDED_MS ago (Claude wrote last), "with_status" of those with an
    end-of-turn status, and "unknown": the statuses it does not know (STATUS_KINDS)."""
    s = {"files": 0, "recent": 0, "readable": 0, "ended": 0, "with_status": 0, "unknown": []}
    for mtime, meta in entries:
        s["files"] += 1
        if now_ms - mtime * 1000 > READ_WINDOW_MS:
            continue
        s["recent"] += 1
        if meta is None:
            continue
        s["readable"] += 1
        if meta.archived:
            continue
        if meta.status is not None and meta.status not in STATUS_KINDS and meta.status not in s["unknown"]:
            s["unknown"].append(meta.status)
        if meta.activity_ms > meta.turn_start_ms and now_ms - meta.activity_ms > READ_ENDED_MS:
            s["ended"] += 1
            s["with_status"] += meta.status is not None
    return s


def read_problem(stats: dict, unseen: int = 0) -> str | None:
    """Why Claude Buddy may be missing chats that wait on you, in one line, or None. From
    read_stats, and `unseen`: the Code-tab chats Claude works in that have no session file
    Claude Buddy reads (unseen_desktop_chats). Each one is what a Claude app update that
    changes the files looks like: they no longer read, the end-of-turn status moved or got
    new values, or the folder moved."""
    if stats["recent"] and not stats["readable"]:
        return READ_UNREADABLE
    if stats["ended"] >= READ_MIN_ENDED and not stats["with_status"]:
        return READ_NO_STATUS
    if stats["unknown"]:
        names = [u if re.fullmatch(r"[A-Za-z_]{1,32}", u) else "?" for u in stats["unknown"][:3]]
        return READ_UNKNOWN.format(", ".join(f"“{n}”" for n in names))
    if unseen >= READ_MIN_UNSEEN:
        return READ_NOT_FOUND
    return None


def _desktop_transcript(head: bytes) -> bool:
    """The first lines of a transcript say the Claude app wrote it (a Code-tab chat), not
    Claude Code in a terminal or a script."""
    for line in head.split(b"\n"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("entrypoint"):
            return d["entrypoint"] == "claude-desktop"
    return False


def unseen_desktop_chats(known, now_ms: int, *, dirs=None, within_ms: int = READ_UNSEEN_MS,
                         head: int = 16384) -> int:
    """How many Code-tab chats the Claude app worked in during the last `within_ms` (their
    transcripts, <dir>/<project>/<cli id>.jsonl) have no session file Claude Buddy read
    (`known`: their cli ids). Reads the first `head` bytes of those only. Never raises."""
    n = 0
    for d in dirs if dirs is not None else transcript_dirs():
        try:
            projects = [e.path for e in os.scandir(d) if e.is_dir()]
        except OSError:
            continue
        for project in projects:
            try:
                files = [e for e in os.scandir(project) if e.name.endswith(".jsonl")
                         and e.name[:-6] not in known and now_ms - e.stat().st_mtime * 1000 <= within_ms]
                for e in files:
                    with open(e.path, "rb") as f:
                        n += _desktop_transcript(f.read(head))
            except OSError:
                continue
    return n


class ReadCheck:
    """read_problem, steady: a problem counts once seen READ_POLLS polls in a row (a file
    caught mid-write is not one), and the transcripts (unseen_desktop_chats) are looked at
    every READ_LOOK_MS at most, counting only when two looks in a row agree. A fix shows at
    the next poll."""

    def __init__(self, *, dirs=None, polls: int = READ_POLLS, every_ms: int = READ_LOOK_MS):
        self.dirs, self.polls, self.every_ms = dirs, polls, every_ms
        self.problem: str | None = None
        self._last, self._count = None, 0
        self._looked, self._unseen, self._before = None, 0, 0

    def update(self, scanner, now_ms: int) -> str | None:
        try:
            if self._looked is None or now_ms - self._looked >= self.every_ms:
                self._looked = now_ms
                n = unseen_desktop_chats({m.cli_id for m in scanner.all if m.cli_id}, now_ms, dirs=self.dirs)
                self._unseen, self._before = min(n, self._before), n
            found = read_problem(scanner.stats, self._unseen)
        except Exception:
            found = None
        self._count = self._count + 1 if found == self._last else 1
        self._last = found
        if found is None or self._count >= self.polls:
            self.problem = found
        return self.problem


def newest_per_id(items, key) -> list:
    """One parsed session per id from (mtime, parsed or None) pairs: the newest file wins.
    Inside the MSIX package %APPDATA%\\Claude is a view of LocalCache, and an older
    non-Store install can leave a stale copy: either way one session sits in two roots."""
    best = {}
    for mtime, s in items:
        if s is not None and (key(s) not in best or mtime > best[key(s)][0]):
            best[key(s)] = (mtime, s)
    return [s for _t, s in best.values()]


def in_view(sessions) -> str | None:
    """desktop_id of the most recently focused session (the one on screen when Claude is in front)."""
    best = max(sessions, key=lambda s: s.last_focused_ms, default=None)
    return best.desktop_id if best is not None and best.last_focused_ms > 0 else None


def waiting_list(sessions, *, include_review: bool = True, now_ms: int | None = None,
                 max_age_days: float | None = None, include_finished: bool = True,
                 finished_max_age_h: float = 24) -> list:
    """Waiting sessions, oldest first; with now_ms and max_age_days, only those
    that started waiting within max_age_days, and finished ones within finished_max_age_h."""
    floor = now_ms - int(max_age_days * 24 * H) if now_ms is not None and max_age_days is not None else None
    done_floor = now_ms - int(finished_max_age_h * H) if now_ms is not None else None
    out = [s.waiting for s in sessions if s.waiting is not None
           and (include_review or s.waiting.kind != KIND_REVIEW)
           and (floor is None or s.waiting.since_ms >= floor)
           and (s.waiting.kind != KIND_FINISHED
                or (include_finished and (done_floor is None or s.waiting.since_ms >= done_floor)))]
    return sorted(out, key=lambda w: w.since_ms)


def actionable(waiting) -> list:
    """The chats that wait on the user (an answer or a review not read yet), not the
    finished ones."""
    return [w for w in waiting if w.kind in ACTIONABLE and not w.read]


def with_shared(local, shared, *, include_review: bool = True, now_ms: int | None = None,
                max_age_days: float | None = None) -> list:
    """This computer's waiting chats plus the other computers' (read_shared), filtered
    like waiting_list, oldest first."""
    floor = now_ms - int(max_age_days * 24 * H) if now_ms is not None and max_age_days is not None else None
    ids = {w.desktop_id for w in local}
    keep = [w for w in shared if w.desktop_id not in ids
            and (include_review or w.kind != KIND_REVIEW)
            and (floor is None or w.since_ms >= floor)]
    return sorted(list(local) + keep, key=lambda w: w.since_ms)


def deep_link(desktop_id: str) -> str:
    """Claude Desktop link that opens this session. Not code/needs-input: that one only
    knows sessions stuck on a tool permission and falls back to another session."""
    return f"claude://code/continue?session={quote(desktop_id, safe='')}&source=desktop_action"


def age_text(ms: int) -> str:
    """A duration that cannot be read as a clock time ("15 h 15" is 3:15 PM in French):
    '12 min', '9h', '15h 15m', '2 d'."""
    m = max(0, int(ms // MIN))
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m:02d}m" if m else f"{h}h"
    return f"{h // 24} d"


FRESH_MS = 15 * MIN                         # a chat waiting less than this is new: its time in its dot's colour
RECENT_MS = 2 * H                           # ... then light grey until this, then dim


def freshness(kind: str, read: bool, waited_ms: int) -> str:
    """"fresh" (new, and something for you: an answer, an unread review, a pin back),
    "recent" or "old": how a row's waiting time is drawn."""
    if kind in ACTIONABLE and not read and waited_ms < FRESH_MS:
        return "fresh"
    return "recent" if waited_ms < RECENT_MS else "old"


def since_text(since_ms: int, now_ms: int) -> str:
    """'since 14:32', 'since yesterday 22:10', 'since Mon 09:05': the clock time a chat
    started waiting, for a tooltip next to its age."""
    t, now = time.localtime(since_ms / 1000), time.localtime(now_ms / 1000)
    clock = time.strftime("%H:%M", t)
    days = (time.mktime(time.struct_time((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1)))
            - time.mktime(time.struct_time((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))) // 86400
    if days <= 0:
        return f"since {clock}"
    if days == 1:
        return f"since yesterday {clock}"
    return f"since {time.strftime('%a %d %b', t)} {clock}"


def label(w, limit: int = 60) -> str:
    folder = re.split(r"[\\/]", w.cwd.rstrip("\\/"))[-1] if w.cwd else ""   # Windows or macOS path, on either
    text = w.title or folder or "Untitled chat"
    return text if len(text) <= limit else text[:limit - 1] + "…"


def where(w) -> str:
    """' · Cloud PC' for a chat of the user's other computer, '' for this one's."""
    return f" · {w.source}" if w.source else ""


def toast_text(due, now_ms: int) -> tuple:
    """(head, body) of the reminder for these due sessions."""
    if len(due) == 1:
        w = due[0]
        head = {KIND_NEEDS_YOU: "Claude is waiting on you", KIND_DUE: "Back from your Desk",
                KIND_STUCK: "A Claude chat looks stuck"}.get(w.kind, "Claude: ready for your review")
        body = f"{label(w)} · {age_text(now_ms - w.since_ms)}{where(w)}"
        ask = w.question or w.needs_action
        if ask:
            body += "\n" + (ask if len(ask) <= 160 else ask[:159] + "…")
        if w.question and w.choices:
            body += "\n" + _cut(" · ".join(w.choices), 120)
    else:
        head = f"{len(due)} Claude chats are waiting on you"
        body = "\n".join(f"• {label(w, 48)} ({age_text(now_ms - w.since_ms)}{where(w)})" for w in due[:4])
        if len(due) > 4:
            body += f"\n+ {len(due) - 4} more"
    return head, body + "\nClick to open."


@dataclass(frozen=True)
class PanelRow:
    desktop_id: str
    kind: str
    title: str                   # memory only
    detail: str                  # the app's one-line ask, or what kind of wait it is
    age: str
    stale: bool                  # older than toast_max_age_h: listed, never popped up
    source: str | None = None    # the other computer it waits on, None: this one
    computer: str | None = None  # the computer it runs on, when the list spans several
    color: str | None = None     # that computer's tag colour
    depth: int = 0               # level in its chat tree (a chat started from another one: 1, 2, ...)
    client: str | None = None    # Time Tracker's client for this chat
    since: str = ""              # 'since 14:32': the clock time it started waiting (tooltip)
    to: str | None = None        # KIND_HANDED: the chat its work is in now, opened by a click
    activity: str | None = None  # KIND_WORKING: what it is doing (ACTIVITIES key)
    read: bool = False           # KIND_REVIEW, opened since: a ring, dim
    pinned: bool = False         # a Desk pin in the unfolded list: `age` is its day, `detail` its note
    fresh: str = "old"           # freshness(): how its waiting time is drawn
    hot: bool = True             # its chat tree has something for you: its computer's bar lights up
    choices: tuple = ()          # the answers Claude offered with its question (`detail`)


HANDED_STATE = {"working": "working now", KIND_NEEDS_YOU: "needs you there", KIND_REVIEW: "to review there",
                KIND_FINISHED: "finished there"}


def head_counts(waiting) -> list:
    """[(count, words, kind)] for the list's header, the urgent ones first:
    (2, "need you", KIND_NEEDS_YOU), (1, "looks stuck", KIND_STUCK), (1, "to review", KIND_REVIEW), (1, "back", KIND_DUE),
    (1, "working", KIND_WORKING), (2, "finished", KIND_FINISHED); empty when nothing waits."""
    n = {k: 0 for k in (KIND_NEEDS_YOU, KIND_STUCK, KIND_REVIEW, KIND_DUE, KIND_WORKING, KIND_FINISHED)}
    for w in waiting:
        if w.kind in n and not (w.kind == KIND_REVIEW and w.read):
            n[w.kind] += 1
    words = {KIND_NEEDS_YOU: "needs you" if n[KIND_NEEDS_YOU] == 1 else "need you",
             KIND_STUCK: "looks stuck" if n[KIND_STUCK] == 1 else "look stuck", KIND_REVIEW: "to review",
             KIND_DUE: "back", KIND_WORKING: "working", KIND_FINISHED: "finished"}
    return [(c, words[k], k) for k, c in n.items() if c]


def panel_head(waiting, paused: bool = False) -> str:
    """'Claude: 3 need you, 1 to review, 1 back from Desk · 1 working · 2 finished' (the panel
    header and its collapsed pill). A chat that handed its work on is not counted: the chat
    it went to is."""
    need = sum(1 for w in waiting if w.kind == KIND_NEEDS_YOU)
    review = sum(1 for w in waiting if w.kind == KIND_REVIEW and not w.read)
    due = sum(1 for w in waiting if w.kind == KIND_DUE)
    stuck = sum(1 for w in waiting if w.kind == KIND_STUCK)
    busy = sum(1 for w in waiting if w.kind == KIND_WORKING)
    finished = sum(1 for w in waiting if w.kind == KIND_FINISHED)
    parts = ([f"{need} need{'s' if need == 1 else ''} you"] if need else []) + \
            ([f"{stuck} look{'s' if stuck == 1 else ''} stuck"] if stuck else []) + \
            ([f"{review} to review"] if review else []) + ([f"{due} back from Desk"] if due else [])
    text = ", ".join(parts) or ("" if finished or busy else "nothing waiting")
    for n, what in ((busy, "working"), (finished, "finished")):
        if n:
            text += (" · " if text else "") + f"{n} {what}"
    return "Claude: " + text + (" (reminders paused)" if paused else "")


def _tree_order(members) -> list:
    """[(desktop_id, depth)] of one chat tree, parents before their children and the most
    urgent branch first (members come in urgency order); ancestors that are not waiting
    included, so the tree reads like Claude's sidebar."""
    root = members[0].path[0][0] if members[0].path else members[0].desktop_id
    kids: dict = {}
    for m in members:
        chain = [i for i, _t in m.path] + [m.desktop_id]
        for a, b in zip(chain, chain[1:]):
            if b not in kids.setdefault(a, []):
                kids[a].append(b)
    out, seen = [], set()

    def walk(node, depth):
        if node in seen:
            return
        seen.add(node)
        out.append((node, depth))
        for k in kids.get(node, []):
            walk(k, depth + 1)
    walk(root, 0)
    return out


def _children(tree, j: int) -> int:
    """How many chats sit right under tree[j] in a _tree_order list."""
    depth, n = tree[j][1], 0
    for _node, d in tree[j + 1:]:
        if d <= depth:
            break
        n += d == depth + 1
    return n


def panel_rows(waiting, now_ms: int, *, stale_after_h: float = 12, limit: int = 8,
               here: str | None = None, colors: dict | None = None) -> tuple:
    """(rows, how many waiting chats did not fit) for the panel in the top-right corner:
    newest first, the finished ones last, and a chat started from another one under it,
    indented (`depth`), as in Claude's sidebar; an ancestor that is not waiting shows as a
    grey "group" row. `here`: this computer's label when the list spans several computers
    (sync on): every row then names the computer it runs on, with that computer's colour."""
    ordered = sorted(waiting, key=lambda w: (w.kind == KIND_FINISHED, -w.since_ms))
    groups: dict = {}
    for w in ordered:                                # one group per tree, in urgency order
        groups.setdefault(w.path[0][0] if w.path else w.desktop_id, []).append(w)
    rows, shown = [], 0
    for members in groups.values():
        by_id = {m.desktop_id: m for m in members}
        titles = {i: t for m in members for i, t in m.path}
        tree = _tree_order(members) if len(members) > 1 or members[0].path else [(members[0].desktop_id, 0)]
        hot = any(m.kind in ACTIONABLE and not m.read for m in members)
        shifts: list = []                            # [(depth of a merged line's last chat, levels saved)]
        i = 0
        while i < len(tree) and len(rows) < limit:
            node, depth = tree[i]
            while shifts and shifts[-1][0] >= depth:
                shifts.pop()
            shift = shifts[-1][1] if shifts else 0
            w = by_id.get(node)
            src = (w or members[0]).source
            computer = (src or here) if here else None
            color = computer_color(computer, (colors or {}).get(computer)) if computer else None
            if w is None:                            # ancestors with nothing for you: one grey line
                j = i                                # "A › B" while each has one chat under it, no more
                while (j + 1 < len(tree) and by_id.get(tree[j + 1][0]) is None
                       and _children(tree, j) == 1):
                    j += 1
                chain = [n for n, _d in tree[i:j + 1]]
                rows.append(PanelRow(node, KIND_GROUP, " › ".join(titles.get(n) or "Earlier chat" for n in chain),
                                     "", "", True, src, computer, color, depth - shift, hot=hot))
                if j > i:
                    shifts.append((tree[j][1], shift + j - i))
                i = j + 1
                continue
            i += 1
            depth -= shift
            if w.kind == KIND_HANDED and w.to:       # its work is in another chat: say which
                state = HANDED_STATE.get(w.to[2])
                detail = f"→ {w.to[1] or 'another chat'}" + (f" · {state}" if state else "")
            elif w.kind == KIND_WORKING and w.activity in ACTIVITIES:
                detail = ACTIVITIES[w.activity][1]
            elif w.read:
                detail = "Read · ✓ when you are done with it"
            else:
                detail = w.question or w.needs_action or {KIND_NEEDS_YOU: "Waiting for your answer",
                                            KIND_STUCK: "Looks stuck",
                                            KIND_REVIEW: "Ready for your review",
                                            KIND_FINISHED: "Finished, not opened yet",
                                            KIND_WORKING: "Working now",
                                            KIND_DUE: "Back from your Desk"}.get(w.kind, "")
            if w.source and computer is None:
                detail = f"{w.source} · {detail}"
            waited = now_ms - w.since_ms
            rows.append(PanelRow(w.desktop_id, w.kind, label(w, 80), detail,
                                 "now" if waited < MIN else age_text(waited),
                                 w.kind in (KIND_FINISHED, KIND_HANDED) or w.read or waited > stale_after_h * H,
                                 w.source, computer, color, depth, w.client, since_text(w.since_ms, now_ms),
                                 w.to[0] if w.kind == KIND_HANDED and w.to else None, w.activity, w.read,
                                 fresh=freshness(w.kind, w.read, waited), hot=hot,
                                 choices=w.choices if w.question and w.kind == KIND_NEEDS_YOU else ()))
            shown += 1
    return rows, max(0, len(waiting) - shown)


def computer_color(label: str, override: str | None = None) -> str:
    """A computer's tag colour: its own setting ("#rrggbb"), else Cloud PC green, Mac
    violet, else one picked from its name, the same on every computer."""
    if isinstance(override, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", override):
        return override
    if label in COMPUTER_COLORS:
        return COMPUTER_COLORS[label]
    return OTHER_COLORS[int(hashlib.sha256(label.encode("utf-8")).hexdigest(), 16) % len(OTHER_COLORS)]


# --------------------------------------------------------------------------- #
# Panel position: top-right by default, or where the user dragged it
# --------------------------------------------------------------------------- #
def panel_anchor(x: int, y: int, w: int, screen) -> dict:
    """Anchor of a panel dropped at (x, y), w wide, on screen (sx, sy, sw, sh):
    its nearer side, so folding and unfolding keep that edge in place."""
    sx, _sy, sw, _sh = screen
    right = x + w / 2 >= sx + sw / 2
    return {"x": x + w if right else x, "y": y, "side": "right" if right else "left"}


USUAL_TAU_S = 8 * 3600          # the usual number of chats waiting for you: about the last working day's
USUAL_STEP_MAX_S = 120          # ... counting only time watched (asleep or closed does not count)


def update_usual(usual, n: int, dt_s: float, *, tau_s: float = USUAL_TAU_S,
                 step_max_s: float = USUAL_STEP_MAX_S) -> float:
    """The usual number of chats waiting for you, moved toward n after dt_s seconds of
    watching: an average that slowly forgets (about the last working day). None (no
    history yet): n."""
    if not isinstance(usual, (int, float)):
        return float(n)
    dt = min(max(dt_s, 0.0), step_max_s)
    return usual + (n - usual) * (1 - math.exp(-dt / tau_s))


def busier_than_usual(n: int, usual, *, at_least: int = 3) -> bool:
    """At least `at_least` chats wait for you, and at least one more than usual."""
    return isinstance(usual, (int, float)) and n >= at_least and n >= usual + 1


def snap_side(x: int, w: int, screen, *, near: int) -> str | None:
    """"left" or "right" when a list w wide at x is within `near` pixels of that side of
    screen (sx, sy, sw, sh), or past it; else None."""
    sx, _sy, sw, _sh = screen
    if x <= sx + near:
        return "left"
    if x + w >= sx + sw - near:
        return "right"
    return None


def anchor_point(anchor: dict) -> tuple:
    """A point inside the anchored panel, to find which screen it is on."""
    return (anchor["x"] - 1 if anchor["side"] == "right" else anchor["x"], anchor["y"])


def panel_position(w: int, h: int, screen, anchor: dict | None, *, margin: int, top: int) -> tuple:
    """Top-left (x, y) of a w x h panel on screen (sx, sy, sw, sh), the area
    without the taskbar: the top-right corner (margin from the right, top from
    the top) with no anchor, else the anchored edge; always fully on the screen."""
    sx, sy, sw, sh = screen
    if anchor is None:
        x, y = sx + sw - w - margin, sy + top
    else:
        x = anchor["x"] - w if anchor["side"] == "right" else anchor["x"]
        y = anchor["y"]
    return max(sx, min(x, sx + sw - w)), max(sy, min(y, sy + sh - h))


def window_place(w: int, h: int, screen, near=None, *, gap: int = 12, room: int = 40) -> tuple:
    """(x, y, w, h) of a window opened from a menu (Settings, the Desk) on screen (sx, sy, sw,
    sh), the area without the taskbar: beside `near` (the list's (x, y, w, h)) when the list
    is on that screen, on the side with room for it, its top level with the list's; else in
    the middle of the screen. Never taller than the screen less `room`, always fully on it."""
    sx, sy, sw, sh = screen
    w, h = min(w, sw), min(h, max(200, sh - room))
    if near is not None and sx <= near[0] + near[2] // 2 < sx + sw and sy <= near[1] + near[3] // 2 < sy + sh:
        nx, ny, nw, _nh = near
        left, right = nx - gap - w, nx + nw + gap
        x = left if left >= sx or right + w > sx + sw and nx - sx > sx + sw - (nx + nw) else right
        y = ny
    else:
        x, y = sx + (sw - w) // 2, sy + (sh - h) // 2
    return max(sx, min(x, sx + sw - w)), max(sy, min(y, sy + sh - h)), w, h


def edge_line_rect(panel_y: int, screen, side: str, *, w: int, h: int) -> tuple:
    """(x, y, w, h) of the line the list leaves when it is tucked away (edge mode): against
    the `side` edge of screen (sx, sy, sw, sh: the area without the taskbar), level with
    the list's top, fully on the screen."""
    sx, sy, sw, sh = screen
    x = sx if side == "left" else sx + sw - w
    return x, max(sy, min(panel_y, sy + sh - h)), w, h


def load_panel_state(path=None) -> dict:
    """{"anchor": dict or None, "locked": bool, "mode": str or None, "hidden": bool, ...} from
    <data_dir>/claude_buddy_panel.json; a missing or malformed file is the default:
    top-right corner, not locked, the panel_mode setting, shown."""
    state = {"anchor": None, "locked": False, "mode": None, "dock": {}, "color": None, "hidden": False,
             "desk_open": False, "theme": None, "usual": None, "size": "normal"}
    try:
        with open(path or os.path.join(data_dir(), PANEL_FILE), encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    a = raw.get("anchor")
    if (isinstance(a, dict) and a.get("side") in ("left", "right")
            and all(_int(a.get(k)) is not None for k in ("x", "y"))):
        state["anchor"] = {"x": a["x"], "y": a["y"], "side": a["side"]}
    state["locked"] = raw.get("locked") is True
    mode = OLD_MODES.get(raw.get("mode"), raw.get("mode"))
    state["mode"] = mode if mode in PANEL_MODES else None
    dock = raw.get("dock")
    state["dock"] = {k: v for k, v in dock.items() if isinstance(k, str) and v in DOCK_EDGES} \
        if isinstance(dock, dict) else {}
    color = raw.get("color")
    state["color"] = color if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else None
    theme = raw.get("theme")
    state["theme"] = theme if isinstance(theme, str) and re.fullmatch(r"[a-z]{1,16}", theme) else None
    usual = raw.get("usual")
    state["usual"] = float(usual) if isinstance(usual, (int, float)) and not isinstance(usual, bool) \
        and 0 <= usual <= 1000 else None
    state["hidden"] = raw.get("hidden") is True
    state["desk_open"] = raw.get("desk_open") is True
    state["size"] = raw.get("size") if raw.get("size") in PANEL_SIZES else "normal"
    return state


def save_panel_state(state: dict, path=None) -> bool:
    """Write the panel state (no titles, only a position, a flag and the mode). Never raises."""
    path = path or os.path.join(data_dir(), PANEL_FILE)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"anchor": state.get("anchor"), "locked": bool(state.get("locked")),
                       "mode": state.get("mode") if state.get("mode") in PANEL_MODES else None,
                       "dock": {k: v for k, v in (state.get("dock") or {}).items() if v in DOCK_EDGES},
                       "color": state.get("color"), "hidden": bool(state.get("hidden")),
                       "desk_open": bool(state.get("desk_open")),
                       "theme": state.get("theme") if isinstance(state.get("theme"), str) else None,
                       "size": state.get("size") if state.get("size") in PANEL_SIZES else "normal",
                       "usual": round(state["usual"], 3) if isinstance(state.get("usual"), (int, float)) else None}, f)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Panel mode, and the current client (Time Tracker's current_client.json)
# --------------------------------------------------------------------------- #
def effective_mode(mode, platform: str | None = None) -> str:
    """The mode the panel can use here: docked is Windows only (on the Mac the menu bar
    is the docked form), ghost became edge, anything unknown is floating."""
    mode = OLD_MODES.get(mode, mode)
    if mode not in PANEL_MODES:
        return "floating"
    if mode == "docked" and (platform or sys.platform) != "win32":
        return "floating"
    return mode


def default_dock(screens) -> dict:
    """{screen name: edge} from [(name, width, height, primary)]: the primary screen only,
    on the right when it is landscape, on top when it is portrait (a monitor turned 90°)."""
    return {name: (("right" if w >= h else "top") if primary else "off") for name, w, h, primary in screens}


def dock_edges(screens, chosen: dict | None = None, configured: dict | None = None) -> dict:
    """The edge of each screen: picked in the strip's menu (`chosen`), else the dock_edges
    setting (`configured`), else default_dock."""
    edges = default_dock(screens)
    for name in edges:
        for source in (chosen or {}, configured or {}):
            if source.get(name) in DOCK_EDGES:
                edges[name] = source[name]
                break
    return edges


def strip_size(edge: str, scale: float = 1.0) -> int:
    """The strip's thickness in pixels: about 180 wide on a side, 28 tall on top or at the
    bottom, at 96 dpi; `scale` = the screen's dpi / 96."""
    return round((DOCK_SIDE_PX if edge in ("left", "right") else DOCK_LINE_PX) * max(1.0, scale))


def dock_rect(monitor, edge: str, size: int) -> tuple:
    """The strip's proposed (left, top, right, bottom) on a monitor (left, top, right,
    bottom), before Windows moves it off the taskbar and the other app bars (QUERYPOS)."""
    left, top, right, bottom = monitor
    return {"left": (left, top, left + size, bottom), "right": (right - size, top, right, bottom),
            "top": (left, top, right, top + size), "bottom": (left, bottom - size, right, bottom)}[edge]


def fit_rect(rect, edge: str, size: int) -> tuple:
    """The rectangle Windows returned from QUERYPOS, its thickness set back to `size` from
    the edge it sticks to (what SETPOS then gets)."""
    left, top, right, bottom = rect
    return {"left": (left, top, left + size, bottom), "right": (right - size, top, right, bottom),
            "top": (left, top, right, top + size), "bottom": (left, bottom - size, right, bottom)}[edge]


def _text(v) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def read_current(path=None, *, now_ms: int, stale_ms: int = CURRENT_STALE_MS) -> dict | None:
    """{"client", "app", "status", "today_seconds", "updated_ms", "chats"} from Time
    Tracker's current_client.json ("chats": {desktop_id: client}). None when missing,
    malformed, or older than stale_ms (Time Tracker is not running). Never raises."""
    try:
        with open(path or os.path.join(data_dir(), CURRENT_FILE), encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("status") not in CURRENT_STATUSES:
        return None
    updated = _int(raw.get("updated_ms"))
    if updated is None or now_ms - updated > stale_ms:
        return None
    chats = raw.get("chats") if isinstance(raw.get("chats"), dict) else {}
    return {"client": _text(raw.get("client")), "app": _text(raw.get("app")), "status": raw["status"],
            "today_seconds": max(0, _int(raw.get("today_seconds")) or 0), "updated_ms": updated,
            "chats": {k: _text(v) for k, v in chats.items() if isinstance(k, str) and _text(v)}}


def current_text(cur: dict) -> str:
    """'Contoso · 1h 25m today', or 'Private', 'Away', 'Paused': the header line of this computer."""
    if cur.get("status") in ("private", "away", "paused"):
        return cur["status"].capitalize()
    client = cur.get("client") or "No client"
    secs = cur.get("today_seconds") or 0
    return f"{client} · {age_text(secs * 1000)} today" if secs else client


def shared_current(cur: dict | None) -> dict | None:
    """What leaves this computer about its current client: the client, the app name and a
    status, never a window title nor today's time."""
    if cur is None:
        return None
    return {"client": cur.get("client"), "app": cur.get("app"), "status": cur["status"],
            "updated_ms": cur["updated_ms"]}


def remote_current(folder: str, machine: str, now_ms: int, *, stale_ms: int = SYNC_STALE_MS) -> list:
    """[(label, 'Internal · 1 min ago')] of the other computers that share a current
    client, leaving out a computer that is off (its file older than stale_ms). Never raises."""
    out = []
    for p, raw in _other_files(folder, machine):
        updated, cur = _int(raw.get("updated_ms")), raw.get("current")
        if updated is None or now_ms - updated > stale_ms or not isinstance(cur, dict):
            continue
        status, seen = cur.get("status"), _int(cur.get("updated_ms"))
        if status not in CURRENT_STATUSES or seen is None:
            continue
        what = status.capitalize() if status != "active" else (_text(cur.get("client")) or "No client")
        label = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label") else p.stem
        out.append((label, f"{what} · {age_text(now_ms - seen)} ago"))
    return sorted(out)


def remote_read_problems(folder: str, machine: str, now_ms: int, *, stale_ms: int = SYNC_STALE_MS) -> list:
    """[(label, read_problem text)] of the other computers that cannot read their Claude
    chats (their status "read"), leaving out a computer that is off. Never raises."""
    out = []
    for p, raw in _other_files(folder, machine):
        updated, status = _int(raw.get("updated_ms")), raw.get("status")
        if updated is None or now_ms - updated > stale_ms or not isinstance(status, dict):
            continue
        text = _text(status.get("read"))
        if text:
            label = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label") else p.stem
            out.append((label, text[:120]))
    return sorted(out)


def with_clients(waiting, chats: dict) -> list:
    """This computer's waiting chats, each with its client from Time Tracker (`chats`)."""
    return [replace(w, client=chats.get(w.desktop_id)) if chats.get(w.desktop_id) else w for w in waiting]


# --------------------------------------------------------------------------- #
# Done: a chat the user is finished with leaves the list until it ends a new turn
# --------------------------------------------------------------------------- #
def _done_state(raw) -> dict:
    """{"marks": {desktop_id: {"since", "turn", "at"}}, "cleared_ms": int,
    "later": {desktop_id: {"on", "at"[, "note", "wake", "title", "where"]}},
    "undone": {desktop_id: ms},
    "snooze": {desktop_id: {"since", "turn", "until", "at"[, "back"]}}} from parsed JSON;
    anything malformed is dropped."""
    state = {"marks": {}, "cleared_ms": 0, "later": {}, "undone": {}, "snooze": {}}
    if not isinstance(raw, dict):
        return state
    state["cleared_ms"] = _int(raw.get("cleared_ms")) or 0
    later = raw.get("later")
    for sid, v in (later.items() if isinstance(later, dict) else ()):
        if isinstance(sid, str) and isinstance(v, dict) and isinstance(v.get("on"), bool) and _int(v.get("at")):
            mark = {"on": v["on"], "at": v["at"]}
            for k in ("note", "title", "where"):
                if isinstance(v.get(k), str) and v[k].strip():
                    mark[k] = v[k].strip()[:PIN_TEXT_MAX]
            if _int(v.get("wake")):
                mark["wake"] = v["wake"]
            state["later"][sid] = mark
    undone = raw.get("undone")
    for sid, at in (undone.items() if isinstance(undone, dict) else ()):
        if isinstance(sid, str) and _int(at):
            state["undone"][sid] = at
    marks = raw.get("marks")
    for sid, m in (marks.items() if isinstance(marks, dict) else ()):
        if (isinstance(sid, str) and isinstance(m, dict)
                and _int(m.get("since")) is not None and _int(m.get("at")) is not None):
            turn = m.get("turn") if isinstance(m.get("turn"), str) and m.get("turn") else None
            state["marks"][sid] = {"since": m["since"], "turn": turn, "at": m["at"]}
    snooze = raw.get("snooze")
    for sid, m in (snooze.items() if isinstance(snooze, dict) else ()):
        if (isinstance(sid, str) and isinstance(m, dict) and _int(m.get("since")) is not None
                and _int(m.get("until")) is not None and _int(m.get("at")) is not None):
            turn = m.get("turn") if isinstance(m.get("turn"), str) and m.get("turn") else None
            state["snooze"][sid] = {"since": m["since"], "turn": turn, "until": m["until"], "at": m["at"]}
            if m.get("back") is True:
                state["snooze"][sid]["back"] = True
    return state


def load_done(path=None) -> dict:
    """This computer's done marks, from <data_dir>/claude_buddy_done.json; none when missing."""
    try:
        with open(path or os.path.join(data_dir(), DONE_FILE), encoding="utf-8-sig") as f:
            return _done_state(json.load(f))
    except (OSError, ValueError):
        return _done_state(None)


def save_done(state: dict, path=None) -> bool:
    """Write the done marks (ids and times, no titles). Never raises."""
    path = path or os.path.join(data_dir(), DONE_FILE)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def mark_done(state: dict, w, now_ms: int, *, keep_ms: int) -> None:
    """Mark the turn w waits on as done. Marks older than keep_ms go: the list drops
    such old waits anyway."""
    marks = {sid: m for sid, m in state["marks"].items() if now_ms - m["since"] <= keep_ms}
    marks[w.desktop_id] = {"since": w.since_ms, "turn": w.turn, "at": now_ms}
    state["marks"] = marks


def clear_done(state: dict, now_ms: int) -> None:
    """Bring every chat marked done back, also the marks of the user's other computers
    (effective_done drops the marks made before cleared_ms)."""
    state["marks"], state["cleared_ms"] = {}, now_ms


def undo_done(state: dict, desktop_id: str, now_ms: int) -> None:
    """Bring one chat marked done back, also where another computer marked it."""
    state["marks"].pop(desktop_id, None)
    undone = {sid: at for sid, at in state.get("undone", {}).items() if now_ms - at <= LATER_KEEP_MS}
    undone[desktop_id] = now_ms
    state["undone"] = undone


def effective_done(states) -> dict:
    """{desktop_id: [marks]} of this computer and the user's others (read_shared_done),
    without those made before the latest "bring them back" on any of them, all chats or
    that one."""
    cleared = max((s["cleared_ms"] for s in states), default=0)
    undone: dict = {}
    for s in states:
        for sid, at in s.get("undone", {}).items():
            undone[sid] = max(at, undone.get(sid, 0))
    out = {}
    for s in states:
        for sid, m in s["marks"].items():
            if m["at"] > max(cleared, undone.get(sid, 0)):
                out.setdefault(sid, []).append(m)
    return out


def recently_done(hidden, done: dict, now_ms: int, days: float = 7) -> list:
    """[(chat, ms it was marked done)] of the chats marked done within `days` (the Desk's
    "Done this week"), newest first."""
    out = []
    for w in hidden:
        at = max((m["at"] for m in done.get(w.desktop_id, ())), default=0)
        if at and now_ms - at <= days * 24 * H:
            out.append((w, at))
    return sorted(out, key=lambda x: -x[1])


def is_done(w, done: dict) -> bool:
    """w waits on a turn marked done: the same assistant turn, or one not newer than the
    mark (a chat of a computer that shares no turn id)."""
    return any((m["turn"] is not None and m["turn"] == w.turn) or w.since_ms <= m["since"]
               for m in done.get(w.desktop_id, ()))


def split_done(waiting, done: dict) -> tuple:
    """(shown, hidden), both in the given order."""
    return [w for w in waiting if not is_done(w, done)], [w for w in waiting if is_done(w, done)]


# --------------------------------------------------------------------------- #
# Snoozed: one chat off the list, the count and the pop-ups for a short while, on the turn
# it waits on. When the time is up it is back, with a pop-up at once; a new turn (the user
# answered, or Claude wrote again) ends the snooze. Kept with the done marks, so a restart
# and the user's other computers keep it too.
# --------------------------------------------------------------------------- #
SNOOZE_CHOICES = ((30, "Remind me in 30 min"), (60, "Remind me in 1 h"))
SNOOZE_KEEP_MS = 24 * H                      # a snooze over this long ago is dropped
SNOOZE_WAKE_MS = H                           # over this recently: its chat still pops up for it


def set_snooze(state: dict, w, until_ms: int, now_ms: int, *, back: bool = False) -> None:
    """Snooze the turn w waits on until until_ms, or bring it back now (back: no pop-up,
    and also where another computer snoozed it). The newest choice on any computer wins."""
    snooze = {sid: m for sid, m in state.get("snooze", {}).items()
              if now_ms - max(m["until"], m["at"]) <= SNOOZE_KEEP_MS}
    mark = {"since": w.since_ms, "turn": w.turn, "until": int(min(until_ms, now_ms) if back else until_ms),
            "at": now_ms}
    if back:
        mark["back"] = True
    snooze[w.desktop_id] = mark
    state["snooze"] = snooze


def effective_snoozes(states) -> dict:
    """{desktop_id: the newest snooze mark}, from this computer's and the user's others'."""
    latest: dict = {}
    for s in states:
        for sid, m in s.get("snooze", {}).items():
            if sid not in latest or m["at"] > latest[sid]["at"]:
                latest[sid] = m
    return latest


def snooze_of(w, snoozes: dict) -> dict | None:
    """The snooze mark on the turn w waits on (the same assistant turn, or one not newer
    than the mark, as for done); None when there is none or the chat has moved on."""
    m = snoozes.get(w.desktop_id)
    if m is None or m.get("back"):
        return None
    same = (m["turn"] is not None and m["turn"] == w.turn) or w.since_ms <= m["since"]
    return m if same and w.kind != KIND_WORKING else None


def split_snoozed(waiting, snoozes: dict, now_ms: int) -> tuple:
    """(shown, snoozed): the chats whose turn is snoozed until later than now_ms go."""
    def asleep(w):
        m = snooze_of(w, snoozes)
        return m is not None and now_ms < m["until"]
    return [w for w in waiting if not asleep(w)], [w for w in waiting if asleep(w)]


def snooze_text(w, snoozes: dict) -> str:
    """'back at 15:30' for a snoozed chat, '' for another."""
    m = snooze_of(w, snoozes)
    return "back at " + time.strftime("%H:%M", time.localtime(m["until"] / 1000)) if m else ""


# --------------------------------------------------------------------------- #
# The Desk. Pinned for later: a chat (and the chats under it) set aside, whatever it writes
# meanwhile, with a note and a wake-up time; when that time comes it is back in the list
# (KIND_DUE) until opened. Kept with the done marks, so the user's other computers follow.
# Gone quiet: waiting longer than quiet_after_days, untouched. Done this week.
# --------------------------------------------------------------------------- #
LATER_KEEP_MS = 30 * 24 * H
PIN_KEEP_MS = 180 * 24 * H                   # a pin still on, untouched this long, is dropped
PIN_TEXT_MAX = 200
WAKE_HOUR = 9                                # a wake-up day starts at 9:00, local time
WAKE_CHOICES = (("none", "No date"), ("tomorrow", "Tomorrow morning"), ("monday", "Monday morning"),
                ("week", "In a week"), ("date", "On a date…"))


def set_later(state: dict, desktop_id: str, on: bool, now_ms: int, *, note: str | None = None,
              wake: int | None = None, title: str | None = None, where: str | None = None) -> None:
    """Pin a chat for later (on), with an optional note, wake-up time, title and computer,
    or bring it back (off: also the time it was last brought back, for "gone quiet"). The
    newest choice on any computer wins. Choices older than a month go, pins after half a year."""
    later = {sid: v for sid, v in state.get("later", {}).items()
             if now_ms - v["at"] <= (PIN_KEEP_MS if v["on"] else LATER_KEEP_MS)}
    mark = {"on": bool(on), "at": now_ms}
    if on:
        for k, v in (("note", note), ("title", title), ("where", where)):
            if isinstance(v, str) and v.strip():
                mark[k] = v.strip()[:PIN_TEXT_MAX]
        if _int(wake):
            mark["wake"] = max(wake, now_ms)     # a day already begun: back in the list now
    later[desktop_id] = mark
    state["later"] = later


def effective_pins(states) -> dict:
    """{desktop_id: the newest pin mark, on or off}, from this computer's marks and the
    user's others'."""
    latest: dict = {}
    for s in states:
        for sid, v in s.get("later", {}).items():
            if sid not in latest or v["at"] > latest[sid]["at"]:
                latest[sid] = v
    return latest


def is_due(mark: dict, now_ms: int) -> bool:
    """A pin whose wake-up time has come."""
    return bool(mark.get("on") and mark.get("wake") and mark["wake"] <= now_ms)


def effective_later(states, now_ms: int | None = None) -> set:
    """Ids of the chats pinned for later (with now_ms: not those whose wake-up time came)."""
    return {sid for sid, v in effective_pins(states).items()
            if v["on"] and (now_ms is None or not is_due(v, now_ms))}


def back_times(pins: dict, now_ms: int) -> dict:
    """{desktop_id: when it was last brought back to the list}: unpinned, or woken up."""
    return {sid: (v["wake"] if is_due(v, now_ms) else v["at"]) for sid, v in pins.items()
            if not v["on"] or is_due(v, now_ms)}


def split_quiet(waiting, now_ms: int, after_days: float, back: dict | None = None,
                idle_after_h: float = 0) -> tuple:
    """(on the list, gone quiet): a chat with something for you (an answer, an unread
    review) goes quiet when it has waited longer than after_days, one with nothing for you
    (finished, read, its work passed on) after idle_after_h hours; counted from its turn's
    end, or from when it (or a chat it was started from) was brought back. A running chat
    never goes quiet. 0: never, for that kind."""
    back = back or {}

    def limit(w):
        days, hours = (after_days, 0) if w.kind in ACTIONABLE and not w.read else (0, idle_after_h)
        return int(days * 24 * H + hours * H)

    def touched(w):
        return max([w.since_ms, back.get(w.desktop_id, 0)] + [back.get(i, 0) for i, _t in w.path])
    quiet = [w for w in waiting if w.kind != KIND_WORKING and limit(w) and now_ms - touched(w) > limit(w)]
    return [w for w in waiting if w not in quiet], quiet


def due_rows(pins: dict, now_ms: int, waiting_by_id: dict, *, local_ids, include_remote: bool = True) -> list:
    """The pinned chats whose wake-up time came, as list rows (KIND_DUE, since = the wake-up
    time, the note as their ask), in place of what they wait on (waiting_by_id)."""
    out = []
    for sid, m in pins.items():
        if not is_due(m, now_ms):
            continue
        w, local = waiting_by_id.get(sid), sid in local_ids
        if not local and not include_remote:
            continue
        source = None if local else (m.get("where") or (w.source if w else None) or "other computer")
        out.append(Waiting(sid, m.get("title") or (w.title if w else None), w.cwd if w else None, KIND_DUE,
                           m["wake"], m.get("note") or "Back from your Desk", source, w.turn if w else None,
                           w.client if w else None, w.path if w else ()))
    return sorted(out, key=lambda w: w.since_ms)


@dataclass(frozen=True)
class DeskPin:
    desktop_id: str
    title: str                   # memory only
    note: str | None
    wake: int | None             # its wake-up time, None: no date
    at: int                      # when it was pinned
    kind: str | None             # the most urgent of its tree's waiting chats, None: none waiting
    source: str | None = None    # the other computer it runs on, None: this one


def desk_pins(pins: dict, now_ms: int, parked, *, titles: dict, local_ids, include_remote: bool = True) -> list:
    """The pinned chats not due yet, for the Desk: those with a wake-up time first (soonest
    first), then the others (newest pin first). `parked`: the waiting chats set aside by
    them (split_later); `titles`: {desktop_id: title} of this computer's chats."""
    order = (KIND_NEEDS_YOU, KIND_REVIEW, KIND_HANDED, KIND_FINISHED, KIND_WORKING)
    out = []
    for sid, m in pins.items():
        if not m["on"] or is_due(m, now_ms):
            continue
        local = sid in local_ids
        if not local and not include_remote:
            continue
        tree = [w for w in parked if w.desktop_id == sid or any(i == sid for i, _t in w.path)]
        kinds = {(KIND_REVIEW if w.read else w.kind) for w in tree}
        kind = next((k for k in order if k in kinds), None)
        own = next((w for w in tree if w.desktop_id == sid), None)
        title = m.get("title") or (label(own) if own else None) or titles.get(sid) or "Untitled chat"
        out.append(DeskPin(sid, title, m.get("note"), m.get("wake"), m["at"], kind,
                           None if local else (m.get("where") or (own.source if own else None) or "other computer")))
    return sorted(out, key=lambda p: (p.wake is None, p.wake or 0, -p.at))


def wake_time(choice: str, now_ms: int, date: tuple | None = None) -> int | None:
    """The wake-up time of a WAKE_CHOICES key, at WAKE_HOUR local time: "tomorrow", "monday"
    (the next Monday, a week on when today is one), "week" (7 days on), "date" ((y, m, d));
    None for "none" or anything else."""
    t = time.localtime(now_ms / 1000)
    if choice == "date" and date:
        y, mo, d = date
    elif choice in ("tomorrow", "monday", "week"):
        days = {"tomorrow": 1, "week": 7, "monday": (7 - t.tm_wday) or 7}[choice]
        y, mo, d = t.tm_year, t.tm_mon, t.tm_mday + days      # mktime carries the month over
    else:
        return None
    return int(time.mktime((y, mo, d, WAKE_HOUR, 0, 0, 0, 0, -1)) * 1000)


def wake_text(wake: int | None, now_ms: int) -> str:
    """'Wakes tomorrow 09:00', 'Wakes Mon 09:00', 'Wakes Tue 18 Nov', 'No date'."""
    if not wake:
        return "No date"
    t, now = time.localtime(wake / 1000), time.localtime(now_ms / 1000)
    days = (time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
            - time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))) // 86400
    clock = time.strftime("%H:%M", t)
    if days <= 0:
        return f"Wakes today {clock}"
    if days == 1:
        return f"Wakes tomorrow {clock}"
    if days < 7:
        return f"Wakes {time.strftime('%a', t)} {clock}"
    return f"Wakes {time.strftime('%a %d %b', t)}"


def desk_rows(pins, now_ms: int) -> list:
    """The Desk's pins (desk_pins) as rows of the unfolded list: the dot of what waits in
    its tree (a 📌 when nothing does), the note, and the day ('Mon 09:00', 'No date')."""
    return [PanelRow(p.desktop_id, p.kind or KIND_DUE, p.title, p.note or "No note",
                     wake_text(p.wake, now_ms).replace("Wakes ", "", 1), True, p.source, pinned=True)
            for p in pins]


def desk_head(pinned: int, quiet: int) -> str:
    """'Desk · 2 pinned · 3 gone quiet' (the line at the bottom of the list), 'Desk' when empty."""
    parts = ([f"{pinned} pinned"] if pinned else []) + ([f"{quiet} gone quiet"] if quiet else [])
    return " · ".join(["Desk"] + parts)


def focus_excess(waiting, limit: int) -> tuple | None:
    """(how many chat trees are in the list, (id, title) of the least recently active one)
    when there are more than `limit` (0: no limit); None otherwise. A chat tree is a chat
    and the chats started from it."""
    if not limit:
        return None
    trees: dict = {}
    for w in waiting:
        root = w.path[0] if w.path else (w.desktop_id, label(w))
        last, title = trees.get(root[0], (0, None))
        trees[root[0]] = (max(last, w.since_ms), title or (label(w) if not w.path else root[1]))
    if len(trees) <= limit:
        return None
    sid, (_last, title) = min(trees.items(), key=lambda kv: kv[1][0])
    return len(trees), (sid, title or "Untitled chat")


def is_later(w, later: set) -> bool:
    """w, or a chat it was started from, is set aside."""
    return w.desktop_id in later or any(i in later for i, _t in w.path)


def split_later(waiting, later: set) -> tuple:
    """(on the list, set aside), both in the given order."""
    return [w for w in waiting if not is_later(w, later)], [w for w in waiting if is_later(w, later)]


def is_elevated() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def open_link(url: str, *, elevated: bool | None = None, startfile=None, popen=None,
              platform: str | None = None) -> bool:
    """Open a claude:// link. From an elevated process (the tracker runs as admin) it goes
    through explorer.exe, which hands it to the user's own shell: Claude Desktop is never
    started elevated. The link is passed in quotes: unquoted, explorer.exe reads a link
    with a path or query (claude://code/continue?session=...) as a folder and opens
    Documents. A list argument does not quote it (no space in it). macOS: `open`."""
    try:
        if (platform or sys.platform) == "darwin":
            (popen or subprocess.Popen)(["open", url])
        elif is_elevated() if elevated is None else elevated:
            (popen or subprocess.Popen)('explorer.exe "%s"' % url.replace('"', "%22"))
        else:
            (startfile or os.startfile)(url)
        return True
    except (OSError, AttributeError):
        return False


def show_remote(*, platform: str | None = None, run=None) -> bool:
    """A chat of the user's other computer cannot be opened from here: on macOS, bring
    the Cloud PC's window (Windows App) to the front instead. False when there is none."""
    if (platform or sys.platform) != "darwin":
        return False
    for app in REMOTE_APPS:
        try:
            if (run or subprocess.run)(["open", "-a", app], capture_output=True, timeout=10).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


# --------------------------------------------------------------------------- #
# One list across the user's computers (opt-in: sync_dir)
# --------------------------------------------------------------------------- #
def machine_name(env=None) -> str:
    env = os.environ if env is None else env
    return env.get("COMPUTERNAME") or socket.gethostname().split(".")[0] or "computer"


def machine_label(name: str, platform: str | None = None) -> str:
    """How this computer shows on the others: 'Cloud PC' (Windows 365, CPC-...), 'Mac', or its name."""
    if name.upper().startswith("CPC-"):
        return "Cloud PC"
    return "Mac" if (platform or sys.platform) == "darwin" else name


def shared_file_name(machine: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", machine) + ".json"


class StatusShare:
    """This computer's waiting chats in <folder>/<machine>.json for the user's Claude
    Buddy on their other computers. Rewritten when the list changes, and every
    SYNC_HEARTBEAT_MS so they know this one is on. Never raises."""

    def __init__(self, folder: str, machine: str, label: str, *, titles: bool = True, color: str = ""):
        self.path = os.path.join(folder, shared_file_name(machine))
        self.machine, self.label, self.titles = machine, label, titles
        self.color = computer_color(label, color)
        self._sig = None
        self._written = 0

    def publish(self, local, now_ms: int, done: dict | None = None, status: dict | None = None,
                current: dict | None = None, input_ms: int | None = None) -> bool:
        """`done`: this computer's done marks, so the others hide those chats too.
        `status`: {"update": why, "problems": [...]}, so --check on the others shows why
        this one did not update (no titles in it). `current`: shared_current() of this
        computer (client, app, status); its time alone never forces a rewrite. `input_ms`:
        when it last had keyboard or mouse input (the phone alert: away from every computer);
        written with the rest, never a reason to rewrite."""
        items = [{"id": w.desktop_id, "kind": w.kind, "since_ms": w.since_ms, "turn": w.turn,
                  "title": w.title if self.titles else None,
                  "ask": w.needs_action if self.titles else None, "client": w.client,
                  "path": [[i, t if self.titles else None] for i, t in w.path],
                  "to": [w.to[0], w.to[1] if self.titles else None, w.to[2]] if w.to else None,
                  "activity": w.activity, "read": w.read,
                  "question": w.question if self.titles else None,
                  "choices": list(w.choices) if self.titles else []}
                 for w in local if w.source is None]
        done = done or _done_state(None)
        if not self.titles:                      # the pins' titles and notes stay on this computer
            done = dict(done, later={sid: {k: v for k, v in m.items() if k not in ("title", "note")}
                                     for sid, m in done.get("later", {}).items()})
        status = status or {}
        sig = json.dumps([items, done, status, {k: v for k, v in (current or {}).items() if k != "updated_ms"},
                          self.color], sort_keys=True)
        if sig == self._sig and now_ms - self._written < SYNC_HEARTBEAT_MS:
            return False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"machine": self.machine, "label": self.label, "version": VERSION,
                           "color": self.color, "updated_ms": now_ms, "waiting": items, "done": done,
                           "status": status, "current": current, "input_ms": input_ms}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            return False
        self._sig, self._written = sig, now_ms
        remove_own_copies(os.path.dirname(self.path), self.machine)
        return True


def _other_files(folder: str, machine: str):
    """(path, parsed dict) of the other computers' status files in <folder>: each named
    after the computer inside it, so a OneDrive conflict copy ("<name>-<device>.json")
    or any other JSON there is left out. Never raises."""
    try:
        files = [p for p in Path(folder).glob("*.json") if p.name != shared_file_name(machine)]
    except OSError:
        return
    for p in files:
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue                             # mid-sync, or not ours
        if (isinstance(raw, dict) and isinstance(raw.get("machine"), str)
                and shared_file_name(raw["machine"]) == p.name):
            yield p, raw


def remove_own_copies(folder: str, machine: str) -> list:
    """Delete OneDrive's conflict copies of this computer's status file (another name,
    this machine inside): stale, and only this computer writes that file. Never raises."""
    removed = []
    try:
        files = [p for p in Path(folder).glob("*.json") if p.name != shared_file_name(machine)]
    except OSError:
        return removed
    for p in files:
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict) and raw.get("machine") == machine:
                p.unlink()
                removed.append(p.name)
        except (OSError, ValueError):
            continue
    return removed


def shared_computers(folder: str, machine: str, now_ms: int) -> list:
    """(label, machine, version or None, ms since its last write, its status dict) of the
    user's other computers, for --check: which one runs an older Claude Buddy, and why it
    did not update ({"update": why, "problems": [...]}, empty before 1.3.2). Never raises."""
    out = []
    for p, raw in _other_files(folder, machine):
        updated = _int(raw.get("updated_ms"))
        if updated is None:
            continue
        label = raw.get("label") if isinstance(raw.get("label"), str) else p.stem
        name = raw.get("machine") if isinstance(raw.get("machine"), str) else p.stem
        version = raw.get("version") if isinstance(raw.get("version"), str) else None
        status = raw.get("status") if isinstance(raw.get("status"), dict) else {}
        out.append((label, name, version, now_ms - updated, status))
    return sorted(out, key=lambda c: c[:4])


def remote_inputs(folder: str, machine: str, now_ms: int, *, stale_ms: int = SYNC_STALE_MS) -> list:
    """[(when its file was written, when it last had input)] of the user's other computers
    that are on (a fresh file) and say so. Never raises."""
    out = []
    for _p, raw in _other_files(folder, machine):
        updated, seen = _int(raw.get("updated_ms")), _int(raw.get("input_ms"))
        if updated is not None and seen is not None and now_ms - updated <= stale_ms:
            out.append((updated, seen))
    return out


def shared_colors(folder: str, machine: str) -> dict:
    """{label: tag colour} of the user's other computers, as each one chose it. Never raises."""
    out = {}
    for p, raw in _other_files(folder, machine):
        label = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label") else p.stem
        out[label] = computer_color(label, raw.get("color"))
    return out


def read_shared_done(folder: str, machine: str) -> list:
    """The done marks of the user's other computers, however old their file: a mark
    still holds while that computer sleeps. Never raises."""
    return [_done_state(raw["done"]) for _p, raw in _other_files(folder, machine)
            if isinstance(raw.get("done"), dict)]


def read_shared(folder: str, machine: str, now_ms: int, *, stale_ms: int = SYNC_STALE_MS) -> list:
    """Waiting chats of the user's other computers, from <folder>/*.json: not this
    computer's file, not a file older than stale_ms (that computer is off). Never raises."""
    out = []
    for p, raw in _other_files(folder, machine):
        updated = _int(raw.get("updated_ms"))
        if updated is None or now_ms - updated > stale_ms or not isinstance(raw.get("waiting"), list):
            continue
        src = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label") else p.stem
        for it in raw["waiting"]:
            if not isinstance(it, dict):
                continue
            sid, kind, since = it.get("id"), it.get("kind"), _int(it.get("since_ms"))
            if not isinstance(sid, str) or kind not in SHARED_KINDS or since is None:
                continue
            title = it.get("title") if isinstance(it.get("title"), str) else None
            ask = it.get("ask") if isinstance(it.get("ask"), str) else None
            turn = it.get("turn") if isinstance(it.get("turn"), str) and it.get("turn") else None
            path = tuple((p[0], _text(p[1]) if len(p) > 1 else None) for p in (it.get("path") or [])
                         if isinstance(p, list) and p and isinstance(p[0], str))
            to = it.get("to")
            to = (to[0], _text(to[1]), to[2]) if (isinstance(to, list) and len(to) == 3 and isinstance(to[0], str)
                                                  and isinstance(to[2], str)) else ()
            if kind == KIND_HANDED and not to:
                continue
            activity = it.get("activity") if it.get("activity") in ACTIVITIES else None
            choices = tuple(c for c in it.get("choices") or [] if isinstance(c, str))[:CHOICES_MAX] \
                if isinstance(it.get("choices"), list) else ()
            out.append(Waiting(sid, title, None, kind, since, ask, src, turn, _text(it.get("client")), path, to,
                               activity, kind == KIND_REVIEW and it.get("read") is True,
                               _text(it.get("question")), choices))
    return out


# --------------------------------------------------------------------------- #
# Auto-update through the same folder (auto_update): <sync_dir>/app holds the newest
# version; a computer with an older one takes it, one with a newer one puts it there
# --------------------------------------------------------------------------- #
def version_tuple(v) -> tuple:
    """(1, 3, 0) from "1.3.0"; () for anything else, older than every version."""
    if not isinstance(v, str) or not re.fullmatch(r"\d+(\.\d+)*", v):
        return ()
    return tuple(int(x) for x in v.split("."))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bundle(raw) -> dict | None:
    """{"version", "files": {name: {"sha256", "text"}}} from a parsed update file, None when odd."""
    if not isinstance(raw, dict) or raw.get("kind") != UPDATE_KIND or not version_tuple(raw.get("version")) \
            or not isinstance(raw.get("files"), dict):
        return None
    files = raw["files"]
    out = {}
    for n in APP_FILES:
        f = files.get(n)
        if not (isinstance(f, dict) and isinstance(f.get("sha256"), str) and isinstance(f.get("text"), str)):
            return None
        out[n] = {"sha256": f["sha256"], "text": f["text"]}
    return {"version": raw["version"], "files": out}


def _why(e: OSError) -> str:
    return e.strerror or str(e)


def _read_update(folder: str) -> tuple:
    """(bundle or None, why) of <folder>/claude-buddy-update.json."""
    try:
        with open(os.path.join(folder, UPDATE_FILE), encoding="utf-8-sig") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None, "no version in the sync folder yet"
    except OSError as e:
        return None, f"{UPDATE_FILE} unreadable: {_why(e)}{_read_point(os.path.join(folder, UPDATE_FILE))}"
    except ValueError:
        return None, f"{UPDATE_FILE} not complete yet"
    b = _bundle(raw)
    return (b, "") if b else (None, f"{UPDATE_FILE} malformed")


def _read_point(path: str, chunk: int = 16384) -> str:
    """' (read stops at 16384 of 144412 bytes)': how far a plain read of a refused file
    gets, for the status (macOS: OneDrive may refuse a background process the part of a
    file not downloaded yet). Never raises."""
    got = 0
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            while True:
                data = f.read(chunk)
                if not data:
                    return f" (a second read worked: {got} of {size} bytes)"
                got += len(data)
    except OSError:
        try:
            return f" (read stops at {got} of {os.path.getsize(path)} bytes)"
        except OSError:
            return ""


def published_manifest(folder: str) -> dict | None:
    """{"version", "files": {name: sha256}} of the version in the sync folder, None when missing or odd."""
    b = _read_update(folder)[0]
    return {"version": b["version"], "files": {n: f["sha256"] for n, f in b["files"].items()}} if b else None


def publish_app(src_dir: str, folder: str, *, version: str = VERSION) -> bool:
    """Put this install's files in <folder>/claude-buddy-update.json for the user's other
    computers: one file next to the status files (a macOS background process may be
    refused a OneDrive subfolder), written whole then swapped in. Never raises."""
    try:
        files = {}
        for name in APP_FILES:
            with open(os.path.join(src_dir, name), "rb") as f:
                data = f.read()
            files[name] = {"sha256": _sha256(data), "text": data.decode("utf-8")}
        path = os.path.join(folder, UPDATE_FILE)
        os.makedirs(folder, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"kind": UPDATE_KIND, "version": version, "files": files}, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
        return True
    except (OSError, UnicodeDecodeError):
        return False


def check_update(folder: str, *, version: str = VERSION) -> tuple:
    """(bundle, "") when a newer version in the sync folder is ready to take: every file
    whole (its SHA-256) and valid Python. Else (None, why), in words for the log and the
    shared status file. The checksums catch a damaged or half-synced file, not a tampered
    folder: only the user's own folder belongs in sync_dir. Never raises."""
    b, why = _read_update(folder)
    if b is None:
        return None, why
    if version_tuple(b["version"]) <= version_tuple(version):
        return None, f"up to date ({version}, sync folder {b['version']})"
    why = _vet(b)
    return (None, why) if why else (b, "")


def _vet(b: dict) -> str:
    """"" when every file of the bundle is whole (its SHA-256) and valid Python, else why not."""
    for name, f in b["files"].items():
        data = f["text"].encode("utf-8")
        if _sha256(data) != f["sha256"]:
            return f"{b['version']} refused: {name} damaged (checksum)"
        try:
            compile(data, name, "exec")
        except (SyntaxError, ValueError):
            return f"{b['version']} refused: {name} is not valid Python"
    return ""


# --------------------------------------------------------------------------- #
# Auto-update from GitHub (update_repo): a git copy of the repo on this computer; its
# newest release tag vX.Y.Z (set once that version's tests passed on Windows and macOS)
# is the version to run. No sync folder in between, so nothing macOS can refuse.
# --------------------------------------------------------------------------- #
RELEASE_TAG = re.compile(r"v(\d+(?:\.\d+)*)")
VERSION_LINE = re.compile(r'^VERSION = "([^"]+)"', re.M)


def _git(repo: str, *args, run=None, timeout: int = 90):
    """git -C <repo> <args>, never asking for anything (no prompt, no sign-in window, no
    console window on Windows)."""
    exe = shutil.which("git") or ("/usr/bin/git" if sys.platform == "darwin" else "git")
    kw = {"capture_output": True, "timeout": timeout,
          "env": dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000                  # CREATE_NO_WINDOW
    return (run or subprocess.run)([exe, "-C", repo, *args], **kw)


def _last_line(data) -> str:
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data or "")
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[-1][:160] if lines else "no message"


def check_github(repo: str, *, version: str = VERSION, run=None) -> tuple:
    """(bundle, "") when the newest release tag of the GitHub repo cloned at <repo> is newer
    than this version and its three files are valid Python whose VERSION is the tag's.
    Else (None, why). Reads the tag's files straight from git: the clone's working copy is
    never changed. Never raises."""
    if not os.path.isdir(os.path.join(repo, ".git")):
        return None, f"no git copy of the repo at {repo}"
    try:
        f = _git(repo, "fetch", "--quiet", "--tags", "--force", "origin", run=run)
        if f.returncode != 0:
            return None, f"GitHub not reached: {_last_line(f.stderr)}"
        tags = _git(repo, "tag", "--list", "v*", run=run).stdout
        tags = (tags.decode("utf-8", "replace") if isinstance(tags, bytes) else tags or "").split()
        releases = [(version_tuple(m.group(1)), t) for t in tags for m in [RELEASE_TAG.fullmatch(t)] if m]
        if not releases:
            return None, "no release on GitHub yet"
        newest, tag = max(releases)
        name = ".".join(map(str, newest))
        if newest <= version_tuple(version):
            return None, f"up to date ({version}, GitHub {tag})"
        files = {}
        for n in APP_FILES:
            r = _git(repo, "show", f"{tag}:src/{n}", run=run)
            if r.returncode != 0:
                return None, f"{tag} refused: src/{n} missing"
            data = r.stdout if isinstance(r.stdout, bytes) else str(r.stdout).encode("utf-8")
            files[n] = {"sha256": _sha256(data), "text": data.decode("utf-8")}
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as e:
        return None, f"git failed: {e}"
    found = VERSION_LINE.search(files["claude_buddy.py"]["text"])
    if not found or found.group(1) != name:
        return None, f"{tag} refused: its claude_buddy.py says {found.group(1) if found else 'no VERSION'}"
    b = {"version": name, "files": files}
    why = _vet(b)
    return (None, why) if why else (b, "")


def version_text(status: str, checked_ms: int = 0, *, version: str = VERSION) -> str:
    """The last line of the right-click menus: 'Claude Buddy 1.12.1 · up to date (checked
    18:35)', or what stopped the last update check; the version alone before the first
    check (the tracker's built-in copy never checks)."""
    head = f"Claude Buddy {version}"
    if not status:
        return head
    if status.startswith("up to date"):
        return head + " · up to date" + (
            f" (checked {time.strftime('%H:%M', time.localtime(checked_ms / 1000))})" if checked_ms else "")
    if status.startswith(("updated ", "published ")):
        return head + " · " + status.split(" ")[0]
    return f"{head} · update check: {status if len(status) <= 60 else status[:59] + '…'}"


def pending_update(folder: str, *, version: str = VERSION) -> dict | None:
    """check_update's bundle, None when there is nothing to take."""
    return check_update(folder, version=version)[0]


def folder_problems(folder: str, machine: str) -> list:
    """The shared folder's files this computer cannot open, as "name: reason" (macOS:
    OneDrive can refuse a background process). Never raises."""
    try:
        paths = [p for p in Path(folder).glob("*.json") if p.name != shared_file_name(machine)]
    except OSError as e:
        return [f"{folder}: {_why(e)}"]
    out = []
    for p in paths:
        try:
            with open(p, "rb") as f:
                f.read(1)
        except OSError as e:
            out.append(f"{p.name}: {_why(e)}")
    return out


def apply_update(bundle: dict, install_dir: str) -> str:
    """Write a checked bundle (check_update) over this install, after a copy of the
    current files in <install_dir>/previous. Every new file is written beside its target
    first, then all are swapped in. "" when done, else why not. Never raises."""
    prev = os.path.join(install_dir, "previous")
    step = "previous/"
    try:
        os.makedirs(prev, exist_ok=True)
        for name in APP_FILES:
            if os.path.exists(os.path.join(install_dir, name)):
                with open(os.path.join(install_dir, name), "rb") as f:
                    old = f.read()
                with open(os.path.join(prev, name), "wb") as f:
                    f.write(old)
        for name in APP_FILES:
            step = name
            with open(os.path.join(install_dir, name + ".new"), "wb") as f:
                f.write(bundle["files"][name]["text"].encode("utf-8"))
        step = "the swap"
        for name in APP_FILES:
            os.replace(os.path.join(install_dir, name + ".new"), os.path.join(install_dir, name))
        return ""
    except (OSError, KeyError) as e:
        return f"{step}: {_why(e) if isinstance(e, OSError) else 'missing'}"


def remove_legacy_app_dir(folder: str) -> bool:
    """Delete <folder>/app, where 1.3.x put its updates (a macOS background process could
    not read it). Never raises."""
    legacy = os.path.join(folder, UPDATE_DIR)
    try:
        if not os.path.isdir(legacy):
            return False
        for name in os.listdir(legacy):
            os.remove(os.path.join(legacy, name))
        os.rmdir(legacy)
        return True
    except OSError:
        return False


def log_update(text: str, path=None) -> None:
    """One dated line in <data_dir>/claude_buddy_update.log (versions, a transcript the time
    log set aside, a poll that failed)."""
    try:
        with open(path or os.path.join(data_dir(), UPDATE_LOG), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def error_text(exc: BaseException) -> str:
    """'KeyError at claude_buddy_qt.py:238 tick > claude_buddy.py:512 scan': where an error
    came from, never its message (it can hold a chat's title or a path)."""
    frames = traceback.extract_tb(exc.__traceback__)[-4:]
    where = " > ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in frames)
    return f"{type(exc).__name__} at {where}" if where else type(exc).__name__


def relaunch(script: str, *, platform: str | None = None, env=None, popen=None) -> bool:
    """Start Claude Buddy again after an update; the caller then quits. macOS under its
    LaunchAgent: launchctl kickstart -k (launchd would kill a child of the old process), on
    the label it runs under (LAUNCH_LABEL, or an older install's "<...>.claudebuddy").
    Never raises."""
    env = os.environ if env is None else env
    popen = popen or subprocess.Popen
    try:
        if (platform or sys.platform) == "darwin":
            label = env.get("XPC_SERVICE_NAME") or ""
            if label == LAUNCH_LABEL or label.endswith(".claudebuddy"):
                popen(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"])
            else:
                popen([sys.executable, script], start_new_session=True)
        else:
            popen([sys.executable, script], creationflags=0x00000008 | 0x00000200,   # detached, own group
                  close_fds=True)
        return True
    except (OSError, AttributeError):
        return False


# --------------------------------------------------------------------------- #
# One reminder source: the tracker (integrated) or the standalone tray app
# --------------------------------------------------------------------------- #
def touch_claim(path) -> None:
    try:
        with open(path, "a", encoding="utf-8"):
            pass
        os.utime(path, None)
    except OSError:
        pass


def clear_claim(path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def claim_active(path, now_s: float, max_age_s: float) -> bool:
    """The tracker reminds: it touched the claim file within max_age_s."""
    try:
        return now_s - os.stat(path).st_mtime <= max_age_s
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Claude time log, read by Time Tracker in the background: one JSON line per stretch of a chat's
# work, and one per stretch a chat was on screen, appended to
# <Time Tracker's multi_pc_sync_path>/claude/<YYYY-MM-DD>_<computer>.jsonl (one writer per file).
# Ids, times, folders under Clients\ (plus the time_log_folders setting's), ticket numbers (only with
# the time_log_tickets setting's pattern) and tool kinds only: never a title, an ask or a prompt.
# Times come from the transcript, not from the poll.
# --------------------------------------------------------------------------- #
TIMELOG_SUBDIR = "claude"
TIMELOG_STATE = "claude_buddy_timelog.json"     # <data_dir>: how far each transcript was read
TIMELOG_VERSION = 1
RUN_GAP_MS = 10 * MIN            # quiet this long with no tool call running: the stretch is over
ENDED_GAP_MS = 1 * MIN           # ... a turn that ended: written this soon
TIMELOG_BACK_MS = 7 * 24 * H     # the first time: the stretches of the last 7 days
TIMELOG_READ_BYTES = 4 << 20     # transcript read per poll at most (a catch-up spreads over polls)
TIMELOG_BUDGET_S = 0.015         # ... and reading stops after this long: the list's glow never stutters
TIMELOG_RECENT_MS = 48 * H       # chats quiet for longer: their transcript is not looked at
TIMELOG_MAX_FAILS = 3            # a transcript failing this many polls in a row is set aside (logged once)
FOCUS_MIN_MS = 30 * 1000         # on screen for less: not written
FOCUS_GAP_MS = 2 * MIN           # no poll for this long (Claude closed, buddy stopped): the focus ended
TOOL_TICKETS_MAX = 3             # a tool call naming more tickets is a list, not the work
CLIENT_DIR_RE = re.compile(r"[\\/]Clients[\\/]+([^\\/\r\n\"'<>|*?`$]+?)(?=[\\/])", re.I)   # no ` or $: markdown, variables
TURN_ORIGINS = {"human": "you", "sdk": "chat", "peer": "chat", "task_notification": "auto", "scheduled": "scheduled"}
ORIGIN_KINDS = {"human": "you", "peer": "chat", "task-notification": "auto"}
_TS_RE = re.compile(rb'"timestamp"\s*:\s*"([^"]+)"')
_SDK_PY_RE = re.compile(rb'"entrypoint"\s*:\s*"sdk-py"')


def timelog_dir(setting: str = "", data: str | None = None) -> str | None:
    """Where the Claude time log goes: the time_log_dir setting, else <multi_pc_sync_path>/claude
    from Time Tracker's config.json when that folder exists; None: no log (no Time Tracker, or it
    shares nothing). Never raises."""
    if setting:
        return setting
    try:
        with open(os.path.join(data or data_dir(), "config.json"), encoding="utf-8-sig") as f:
            sync = json.load(f).get("multi_pc_sync_path")
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(sync, str) and sync.strip() and os.path.isdir(sync.strip()):
        return os.path.join(sync.strip(), TIMELOG_SUBDIR)
    return None


def _ts_ms(v) -> int | None:
    """Milliseconds of a transcript timestamp ("2026-10-30T18:02:11.123Z"), None when unreadable."""
    if not isinstance(v, str):
        return None
    try:
        return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms // 1000))


def turn_origin(d: dict) -> str:
    """Who started a turn: "you", "chat" (another chat started it or wrote to it), "auto" (a
    background task's notice) or "scheduled", from the transcript's turnOrigin / origin."""
    o = TURN_ORIGINS.get(d.get("turnOrigin"))
    if o:
        return o
    origin = d.get("origin")
    if isinstance(origin, dict):
        return ORIGIN_KINDS.get(origin.get("kind"), "auto")
    return "you"                                 # older transcripts: a plain user message is the user's


def ticket_re(pattern: str):
    """The compiled time_log_tickets pattern (a regular expression for your ticket numbers, its
    whole match is the number), None when empty or invalid: no tickets in the log. Never raises."""
    if not isinstance(pattern, str) or not pattern.strip():
        return None
    try:
        return re.compile(pattern.strip())
    except re.error:
        return None


def ticket_test(pattern: str, sample: str = "") -> tuple:
    """(ok, words) for the Settings window, as the ticket pattern is typed: whether
    time_log_tickets reads as a pattern, and what it finds in `sample` (an example the user
    types). Never raises."""
    if not isinstance(pattern, str) or not pattern.strip():
        return True, "No pattern: the time log notes no ticket numbers"
    try:
        rx = re.compile(pattern.strip())
    except re.error as e:
        return False, f"Not a pattern Claude Buddy can read ({e.msg}): no ticket numbers until fixed"
    sample = (sample or "").strip()
    if not sample:
        return True, "Type a ticket number below to try it"
    found = find_tickets(sample, rx)
    if not found:
        return True, f"Finds no ticket number in \"{sample}\""
    return True, "Finds " + ", ".join(dict.fromkeys(found))


def folder_res(names: str) -> tuple:
    """[(name, regex)] for the time_log_folders setting: folder names ("Team handbook; Admin")
    noted whenever a tool call's path goes through one of them. Never raises."""
    if not isinstance(names, str):
        return ()
    return tuple((n, re.compile(r"[\\/]" + re.escape(n) + r"(?=[\\/\"'\s]|$)", re.I))
                 for n in (x.strip() for x in names.split(";")) if n)


def find_tickets(text: str, tickets=None) -> list:
    """The ticket numbers in text, by the time_log_tickets pattern (none without one)."""
    if tickets is None or not isinstance(text, str):
        return []
    return [m.group(0) for m in tickets.finditer(text)]


def tool_marks(inp, extra=(), tickets=None) -> tuple:
    """(folders, tickets) a tool call names: folder names under Clients\\ (and the folders of
    `extra`, from folder_res), ticket numbers (by `tickets`, from ticket_re) when it names a
    few. Nothing else of the call. Never raises."""
    folders, found = set(), set()
    if not isinstance(inp, dict):
        return folders, found
    for v in inp.values():
        if isinstance(v, str):
            folders.update(m.strip() for m in CLIENT_DIR_RE.findall(v))
            folders.update(name for name, rx in extra if rx.search(v))
    if tickets is not None:
        try:
            found = set(find_tickets(json.dumps(inp, ensure_ascii=False), tickets))
        except (TypeError, ValueError):
            found = set()
    return {f for f in folders if f[:1].isalnum()}, (found if len(found) <= TOOL_TICKETS_MAX else set())


def _add(items: list, new) -> None:
    for x in new:
        if x not in items:
            items.append(x)


class TimeLog:
    """This computer's Claude time log (see TIMELOG_*). poll() runs on every tick of the buddy that
    holds the lock: it reads the transcript lines added since the last poll (TIMELOG_BUDGET_S and
    TIMELOG_READ_BYTES at most), appends the stretches that are over and the on-screen stretches,
    and keeps how far it read in <data_dir>/claude_buddy_timelog.json, so a restart or a day with
    the buddy closed picks up where it stopped. Only the transcripts of the chats the buddy sees
    (active since the log began, quiet for less than TIMELOG_RECENT_MS, or not read to the end)
    are looked at. A stretch ends when its chat starts a new turn, is stopped, or stays quiet
    RUN_GAP_MS with no tool call running (a long build or a subagent keeps it going; a question
    card waiting for the user does not). Never raises."""

    def __init__(self, machine: str, out_dir: str, *, state_path: str | None = None, dirs=None,
                 back_ms: int = TIMELOG_BACK_MS, read_bytes: int = TIMELOG_READ_BYTES,
                 budget_s: float = TIMELOG_BUDGET_S, find=None, folders: str = "", tickets: str = ""):
        self.machine = machine
        self.out_dir = out_dir
        self.marks = (folders, tickets)          # the settings they came from (time_log_folders, _tickets)
        self.extra = folder_res(folders)
        self.tickets = ticket_re(tickets)
        self.state_path = state_path or os.path.join(data_dir(), TIMELOG_STATE)
        self.dirs = dirs
        self.back_ms = back_ms
        self.read_bytes = read_bytes
        self.budget_s = budget_s
        self.find = find or (lambda cli: find_transcript(cli, self.dirs))
        self.state = self._load()

    def _load(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict) and st.get("v") == TIMELOG_VERSION and isinstance(st.get("files"), dict):
                return st
        except (OSError, ValueError):
            pass
        return {"v": TIMELOG_VERSION, "from_ms": None, "files": {}, "focus": None}

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            with open(self.state_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False)
            os.replace(self.state_path + ".tmp", self.state_path)
        except OSError:
            pass

    def poll(self, sessions, now_ms: int, on_screen: str | None = None) -> int:
        """Read, append what is over; the number of lines written. Never raises."""
        try:
            return self._poll(sessions, now_ms, on_screen)
        except Exception:
            self.state = self._load()                # start again from what was saved
            return 0

    def _poll(self, sessions, now_ms: int, on_screen: str | None) -> int:
        st = self.state
        if st.get("from_ms") is None:
            st["from_ms"] = now_ms - self.back_ms
        by_cli = {s.cli_id: s for s in sessions if getattr(s, "cli_id", None)}
        out: list = []
        budget = self.read_bytes
        deadline = time.perf_counter() + self.budget_s
        for path in self._transcripts(sessions, st["from_ms"], now_ms):
            f = st["files"].setdefault(os.path.normcase(path), {"pos": 0, "run": None, "skip": False,
                                                                "cli": Path(path).stem})
            f["path"] = path
            if f.get("skip"):
                continue
            try:
                size = os.path.getsize(path)
                if size < f["pos"]:                  # rewritten from the start
                    f["pos"], f["run"] = 0, None
                fresh = budget == self.read_bytes    # nothing read yet this poll: one line at least, always
                if size > f["pos"] and budget > 0 and (fresh or time.perf_counter() < deadline):
                    budget -= self._read(path, f, out, by_cli, budget, deadline)
                f["size"] = size
                run = f.get("run")
                done = f["pos"] >= size or f.get("partial")         # read to the end (but a line being written)
                if run and done and self._over(run, now_ms):
                    self._emit(f, run, out, by_cli)
                    f["run"] = None
                f["fails"] = 0
            except OSError:
                continue                             # locked or gone for a moment: the next poll
            except Exception as e:                   # this transcript only: the others go on
                f["fails"] = f.get("fails", 0) + 1
                if f["fails"] >= TIMELOG_MAX_FAILS:
                    f["skip"], f["run"] = True, None
                    log_update(f"time log: {Path(path).name} set aside after {f['fails']} errors "
                               f"({type(e).__name__})")
        out += self._focus(on_screen, now_ms)
        if not self._write(out):
            self.state = self._load()                # the folder is not there: read it all again later
            return 0
        self._save()
        return len(out)

    def _transcripts(self, sessions, from_ms: int, now_ms: int) -> list:
        """The transcripts worth a look, oldest first: those of the chats active since the log began
        (quiet for less than TIMELOG_RECENT_MS, or not yet read to the end), and those holding a
        stretch. No folder listing: a poll costs a few stats."""
        recent = max(from_ms, now_ms - TIMELOG_RECENT_MS)
        by_cli = {f.get("cli"): f for f in self.state["files"].values()}
        paths = {f["path"] for f in self.state["files"].values() if f.get("run") and f.get("path")}
        for s in sessions:
            cli = getattr(s, "cli_id", None)
            seen = max(getattr(s, "activity_ms", 0) or 0, getattr(s, "turn_start_ms", 0) or 0)
            if not cli or seen < from_ms:
                continue
            f = by_cli.get(cli)
            if f is not None and f.get("path"):
                caught_up = f.get("pos", 0) >= f.get("size", 0) and not f.get("partial")
                if f.get("skip") or (seen < recent and caught_up):
                    continue                         # nothing new can be there
                paths.add(f["path"])
            else:
                p = self.find(cli)
                if p:
                    paths.add(p)
        found = []
        for p in paths:
            try:
                found.append((os.path.getmtime(p), p))
            except OSError:
                continue
        return [p for _m, p in sorted(found)]

    def _read(self, path: str, f: dict, out: list, by_cli: dict, budget: int, deadline: float) -> int:
        """Lines from f["pos"], one at least, until the byte budget or the deadline; bytes read."""
        used = 0
        f["partial"] = False
        with open(path, "rb") as fh:
            fh.seek(f["pos"])
            while True:
                raw = fh.readline()
                if not raw.endswith(b"\n"):
                    f["partial"] = bool(raw)         # still being written: read at the next poll
                    break
                used += len(raw)
                f["pos"] += len(raw)
                self._line(f, raw, out, by_cli)
                if f.get("skip") or used >= budget or time.perf_counter() >= deadline:
                    break
        return used

    @staticmethod
    def _new(t: int, origin: str, d: dict) -> dict:
        return {"start": t, "end": t, "origin": origin, "outcome": "open", "steps": 0,
                "cwd": d.get("cwd") if isinstance(d.get("cwd"), str) else None,
                "folders": [], "tickets": [], "tools": {}, "pending": [], "ask": []}

    def _line(self, f: dict, raw: bytes, out: list, by_cli: dict) -> None:
        if _SDK_PY_RE.search(raw):                   # a script driving Claude (a tracker's own scripts): no work time
            f["skip"], f["run"] = True, None
            return
        m = _TS_RE.search(raw)
        t = _ts_ms(m.group(1).decode("ascii", "replace")) if m else None
        if t is None or t < self.state["from_ms"]:
            return
        try:
            d = json.loads(raw)
        except ValueError:
            return
        if not isinstance(d, dict) or d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
            return
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        content = msg.get("content")
        blocks = [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []
        run = f.get("run")
        if run and t - run["end"] > RUN_GAP_MS and not [p for p in run["pending"] if p not in run["ask"]]:
            self._emit(f, run, out, by_cli)          # quiet too long with nothing running
            run = f["run"] = None
        if d["type"] == "user":
            results = [c.get("tool_use_id") for c in blocks if c.get("type") == "tool_result"]
            if results or d.get("toolUseResult") is not None or d.get("sourceToolUseID"):
                if run is None:                      # the user answered or approved after a pause
                    run = f["run"] = self._new(t, "resumed", d)
                run["pending"] = [p for p in run["pending"] if p not in results]
                run["ask"] = [p for p in run["ask"] if p not in results]
            elif d.get("isMeta") or d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly"):
                if run is None:
                    return
            elif _interrupted(blocks, content):     # the user stopped it
                if run is not None:
                    run["outcome"], run["end"] = "stopped", max(run["end"], t)
                    self._emit(f, run, out, by_cli)
                    f["run"] = None
                return
            else:                                    # a new turn
                if run is not None:
                    self._emit(f, run, out, by_cli)
                run = f["run"] = self._new(t, turn_origin(d), d)
                text = content if isinstance(content, str) else " ".join(
                    c["text"] for c in blocks if c.get("type") == "text" and isinstance(c.get("text"), str))
                _add(run["tickets"], find_tickets(text, self.tickets))
        else:
            if run is None:                          # it went on by itself, or the log started mid-turn
                run = f["run"] = self._new(t, "auto", d)
            for c in blocks:
                if c.get("type") == "text" and isinstance(c.get("text"), str):
                    _add(run["tickets"], find_tickets(c["text"], self.tickets))
                elif c.get("type") == "tool_use" and isinstance(c.get("name"), str):
                    if isinstance(c.get("id"), str):
                        run["pending"].append(c["id"])
                        if c["name"] in ASK_TOOLS:
                            run["ask"].append(c["id"])
                    if not c["name"].startswith(QUIET_TOOLS):
                        kind = activity_kind(c["name"], c.get("input"))
                        run["tools"][kind] = run["tools"].get(kind, 0) + 1
                    folders, tickets = tool_marks(c.get("input"), self.extra, self.tickets)
                    _add(run["folders"], sorted(folders))
                    _add(run["tickets"], sorted(tickets))
            if msg.get("stop_reason") == "end_turn":
                run["outcome"] = "ended"
        run["end"] = max(run["end"], t)
        run["steps"] += 1
        if not run.get("cwd") and isinstance(d.get("cwd"), str):
            run["cwd"] = d["cwd"]

    @staticmethod
    def _over(run: dict, now_ms: int) -> bool:
        quiet = now_ms - run["end"]
        if [p for p in run["pending"] if p not in run["ask"]]:
            return quiet > LIVE_LOOK_MS              # a tool call still running: a long build, or a dead chat
        return quiet > (ENDED_GAP_MS if run["outcome"] == "ended" else RUN_GAP_MS)

    def _emit(self, f: dict, run: dict, out: list, by_cli: dict) -> None:
        s = by_cli.get(f["cli"])
        outcome = "asked" if run["ask"] else (run["outcome"] if run["outcome"] != "open" else "paused")
        out.append((run["start"], {
            "v": TIMELOG_VERSION, "type": "run", "id": f"{f['cli']}:{run['start']}", "computer": self.machine,
            "chat": s.desktop_id if s else None, "parent": s.parent if s else None, "cli": f["cli"],
            "start": _iso(run["start"]), "end": _iso(run["end"]), "origin": run["origin"], "outcome": outcome,
            "cwd": run.get("cwd") or (s.cwd if s else None), "folders": sorted(run["folders"]),
            "tickets": sorted(run["tickets"]), "tools": dict(sorted(run["tools"].items())), "steps": run["steps"]}))

    def _focus(self, on_screen: str | None, now_ms: int) -> list:
        """The chat on screen while Claude is in front, as stretches (poll precision)."""
        fo, out = self.state.get("focus"), []
        if fo and (fo.get("chat") != on_screen or now_ms - fo["last"] > FOCUS_GAP_MS):
            if fo["last"] - fo["start"] >= FOCUS_MIN_MS:
                out.append((fo["start"], {"v": TIMELOG_VERSION, "type": "focus", "id": f"{fo['chat']}:{fo['start']}",
                                          "computer": self.machine, "chat": fo["chat"],
                                          "start": _iso(fo["start"]), "end": _iso(fo["last"])}))
            fo = None
        if on_screen:
            fo = {"chat": on_screen, "start": now_ms, "last": now_ms} if fo is None else {**fo, "last": now_ms}
        self.state["focus"] = fo
        return out

    def _write(self, out: list) -> bool:
        """Append each line to its day's file (the local day its stretch began). False when the
        folder cannot be written: nothing is marked read then."""
        if not out:
            return True
        stem = shared_file_name(self.machine)[:-len(".json")]
        by_file: dict = {}
        for start, rec in sorted(out, key=lambda x: x[0]):
            by_file.setdefault(f"{time.strftime('%Y-%m-%d', time.localtime(start // 1000))}_{stem}.jsonl", []).append(rec)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            for name, recs in by_file.items():
                with open(os.path.join(self.out_dir, name), "a", encoding="utf-8", newline="\n") as fh:
                    fh.write("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in recs))
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------- #
# Projects: the chats of the last days, by the folder they work in
# --------------------------------------------------------------------------- #
PROJECT_DAYS = 7                 # the Projects window: chats active this many days back
PROJECT_TAIL = 512 * 1024        # a transcript first seen: only its end is read (where it works now)
PROJECT_READ_BYTES = 2 << 20     # transcript read per poll at most
PROJECT_BUDGET_S = 0.010         # ... and reading stops after this long
PROJECT_ROOT_TTL_S = 600         # how long a folder's "is it a git repository" answer is kept
_WORKTREE_RE = re.compile(r"^(.+?)[\\/]+\.claude[\\/]+worktrees[\\/]+[^\\/]+")
_FOLDER_CHARS = r"([^\\/\r\n\"'<>|*?`$]*?[^\\/\s\"'<>|*?`$])(?=[\\/])"   # a folder name, then a separator
                                                                         # (a file alone is not one, nor "a.md /next")
_ROOTS: dict = {}


def repo_root(cwd: str | None, *, now_s: float | None = None) -> str | None:
    """The git repository a folder is in: the folder holding .git, at most 6 levels up; for a
    worktree (Claude's .claude/worktrees/<name>, or a .git file naming its main repository)
    the main one. None: not in one. Kept PROJECT_ROOT_TTL_S. Never raises."""
    if not cwd:
        return None
    now_s = time.time() if now_s is None else now_s
    hit = _ROOTS.get(cwd)
    if hit and now_s - hit[1] < PROJECT_ROOT_TTL_S:
        return hit[0]
    root = None
    m = _WORKTREE_RE.match(cwd)
    try:
        if m:
            root = m.group(1)
        elif os.path.isabs(cwd):                 # never against the folder Claude Buddy runs in
            p = Path(cwd)
            for d in [p, *p.parents][:7]:
                git = d / ".git"
                if git.is_dir():
                    root = str(d)
                    break
                if git.is_file():
                    text = git.read_text(encoding="utf-8", errors="replace")[:1000]
                    main = re.search(r"gitdir:\s*(.+?)[\\/]+\.git[\\/]+worktrees[\\/]", text)
                    root = main.group(1).strip() if main else str(d)
                    break
    except OSError:
        root = None
    _ROOTS[cwd] = (root, now_s)
    return root


def _base_name(path: str) -> str:
    return re.split(r"[\\/]+", path.rstrip("\\/"))[-1] or path


def folders_under(text: str, cwd: str) -> list:
    """The names of the folders right under `cwd` that `text` (a tool call's argument) goes
    into: '.../Clients/Contoso/notes.md' with cwd '.../Clients' gives ['Contoso']. A file
    right in cwd is not a folder; names starting with '.' or '_' are left out."""
    parts = [x for x in re.split(r"[\\/]+", cwd.rstrip("\\/")) if x]
    if not parts or not isinstance(text, str):
        return []
    lead = r"[\\/]+" if cwd[:1] in "\\/" else ""
    rx = re.compile(lead + r"[\\/]+".join(re.escape(x) for x in parts) + r"[\\/]+" + _FOLDER_CHARS, re.I)
    return [f.strip() for f in rx.findall(text.replace("\\ ", " ")) if f.strip()[:1].isalnum()]


class WorkFolders:
    """Which folder each chat works in, under the folder it was started in: counted from its
    tool calls' arguments (a file read or edited, a command's path), for the Projects window.
    Its transcript is read from PROJECT_TAIL before its end the first time, then what is
    added; PROJECT_READ_BYTES and PROJECT_BUDGET_S per poll at most. In memory only (a restart
    reads the ends again). Chats in a git repository are not read: the repository is their
    project. Never raises."""

    def __init__(self, *, find=None, dirs=None, tail: int = PROJECT_TAIL, read_bytes: int = PROJECT_READ_BYTES,
                 budget_s: float = PROJECT_BUDGET_S):
        self.find = find or (lambda cli: find_transcript(cli, dirs))
        self.tail, self.read_bytes, self.budget_s = tail, read_bytes, budget_s
        self.files: dict = {}                    # {cli: {"path", "pos"}}
        self.counts: dict = {}                   # {cli: {folder name: tool calls}}

    def folder(self, cli: str | None) -> str | None:
        """The folder its tool calls went into most, None: none yet."""
        c = self.counts.get(cli) if cli else None
        return max(sorted(c), key=lambda k: c[k]) if c else None

    def poll(self, sessions, now_ms: int, *, days: float = PROJECT_DAYS) -> int:
        """Read what is new in the transcripts of the chats active in the last `days` that are
        not in a git repository, newest first; bytes read."""
        used, deadline = 0, time.perf_counter() + self.budget_s
        todo = sorted((s for s in sessions if s.cli_id and s.cwd and not s.archived
                       and now_ms - max(s.activity_ms, s.created_ms) <= days * 24 * H
                       and repo_root(s.cwd) is None), key=lambda s: -s.activity_ms)
        for s in todo:
            if used >= self.read_bytes or time.perf_counter() >= deadline:
                break
            try:
                used += self._read(s, self.read_bytes - used, deadline)
            except Exception:
                continue                         # locked, gone, or odd: the next poll
        return used

    def _read(self, s, budget: int, deadline: float) -> int:
        f = self.files.get(s.cli_id)
        if f is None or not f.get("path"):
            path = self.find(s.cli_id)
            if not path:
                return 0
            f = self.files[s.cli_id] = {"path": path, "pos": None}
        size = os.path.getsize(f["path"])
        if f["pos"] is None or size < f["pos"]:
            f["pos"] = max(0, size - self.tail)
            if f["pos"]:
                f["skip_line"] = True            # it starts mid-line
        if size <= f["pos"]:
            return 0
        used = 0
        counts = self.counts.setdefault(s.cli_id, {})
        with open(f["path"], "rb") as fh:
            fh.seek(f["pos"])
            while used < budget and time.perf_counter() < deadline:
                raw = fh.readline()
                if not raw.endswith(b"\n"):
                    break                        # still being written: the next poll
                used += len(raw)
                f["pos"] += len(raw)
                if f.pop("skip_line", False) or b'"tool_use"' not in raw:
                    continue
                for name in self._folders(raw, s.cwd):
                    counts[name] = counts.get(name, 0) + 1
        return used

    @staticmethod
    def _folders(raw: bytes, cwd: str) -> list:
        try:
            d = json.loads(raw)
        except ValueError:
            return []
        msg = d.get("message") if isinstance(d, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        out = []
        for c in content if isinstance(content, list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_use" and isinstance(c.get("input"), dict):
                names = set()
                for v in c["input"].values():
                    names.update(folders_under(v, cwd) if isinstance(v, str) else [])
                out += sorted(names)             # once per tool call
        return out


@dataclass(frozen=True)
class ProjectChat:
    desktop_id: str
    title: str | None
    kind: str | None             # what it is in the list (KIND_*), None: nothing for you there
    activity_ms: int
    side: bool = False           # started from another chat of the same project
    read: bool = False           # KIND_REVIEW, opened since
    doing: str | None = None     # KIND_WORKING: what it is doing (an ACTIVITIES key)


@dataclass(frozen=True)
class Project:
    name: str
    chats: tuple                 # ProjectChat, newest first (a side chat right under its parent)
    activity_ms: int             # its newest chat's


def chat_projects(sessions, folder_of, now_ms: int) -> dict:
    """{chat id: project name} of these chats: the git repository it runs in (a worktree: its
    main one); else the folder it works in under the folder it was started in (folder_of(cli
    id)); else the project of the chat it was started from; else the folder it was started in
    ('Scratch' for the app's scratch folders, 'No folder' without one)."""
    by_id = {s.desktop_id: s for s in sessions}
    out: dict = {}

    def project(sid, depth=0):
        if sid in out:
            return out[sid]
        s = by_id.get(sid)
        if s is None or depth > 20:
            return None
        root = repo_root(s.cwd)
        name = _base_name(root) if root else folder_of(s.cli_id)
        if name is None and s.parent and s.parent != sid:
            name = project(s.parent, depth + 1)
        if name is None:
            base = _base_name(s.cwd) if s.cwd else None
            name = "Scratch" if base and base.lower().startswith("scratch-") else (base or "No folder")
        out[sid] = name
        return name

    for s in sessions:
        project(s.desktop_id)
    return out


def project_groups(sessions, folder_of, listed: dict, now_ms: int, *, days: float = PROJECT_DAYS) -> list:
    """[Project] of this computer's chats active in the last `days` (archived ones left out),
    the project with the newest chat first. `listed`: {chat id: Waiting} of what the list
    shows (its kind: needs you, review, working...). Projects of the same name are one
    (two copies of a folder, synced to two places)."""
    names = chat_projects(sessions, folder_of, now_ms)
    recent = [s for s in sessions if not s.archived and now_ms - max(s.activity_ms, s.created_ms) <= days * 24 * H]
    groups: dict = {}
    for s in recent:
        key = names.get(s.desktop_id, "No folder")
        groups.setdefault(key.casefold(), (key, []))[1].append(s)
    out = []
    for name, members in groups.values():
        ids = {s.desktop_id for s in members}
        newest = sorted(members, key=lambda s: -max(s.activity_ms, s.created_ms))
        order = []
        for s in newest:                         # a side chat right under its parent, when both are here
            if s.parent in ids and s.parent != s.desktop_id:
                continue
            order.append((s, False))
            order += [(k, True) for k in newest if k.parent == s.desktop_id and k.desktop_id != s.desktop_id]
        order += [(s, True) for s in newest if s.parent in ids and all(s is not o for o, _ in order)]
        chats = []
        for s, side in order:
            w = listed.get(s.desktop_id)
            chats.append(ProjectChat(s.desktop_id, s.title, w.kind if w else None, max(s.activity_ms, s.created_ms),
                                     side, bool(w and w.read), w.activity if w else None))
        chats = tuple(chats)
        out.append(Project(name, chats, max(c.activity_ms for c in chats)))
    return sorted(out, key=lambda p: -p.activity_ms)


def project_attention(p: Project) -> tuple:
    """(how many of its chats are for you: need you, back from the Desk, or to review and not
    opened yet; the kind its chip's count is coloured in: KIND_NEEDS_YOU when one needs you)."""
    need = sum(1 for c in p.chats if c.kind in NEEDS_KINDS)
    review = sum(1 for c in p.chats if c.kind == KIND_REVIEW and not c.read)
    return need + review, (KIND_NEEDS_YOU if need else KIND_REVIEW)


def attention_total(projects: list) -> tuple:
    """(how many chats in all these projects are for you, the kind its count is coloured in:
    KIND_NEEDS_YOU when any of them needs you, else KIND_REVIEW): the count on the All chip."""
    total, kind = 0, KIND_REVIEW
    for p in projects:
        n, k = project_attention(p)
        total += n
        if n and k == KIND_NEEDS_YOU:
            kind = KIND_NEEDS_YOU
    return total, kind


def project_head(p: Project) -> str:
    """'Contoso · 3 chats · 1 needs you · 1 to review'."""
    n = len(p.chats)
    need = sum(1 for c in p.chats if c.kind in NEEDS_KINDS)
    review = sum(1 for c in p.chats if c.kind == KIND_REVIEW and not c.read)
    busy = sum(1 for c in p.chats if c.kind == KIND_WORKING)
    return " · ".join([p.name, f"{n} chat{'s' if n != 1 else ''}"] + ([f"{need} need{'s' if need == 1 else ''} you"] if need else [])
                      + ([f"{review} to review"] if review else []) + ([f"{busy} working"] if busy else []))


# --------------------------------------------------------------------------- #
# Your phone: away from every computer, one message for the chats that wait on you
# --------------------------------------------------------------------------- #
PHONE_TEAMS = re.compile(r"(\.logic\.azure\.com|\.powerplatform\.com|\.webhook\.office\.com|powerautomate)", re.I)
PHONE_TIMEOUT_S = 10
PHONE_LIST_MAX = 6              # chats named in one message, at most
PHONE_WORDS = {KIND_NEEDS_YOU: "needs your answer", KIND_REVIEW: "to review", KIND_DUE: "back from your Desk",
               KIND_STUCK: "looks stuck"}
_IDLE = {}                      # the native function idle_ms() calls, found once


def idle_ms(platform: str | None = None) -> int | None:
    """How long ago this computer last had keyboard or mouse input (ms); None when it
    cannot tell (not macOS or Windows). Never raises."""
    platform = platform or sys.platform
    try:
        import ctypes
        if platform == "darwin":
            f = _IDLE.get("mac")
            if f is None:
                lib = ctypes.cdll.LoadLibrary(
                    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
                f = lib.CGEventSourceSecondsSinceLastEventType
                f.restype, f.argtypes = ctypes.c_double, [ctypes.c_int32, ctypes.c_uint32]
                _IDLE["mac"] = f
            return int(f(1, 0xFFFFFFFF) * 1000)     # the HID system's state, any input event
        if platform == "win32":
            class LastInput(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            info = LastInput(ctypes.sizeof(LastInput), 0)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
                return None
            tick = ctypes.windll.kernel32.GetTickCount
            tick.restype = ctypes.c_uint32
            return (tick() - info.dwTime) & 0xFFFFFFFF     # both wrap at 2^32 ms
    except Exception:
        return None
    return None


def away(idle, others, after_ms: int) -> bool:
    """The user is away from every computer: none here for after_ms (`idle`: idle_ms(), None:
    cannot tell, so not away), nor on the others (remote_inputs(): each one's last input,
    as of its last write, at least after_ms before that write)."""
    return idle is not None and idle >= after_ms and all(updated - seen >= after_ms for updated, seen in others)


@dataclass
class PhoneAlerts:
    """Which chats to tell the user's phone about: each waiting turn once, while the user
    is away. Keyed on (desktop_id, since_ms), like the reminders."""
    sent: dict = field(default_factory=dict)

    def due(self, waiting, now_ms: int, *, after_ms: int, max_age_ms: int, is_away: bool) -> list:
        """This computer's chats waiting on the user for after_ms (not over max_age_ms), not
        told yet; none while the user is not away. Records them as told."""
        live = {(w.desktop_id, w.since_ms) for w in waiting}
        for k in [k for k in self.sent if k not in live]:
            del self.sent[k]
        if not is_away:
            return []
        out = [w for w in waiting if w.kind in ACTIONABLE and not w.read and w.source is None
               and after_ms <= now_ms - w.since_ms <= max_age_ms and (w.desktop_id, w.since_ms) not in self.sent]
        for w in out:
            self.sent[(w.desktop_id, w.since_ms)] = now_ms
        return out


def phone_titles(url: str) -> bool:
    """Chat titles go only to a Teams workflow (it stays in the user's Microsoft 365), never
    to another service: they carry client names."""
    return bool(PHONE_TEAMS.search(url or ""))


def phone_text(due, here: str, now_ms: int, *, titles: bool) -> tuple:
    """(title, body) of the phone message for these chats; their titles and questions only
    with `titles`."""
    n = len(due)
    on = f" on the {here}" if here else ""
    head = f"Claude: {n} chat{'s' if n != 1 else ''} need{'s' if n == 1 else ''} you{on}"
    if not titles:
        return head, "Open Claude when you are back."
    lines = []
    for w in due[:PHONE_LIST_MAX]:
        lines.append(f"• {label(w, 70)} · {PHONE_WORDS.get(w.kind, 'waiting')} · {age_text(now_ms - w.since_ms)}")
        if w.question:
            lines.append(f"   {_cut(w.question, 140)}")
    if n > PHONE_LIST_MAX:
        lines.append(f"+ {n - PHONE_LIST_MAX} more")
    return head, "\n".join(lines)


def phone_request(url: str, title: str, body: str) -> tuple:
    """(data, headers) to send: a Teams workflow (Power Automate, "when a webhook request is
    received") gets an Adaptive Card; any other address (ntfy) plain text, the title in a
    header."""
    if phone_titles(url):
        card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "version": "1.4",
                "body": [{"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True}]
                + [{"type": "TextBlock", "text": line, "wrap": True, "spacing": "Small"} for line in body.splitlines()]}
        data = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                    "contentUrl": None, "content": card}]}
        return json.dumps(data, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}
    return body.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8", "Tags": "bell",
                                  "Title": title.encode("latin-1", "replace").decode("latin-1")}


def send_phone(url: str, title: str, body: str, *, urlopen=None, timeout: float = PHONE_TIMEOUT_S) -> str:
    """Send the message to the phone address: "" when it went, else why, in a few words
    (never the address: it is a secret). Never raises."""
    if not isinstance(url, str) or not url.lower().startswith(("https://", "http://")):
        return "Not a web address (https://…)"
    data, headers = phone_request(url, title, body)
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with (urlopen or urllib.request.urlopen)(req, timeout=timeout) as r:
            code = getattr(r, "status", 200)
        return "" if 200 <= code < 300 else f"The address answered {code}"
    except urllib.error.HTTPError as e:
        return f"The address answered {e.code}"
    except (urllib.error.URLError, OSError, ValueError):
        return "Could not reach the address"


# --------------------------------------------------------------------------- #
# The iPhone widget: a small status file in Scriptable's iCloud Drive folder, and the script
# that draws it (opt-in: widget). Counts only, unless widget_titles.
# --------------------------------------------------------------------------- #
WIDGET_STATUS = "claude-buddy-status.json"
WIDGET_SCRIPT = "Claude Buddy.js"
WIDGET_HEARTBEAT_MS = 5 * MIN   # rewritten this often, even unchanged: the widget shows when it was
WIDGET_CHATS = 5                # chats in the file, at most (the large widget shows 5)
WIDGET_JS = """// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-brown; icon-glyph: comment-dots;
// Claude Buddy's widget. Claude Buddy writes this file on your computer and replaces it when
// it changes: do not edit it. Add a Scriptable widget to your home screen and pick this script.
const fm = FileManager.iCloud()
const file = fm.joinPath(fm.documentsDirectory(), "__STATUS__")
let data = null
try {
  if (fm.fileExists(file)) {
    await fm.downloadFileFromiCloud(file)
    data = JSON.parse(fm.readString(file))
  }
} catch (e) {
  data = null
}
const C = (light, dark) => Color.dynamic(new Color(light), new Color(dark))
const BG = C("#faf9f5", "#262624"), TEXT = C("#1f1e1d", "#faf9f5"), DIM = C("#73726c", "#a29f96")
const AMBER = C("#b7791f", "#e9b44c"), BLUE = C("#2f6fbf", "#7aa7e0"), GREY = C("#8a8880", "#9c9a92")
const KINDS = {
  needs_you: [AMBER, "●", (n) => (n === 1 ? "needs you" : "need you")],
  stuck: [AMBER, "⚠", (n) => (n === 1 ? "looks stuck" : "look stuck")],
  due: [AMBER, "●", () => "back from the Desk"],
  review: [BLUE, "●", () => "to review"],
  working: [GREY, "○", () => "working"],
}
const ago = (ms) => {
  const m = Math.max(0, Math.round((Date.now() - ms) / 60000))
  if (m < 1) return "now"
  if (m < 60) return m + " min"
  const h = Math.floor(m / 60)
  return h < 24 ? h + "h " + String(m % 60).padStart(2, "0") + "m" : Math.floor(h / 24) + " d"
}
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
const family = config.widgetFamily || "medium"
const w = new ListWidget()
w.backgroundColor = BG
w.setPadding(12, 14, 12, 14)
const head = w.addText("CLAUDE")
head.font = Font.semiboldSystemFont(10)
head.textColor = DIM
w.addSpacer(4)
if (!data) {
  const t = w.addText("Waiting for Claude Buddy on your computer")
  t.font = Font.systemFont(13)
  t.textColor = DIM
} else if (data.claude_open === false) {
  const t = w.addText("Claude is closed")
  t.font = Font.boldSystemFont(18)
  t.textColor = DIM
} else {
  const c = data.counts || {}
  const order = ["needs_you", "stuck", "due", "review"].filter((k) => c[k] > 0)
  const top = order[0]
  const big = w.addText(top ? c[top] + " " + KINDS[top][2](c[top]) : "Nothing waiting")
  big.font = Font.boldSystemFont(family === "small" ? 20 : 22)
  big.textColor = top ? KINDS[top][0] : TEXT
  big.minimumScaleFactor = 0.6
  big.lineLimit = 1
  const rest = order.slice(1).map((k) => c[k] + " " + KINDS[k][2](c[k]))
  if (c.working > 0) rest.push(c.working + " working")
  if (data.paused) rest.push("reminders paused")
  if (rest.length) {
    const r = w.addText(rest.join(" · "))
    r.font = Font.systemFont(12)
    r.textColor = DIM
    r.lineLimit = 1
  }
  const room = family === "large" ? 5 : family === "small" ? 0 : 2
  const chats = (data.chats || []).slice(0, room)
  if (chats.length) w.addSpacer(8)
  for (const chat of chats) {
    const kind = KINDS[chat.kind] || KINDS.review
    const row = w.addStack()
    row.centerAlignContent()
    const dot = row.addText(kind[1] + " ")
    dot.font = Font.systemFont(11)
    dot.textColor = kind[0]
    const name = row.addText(chat.title || kind[2](1) + (chat.computer ? " · " + chat.computer : ""))
    name.font = Font.semiboldSystemFont(13)
    name.textColor = TEXT
    name.lineLimit = 1
    row.addSpacer()
    const age = row.addText(" " + ago(chat.since_ms))
    age.font = Font.systemFont(11)
    age.textColor = DIM
    if (chat.question && family === "large") {
      const q = w.addText("   " + chat.question)
      q.font = Font.systemFont(11)
      q.textColor = DIM
      q.lineLimit = 1
    }
    w.addSpacer(3)
  }
  if (!chats.length && data.oldest_ms) {
    const o = w.addText("Oldest waits " + ago(data.oldest_ms))
    o.font = Font.systemFont(12)
    o.textColor = DIM
  }
}
w.addSpacer()
if (data && data.updated_ms) {
  const stale = Date.now() - data.updated_ms > 15 * 60000
  const f = w.addText((data.computer || "") + (stale ? " · not updated since " : " · ") + clock(data.updated_ms))
  f.font = Font.systemFont(10)
  f.textColor = stale ? AMBER : DIM
  f.lineLimit = 1
}
w.refreshAfterDate = new Date(Date.now() + 5 * 60000)
if (config.runsInWidget) {
  Script.setWidget(w)
} else {
  await w.presentMedium()
}
Script.complete()
""".replace("__STATUS__", WIDGET_STATUS)


def widget_dirs(home: str | None = None) -> list:
    """Where Scriptable keeps its scripts in iCloud Drive: on a Mac, and on Windows with iCloud."""
    home = home or os.path.expanduser("~")
    return [os.path.join(home, "Library", "Mobile Documents", "iCloud~dk~simonbs~Scriptable", "Documents"),
            os.path.join(home, "iCloudDrive", "iCloud~dk~simonbs~Scriptable")]


def widget_folder(setting: str = "", home: str | None = None) -> str | None:
    """The widget's folder: `setting` (widget_dir) when it exists, else Scriptable's iCloud
    Drive folder once the app made it (installed on an iPhone of the same Apple account);
    None when there is none yet."""
    if setting:
        return setting if os.path.isdir(setting) else None
    return next((d for d in widget_dirs(home) if os.path.isdir(d)), None)


def widget_status(waiting, now_ms: int, here: str, *, titles: bool, paused: bool = False,
                  claude_open: bool = True) -> dict:
    """What the widget shows: the header's counts, when the oldest chat for you started
    waiting, and those chats, the most urgent first (their titles and questions only with
    `titles`). No id, no folder."""
    counts = {k: n for n, _words, k in head_counts(waiting)}
    mine = sorted(actionable(waiting), key=lambda w: (w.kind not in NEEDS_KINDS, w.since_ms))
    return {"version": VERSION, "updated_ms": now_ms, "computer": here, "claude_open": claude_open,
            "paused": paused, "counts": counts, "oldest_ms": min((w.since_ms for w in mine), default=None),
            "chats": [{"kind": w.kind, "since_ms": w.since_ms, "computer": w.source or here,
                       "title": label(w, 60) if titles else None,
                       "question": _cut(w.question, 120) if titles and w.question else None}
                      for w in mine[:WIDGET_CHATS]]}


class WidgetFile:
    """Writes the widget's status (and its script, when missing or changed) to its folder:
    when the status changed, or every WIDGET_HEARTBEAT_MS. Never raises."""

    def __init__(self):
        self._sig = None
        self._written = 0

    def write(self, folder: str, status: dict, now_ms: int) -> bool:
        sig = json.dumps({k: v for k, v in status.items() if k != "updated_ms"}, sort_keys=True)
        if sig == self._sig and now_ms - self._written < WIDGET_HEARTBEAT_MS:
            return False
        try:
            script = os.path.join(folder, WIDGET_SCRIPT)
            try:
                with open(script, encoding="utf-8") as f:
                    same = f.read() == WIDGET_JS
            except OSError:
                same = False
            if not same:
                _write_text(script, WIDGET_JS)
            _write_text(os.path.join(folder, WIDGET_STATUS), json.dumps(status, ensure_ascii=False))
        except OSError:
            return False
        self._sig, self._written = sig, now_ms
        return True


def _write_text(path: str, text: str) -> None:
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


# --------------------------------------------------------------------------- #
# Reminder rules
# --------------------------------------------------------------------------- #
@dataclass
class Settings:
    first_after_min: float = 5        # first reminder this long after the turn ended (or after you last looked)
    repeat_every_min: float = 20
    max_reminders: int = 4            # per waiting turn, reset each time you open the chat
    toast_max_age_h: float = 12       # older waits stay in the menu but never pop up
    list_max_age_days: float = 30     # older waiting chats are dropped (the Desk keeps gone-quiet ones this long)
    quiet_after_days: float = 3       # waiting this long, untouched: off the list, into the Desk (0: never)
    idle_quiet_after_h: float = 2     # ... a chat with nothing for you (finished, read, passed on): hours
    focus_limit: int = 6              # more chat trees than this in the list: suggest pinning one (0: off)
    poll_s: float = 15
    include_review_ready: bool = True
    include_finished: bool = True     # chats that finished and were not opened since, in grey
    finished_max_age_h: float = 24    # ... for this long at most
    list_working: bool = True         # every chat running now, as a "working" row (False: only under a waiting chat)
    panel: bool = True                # waiting chats in a small list in the top-right corner
    panel_collapsed: bool = False     # start it as a one-line pill (click to open the list)
    sync_dir: str = ""                # a folder all your computers sync (OneDrive): one list across them
    sync_titles: bool = True          # share the titles and asks too (False: "Cloud PC chat")
    remind_remote: bool = MAC         # pop reminders for the other computers' chats (macOS: yes)
    list_remote: bool = MAC           # list them too (Windows: no, a click there cannot open them)
    only_with_claude: bool = True     # no icon, list or reminder while the Claude app is closed
    awake_with_remote: bool = MAC     # macOS: also while Windows App (the Cloud PC's window) is open
    auto_update: bool = True          # take a newer version when one is released (see update_repo)
    update_repo: str = ""             # a git copy of the GitHub repo: updates come from its newest
                                      # release tag (vX.Y.Z); "": from the sync folder, as before
    panel_mode: str = "floating"      # floating | docked (Windows app bar; the Mac keeps its menu bar) | edge
    docked_opacity: float = 0.9       # docked: the strip's opacity (0.7 to 1)
    dock_edges: dict = field(default_factory=dict)   # docked: {screen name: left|top|right|bottom|off}
    current_client_file: str = ""     # Time Tracker's current_client.json ("": in the data folder)
    color: str = ""                   # this computer's tag colour in the lists ("#rrggbb"; "": by its name)
    time_log: bool = True             # write the Claude time log for Time Tracker (TimeLog), when it has a folder
    time_log_dir: str = ""            # ... that folder ("": <Time Tracker's multi_pc_sync_path>/claude, else no log)
    time_log_folders: str = ""        # ... folder names it also notes, besides those under Clients\ ("A; B")
    time_log_tickets: str = ""        # ... your ticket numbers' pattern, a regular expression ("": no tickets)
    show_questions: bool = True       # a chat that needs you: the question Claude asked and its answers, in the list
    stuck_after_min: float = 20       # a running chat with nothing new this long: "looks stuck" (0: never)
    phone_url: str = ""               # away from every computer: a message to this address (a Teams workflow, ntfy)
    phone_after_min: float = 10       # ... once a chat has waited this long and no computer had input this long
    widget: bool = False              # an iPhone widget (the Scriptable app): its status file in iCloud Drive
    widget_titles: bool = False       # ... with chat titles and questions (they go through iCloud)
    widget_dir: str = ""              # ... where ("": Scriptable's iCloud Drive folder, once the app made it)


RAW_SETTINGS = {"time_log_folders", "time_log_tickets", "phone_url"}   # names, a pattern, a web address: no ~ or %VAR%


def load_settings(path=None) -> Settings:
    """Settings from <data_dir>/claude_buddy.json when present; unknown keys and bad values are ignored."""
    s = Settings()
    path = path or os.path.join(data_dir(), SETTINGS_FILE)
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return s
    if not isinstance(raw, dict):
        return s
    for fd in fields(Settings):
        v = setting_value(fd.name, raw.get(fd.name))
        if v is not None:
            setattr(s, fd.name, v)
    return s


def setting_value(key: str, v):
    """Setting `key` as Claude Buddy uses it, from the value written in claude_buddy.json
    (paths: ~ and %VAR% expanded); None for an unknown key or a value of the wrong kind."""
    default = getattr(Settings(), key, None) if key in {fd.name for fd in fields(Settings)} else None
    if default is None:
        return None
    if isinstance(default, bool):
        return v if isinstance(v, bool) else None
    if isinstance(default, str):
        if not isinstance(v, str):
            return None
        return v.strip() if key in RAW_SETTINGS else os.path.expandvars(os.path.expanduser(v.strip()))
    if isinstance(default, dict):
        return {k: x for k, x in v.items() if isinstance(k, str) and isinstance(x, str)} if isinstance(v, dict) else None
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
        return type(default)(v)
    return None


def save_setting(key: str, value, path=None) -> bool:
    """Set one key of claude_buddy.json, every other key kept as written (a "%VAR%" path
    stays unexpanded). Never raises."""
    path = path or os.path.join(data_dir(), SETTINGS_FILE)
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = json.load(f)
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    raw[key] = value
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
        os.replace(path + ".tmp", path)
        return True
    except OSError:
        return False


@dataclass
class Reminders:
    """Which waiting sessions to pop up now. Keyed on (desktop_id, since_ms),
    so a new turn that ends waiting again starts a fresh cycle."""
    settings: Settings = field(default_factory=Settings)
    paused_until_ms: int = 0
    _count: dict = field(default_factory=dict)
    _last: dict = field(default_factory=dict)
    _seen: dict = field(default_factory=dict)
    _snooze: dict = field(default_factory=dict)
    _woke: dict = field(default_factory=dict)

    def snooze(self, desktop_id: str, until_ms: int) -> None:
        """No pop-up for this chat before until_ms; then one at once (the user asked for it:
        also past max_reminders and toast_max_age_h), and the usual cycle from there. Within
        SNOOZE_WAKE_MS of until_ms only: a snooze that ended long ago pops nothing."""
        self._snooze[desktop_id] = until_ms

    def due(self, waiting, now_ms: int, *, viewing=None) -> list:
        """Waiting sessions to remind about now (and record the reminder).
        `viewing` is the desktop_id on screen (or a set of them: the other computer's
        chats while its window is in front), None when Claude is not in front."""
        views = {viewing} if isinstance(viewing, str) else set(viewing or ())
        st = self.settings
        live = {(w.desktop_id, w.since_ms) for w in waiting}
        for d in (self._count, self._last, self._seen):
            for k in [k for k in d if k not in live]:
                del d[k]
        ids = {w.desktop_id for w in waiting}
        for k in [k for k in self._snooze if k not in ids]:
            del self._snooze[k]
        for k in [k for k, at in self._woke.items() if now_ms - at > 2 * SNOOZE_WAKE_MS]:
            del self._woke[k]
        out = []
        for w in waiting:
            if w.kind not in ACTIONABLE or w.read:
                continue                             # a finished or read chat is listed, never popped up
            k = (w.desktop_id, w.since_ms)
            until = self._snooze.get(w.desktop_id, 0)
            wake = 0 < until <= now_ms and now_ms - until <= SNOOZE_WAKE_MS and (w.desktop_id, until) not in self._woke
            if w.desktop_id in views:
                self._seen[k] = now_ms
                self._count[k] = 0
                if wake:                             # on screen as it wakes: seen, no pop-up for it
                    self._woke[(w.desktop_id, until)] = now_ms
                continue
            if now_ms < self.paused_until_ms or now_ms < until:
                continue
            if wake:                                 # its snooze just ended: now, then the usual cycle
                self._woke[(w.desktop_id, until)] = now_ms
                self._count[k], self._last[k] = 1, now_ms
                out.append(w)
                continue
            if now_ms - w.since_ms > st.toast_max_age_h * H:
                continue
            n = self._count.get(k, 0)
            if n >= st.max_reminders:
                continue
            anchor = max(w.since_ms, self._seen.get(k, 0))
            last = self._last.get(k, 0)
            next_at = last + st.repeat_every_min * MIN if last > anchor else anchor + st.first_after_min * MIN
            if now_ms >= next_at:
                self._count[k] = n + 1
                self._last[k] = now_ms
                out.append(w)
        return out


# --------------------------------------------------------------------------- #
# Foreground window
# --------------------------------------------------------------------------- #
def mac_front_app(run=None) -> str | None:
    """Lower-case name of the frontmost macOS app ("claude", "windows app"), through
    lsappinfo (no permission prompt, unlike System Events). None on any failure."""
    run = run or subprocess.run
    try:
        asn = run(["lsappinfo", "front"], capture_output=True, text=True, timeout=3).stdout.strip()
        if not asn:
            return None
        out = run(["lsappinfo", "info", "-only", "name", asn], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"LSDisplayName"\s*=\s*"([^"]*)"', out or "")
    return m.group(1).lower() if m else None


# --------------------------------------------------------------------------- #
# Is the Claude app open: Claude Buddy shows itself only then
# --------------------------------------------------------------------------- #
CLAUDE_APP_PATH = re.compile(r"\\(windowsapps\\claude_[^\\]+\\app|anthropicclaude\\app-[^\\]+)\\claude\.exe$")


def is_claude_app(path: str) -> bool:
    """The Claude desktop app's own claude.exe (Microsoft Store or classic install), not
    the Claude Code binary it runs (Claude-Data\\...\\claude-code), nor the Claude Code CLI."""
    return bool(CLAUDE_APP_PATH.search(path.lower()))


def _windows_claude_paths() -> list:
    """Full paths of the running processes named claude.exe (Windows). Raises OSError."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):                       # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)          # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError("no process snapshot")
    paths = []
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == "claude.exe":
                h = k32.OpenProcess(0x1000, False, e.th32ProcessID)   # PROCESS_QUERY_LIMITED_INFORMATION
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(len(buf))
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            paths.append(buf.value)
                    finally:
                        k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return paths


REMOTE_APP_PATTERN = r"/(Windows App|Microsoft Remote Desktop)\.app/Contents/MacOS/"


def claude_app_open(*, platform: str | None = None, run=None, paths=None, with_remote: bool = False) -> bool:
    """The Claude desktop app is running (macOS: the app named exactly "Claude", not the
    "claude" CLI); with_remote (macOS): or Windows App, where the user works in the Cloud
    PC's Claude. True when it cannot tell: better a list shown once too often than a chat
    forgotten."""
    plat = platform or sys.platform
    if plat == "darwin":
        checks = [["pgrep", "-x", "Claude"]] + ([["pgrep", "-f", REMOTE_APP_PATTERN]] if with_remote else [])
        for cmd in checks:
            try:
                rc = (run or subprocess.run)(cmd, capture_output=True, timeout=5).returncode
            except (OSError, subprocess.SubprocessError):
                return True
            if rc != 1:                                  # 0: found, 1: none, 2 and up: pgrep failed
                return True
        return False
    if paths is None and os.name != "nt":
        return True
    try:
        found = paths if paths is not None else _windows_claude_paths()
    except Exception:
        return True
    return any(is_claude_app(p) for p in found)


def foreground_exe() -> str | None:
    """Lower-case image name of the foreground window's process (macOS: the frontmost
    app's name), None on any failure."""
    if sys.platform == "darwin":
        return mac_front_app()
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k32.OpenProcess(0x1000, False, pid.value)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return None
            return os.path.basename(buf.value).lower()
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


def claude_in_front(exe=None) -> bool:
    return (exe if exe is not None else foreground_exe()) in CLAUDE_APPS


def remote_in_front(exe=None) -> bool:
    """The Cloud PC's window (Windows App on the Mac) is in front: its own Claude Buddy shows its chats."""
    return (exe if exe is not None else foreground_exe()) in REMOTE_CLIENTS
