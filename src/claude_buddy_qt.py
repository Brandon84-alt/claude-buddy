"""
claude_buddy_qt.py - Claude Buddy's Qt side: polls the session files, pops the
reminders on a tray icon and fills a menu with the waiting chats.

Two hosts:
  * the tracker (main.py, integrated=True): reminders on the Time Tracker icon,
    a "Claude" submenu and a count badge (tray_icon.TrayIcon.attach_claude_buddy),
    on/off with the claude_buddy_enabled config key (read on every poll);
  * the standalone claude_buddy_tray.py (integrated=False): its own icon.

One reminder source at a time: only the holder of <data_dir>/claude_buddy.lock
pops anything. The tracker touches <data_dir>/claude_buddy.integrated on every
poll; a standalone Claude Buddy that sees it fresh quits (superseded), which
frees the lock for the tracker. No double reminders either way.

The hosts also create a ClaudePanel: the waiting chats in a small always-on-top
list in the top-right corner of the screen, one click per chat, no tray menu.

A chat marked done (the ✓ on its row) leaves the list, the badge and the
reminders until it ends a new turn: <data_dir>/claude_buddy_done.json, shared
with the user's other computers through sync_dir.

Rules and file reading: claude_buddy.py.
"""
from __future__ import annotations

import contextlib
import html
import math
from string import Template
import json
import os
import threading
import time
from dataclasses import replace

from PyQt5.QtCore import (QCoreApplication, QDate, QEasingCurve, QLockFile, QObject, QPoint, QPointF,
                          QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal)
from PyQt5.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap, QRegion)
from PyQt5.QtWidgets import (QAbstractButton, QApplication, QColorDialog, QComboBox, QDateEdit, QDialog,
                             QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame, QGraphicsDropShadowEffect,
                             QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu, QPushButton,
                             QScrollArea, QSpinBox, QVBoxLayout, QWidget)

import claude_buddy as cb

TOAST_MS = 15000
TOAST_TAG = "claude_buddy"     # tray.last_message_tag after our own balloon
ASLEEP_POLL_MS = 5000          # while the Claude app is closed: only check whether it opened
DRAG_MAX_S = 60                # a header press older than this lost its release: the list refreshes again

SURFACE = "#353432"            # the list: a step lighter than Claude's dark window, so it stands out
BORDER = "#55534e"             # its edge
SHADOW = 8                     # the soft shadow around it, in pixels (the window is this much bigger)
EDGE_W = 3                     # the status edge along its top: amber (needs you), blue (to review), none
BASE_PANEL_W = 380             # list width at the normal size; the collapsed pill is as wide as its text
PANEL_W = BASE_PANEL_W         # ... as it is now (apply_size)
PANEL_MARGIN = 12              # from the right edge of the screen, and from the taskbar
PANEL_TOP = 12 if cb.MAC else 48   # below the top edge: clears a maximized window's title bar and
                                   # close X (macOS: those are top-left, the menu bar is already out)
FONT_FAMILY = "Segoe UI" if os.name == "nt" else ""   # "": the system font
FONT_SCALE = 4 / 3 if cb.MAC else 1.0                 # macOS points are 72 dpi, Windows 96
BASE_ROW_H, BASE_CHOICES_H = 46, 32
ROW_H = BASE_ROW_H             # one chat row, to fit the list above the taskbar
CHOICES_H = BASE_CHOICES_H     # ... a question's second line and its answers
UI_SCALE = 1.0                 # the size picked (cb.PANEL_SIZES): letters, width and row height grow by it
SIZE = "normal"
SIZE_NAMES = {"normal": "Normal", "large": "Large", "larger": "Larger", "huge": "Huge"}
DOT_COLOURS = {cb.KIND_NEEDS_YOU: "#e9b44c", cb.KIND_REVIEW: "#7aa7e0", cb.KIND_FINISHED: "#9c9a92",
               cb.KIND_HANDED: "#a17a1d", cb.KIND_WORKING: "#d6d3ca", cb.KIND_DUE: "#e9b44c",
               cb.KIND_STUCK: "#e9b44c"}
PIN_MARK = "📌"                 # a chat back from the Desk (in place of its dot)
AGE_COLOURS = {"recent": "#d6d3ca", "old": "#9c9a92"}   # a row's waiting time (a new one: its dot's colour)
FRESH_TINT = 46                # alpha (of 255) of a new row's time tag, in its dot's colour
SEP_COLOUR = "#75736c"         # the "·" between the header's counts
HAIRLINE = "#45443f"           # between two chat trees
BAR_IDLE = "#4a4945"           # a computer's bar on a tree with nothing for you
HEAD_KINDS = (cb.KIND_NEEDS_YOU, cb.KIND_STUCK, cb.KIND_REVIEW, cb.KIND_DUE)   # the header's dot: the most urgent of these
RINGS = (cb.KIND_HANDED, cb.KIND_WORKING)     # a ring, not a dot: nothing for you in that chat now
GLOW_COLOUR = "#eaa53a"        # the "lit" dot of a chat that needs an answer
GLOW_PERIOD_MS = 1800          # one slow breath of that glow
BREATH_TICK_MS = 66            # every breathing mark moves on this often (15 a second): one timer for all
CLIENT_COLOUR = "#d6d3ca"      # Time Tracker's client tag on a chat
WARN_COLOUR = "#fca5a5"        # "can't read Claude's chats" (cb.read_problem)
EDGE_LINE_W, EDGE_LINE_H = 40, 30  # edge mode: the tab the tucked list leaves on the screen's edge (its least width)
SNAP_PX = 2                    # a list dropped this close to the screen's side (or past it) tucks away there
UNSNAP_PX = 100                # ... and one dropped this far from it floats again
PULSES, PULSE_S = 3, 1.0       # a chat starts waiting for you: the header's dot pulses 3 times
BREATH_S, BREATH_MAX = 3.0, 0.45   # then, while one needs you, it breathes slowly
SWEEPS, SWEEP_S = 3, 1.2        # more chats wait for you than usual: a light sweeps the top bar 3 times
SWEEP_EVERY_S = 8               # ... then once every 8 seconds while it stays so
BUSY_MIN = 3                    # ... and at least this many
USUAL_SAVE_S = 600              # the usual number is saved this often
ALERT_TICK_MS = 66
EDGE_SHOW_MS = 300             # the pointer resting on that line this long (no button down): the list comes out
EDGE_HIDE_MS = 1000            # ... and away from the list this long: it tucks away again
EDGE_POLL_MS = 120             # how often edge mode looks where the pointer is
EDGE_FADE_MS = 140
EDGE_IDLE = "#a29f96"          # the line's colour when nothing is for you (else the most urgent dot's)
INDENT = 14                   # per level of a chat tree
DESK_ROWS = 6                  # the Desk unfolded under the list: this many rows at most
PANEL_CSS_T = Template("""
QFrame#panel { background: transparent; border: none; }
QLabel { color: $text; background: transparent; }
QLabel#detail, QLabel#age, QLabel#more, QLabel#chevron, QLabel#tick { color: $text2; }
QLabel#stale { color: $text3; }
QFrame#row, QFrame#head, QFrame#done, QFrame#later { border-radius: 6px; background: transparent; }
QFrame#row:hover, QFrame#head:hover, QFrame#later:hover { background: $hover; }
QFrame#done:hover { background: $done_hover; }
QFrame#tab { border-radius: 6px; background: transparent; }
QFrame#tab:hover { background: $hover; }
QFrame#tabon { border-radius: 6px; background: $tab_on; }
QFrame#chip { border-radius: 9px; background: $chip; border: 1px solid $chip; }
QFrame#chip:hover { background: $chip_hover; }
QFrame#chipon { border-radius: 9px; background: $chip_on; border: 1px solid $chip_on_border; }
""")


def now_ms() -> int:
    return int(time.time() * 1000)


def bring_back_text(n: int) -> str:
    return f"Bring back {n} chat{'s' if n > 1 else ''} marked done"


def wake_text(n: int) -> str:
    return f"Bring back {n} snoozed chat{'s' if n > 1 else ''} now"


def hide_dock_icon() -> bool:
    """macOS: no Dock icon for this menu-bar app (NSApplicationActivationPolicyAccessory,
    what LSUIElement does for a bundled app). Call once the QApplication exists."""
    if not cb.MAC:
        return False
    try:
        import ctypes
        import ctypes.util
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        # one exact prototype per call: objc_msgSend must not be called as a variadic on arm64
        send0 = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
        send1 = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(addr)
        app = send0(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
        return bool(app) and bool(send1(app, objc.sel_registerName(b"setActivationPolicy:"), 1))
    except Exception:
        return False


class ClaudeBuddy(QObject):
    changed = pyqtSignal(int)          # waiting chats, after every poll
    superseded = pyqtSignal()          # standalone only: the tracker reminds now
    awake = pyqtSignal(bool)           # the Claude app opened (True) or closed (False)
    phone_said = pyqtSignal(str)       # a message to the phone went ("") or not (why), from its thread

    def __init__(self, tray, *, integrated: bool, enabled=None, toast_icon=None, parent=None):
        super().__init__(parent)
        self.tray = tray
        self.integrated = integrated
        self._enabled = enabled or (lambda: True)
        self._toast_icon = toast_icon          # callable(count) -> QIcon; None: the tray's own icon
        self.settings = cb.load_settings()
        self.scanner = cb.SessionScanner(max_age_days=self.settings.list_max_age_days)
        self.reminders = cb.Reminders(self.settings)
        self.machine = cb.machine_name()
        self.share = (cb.StatusShare(self.settings.sync_dir, self.machine, cb.machine_label(self.machine),
                                     titles=self.settings.sync_titles, color=self.settings.color)
                      if self.settings.sync_dir else None)
        self.here = self.share.label if self.share else None   # set: the list names each chat's computer
        self.colors: dict = {}                 # {computer label: tag colour}, this one's and the others'
        self.waiting: list = []                # this computer's and the others', oldest first
        self.hidden: list = []                 # waiting too, but marked done
        self.snoozed: list = []                # waiting too, but snoozed for a while (cb.split_snoozed)
        self.snoozes: dict = {}                # {id: newest snooze mark} (effective_snoozes)
        self.later: list = []                  # waiting, but pinned for later (and the chats under them)
        self.later_ids: set = set()            # the chats pinned, on any of the user's computers
        self.pins: dict = {}                   # {id: newest pin mark, on or off} (effective_pins)
        self.quiet: list = []                  # waiting, untouched for quiet_after_days: on the Desk
        self.done_list: list = []              # [(chat, ms)] marked done this week, newest first
        self.focus = None                      # (trees, (id, title)) when over focus_limit
        self.local_ids: set = set()            # every chat of this computer, any age
        self.titles: dict = {}                 # {id: title} of those (memory only)
        self._replaced: dict = {}              # {id: what a due pin's row stands in for}
        self.desk = None                       # the Desk window, made on first open
        self.done_marks = cb.load_done()
        self.claude_open = None                # unknown until the first poll
        self.current = None                    # Time Tracker's current client here (read_current)
        self.timelog = None                    # cb.TimeLog: the Claude time log for Time Tracker
        self.remote_current: list = []         # [(label, text)] of the other computers' current client
        self.readcheck = cb.ReadCheck()        # can it still read Claude's chats? (an app update can change them)
        self.read_problem = None               # ... no: why, in one line (cb.read_problem)
        self.remote_read: list = []            # [(label, why)] of the other computers that cannot
        self._read_told = None                 # the problem already popped up (once per run)
        self.work = cb.WorkFolders()           # which folder each chat works in (the Projects window)
        self.panel = None                      # the ClaudePanel its host made, for the mode in fill_menu
        self.update_status = ""                # the standalone app's last auto-update check, in words
        self.update_checked_ms = 0             # ... and when it ran
        self.toasted: list = []
        self._looks: dict = {}                 # {transcript: (mtime, what it showed)}: cb.with_transcripts
        self._questions: dict = {}             # {transcript: (mtime, question)}: cb.with_questions
        self.phone = cb.PhoneAlerts()          # the chats the phone was told about
        self.phone_last = None                 # the last message's result ("" sent, else why), None: none yet
        self.widget = cb.WidgetFile()          # the iPhone widget's status file (settings.widget)
        self.phone_said.connect(self._phone_result)
        self._errors: dict = {}                # {failed poll's place: when last logged}
        os.makedirs(cb.data_dir(), exist_ok=True)
        self._lock = QLockFile(os.path.join(cb.data_dir(), cb.LOCK_FILE))
        self._claim = os.path.join(cb.data_dir(), cb.CLAIM_FILE)
        tray.messageClicked.connect(self.on_message)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self):
        self.timer.start(int(max(5.0, self.settings.poll_s) * 1000))
        QTimer.singleShot(1500, self.tick)

    def stop(self):
        self.timer.stop()
        self.release()

    def enabled(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception:
            return False

    def has_lock(self) -> bool:
        return self._lock.isLocked() or self._lock.tryLock(0)

    def holds_lock(self) -> bool:
        """This process is the one reminding (no lock attempt, unlike has_lock)."""
        return self._lock.isLocked()

    def release(self):
        if self._lock.isLocked():
            self._lock.unlock()
        if self.integrated:
            cb.clear_claim(self._claim)

    def write_time_log(self, now: int, on_screen: str | None) -> int:
        """Append this computer's Claude work to the time log Time Tracker reads (cb.TimeLog), when
        the setting is on and Time Tracker shares a folder; lines written."""
        folder = cb.timelog_dir(self.settings.time_log_dir) if self.settings.time_log else None
        if folder is None:
            self.timelog = None
            return 0
        marks = (self.settings.time_log_folders, self.settings.time_log_tickets)
        if self.timelog is None or self.timelog.out_dir != folder or self.timelog.marks != marks:
            self.timelog = cb.TimeLog(self.machine, folder, folders=marks[0], tickets=marks[1])
        return self.timelog.poll(self.scanner.all, now, on_screen)

    def tracker_active(self) -> bool:
        """The tracker reminds (fresh claim file): a standalone Claude Buddy must not run."""
        return cb.claim_active(self._claim, time.time(), max(90.0, 3 * self.settings.poll_s))

    # ------------------------------------------------------------------ #
    # Poll
    # ------------------------------------------------------------------ #
    def tick(self):
        try:
            now = now_ms()
            if self.integrated:
                if not self.enabled():
                    if self.waiting or self._lock.isLocked():
                        self.release()
                        self.waiting = []
                        self.changed.emit(0)
                    return
                cb.touch_claim(self._claim)
            elif self.tracker_active():
                self.superseded.emit()
                return
            st = self.settings
            open_now = cb.claude_app_open(with_remote=st.awake_with_remote) if st.only_with_claude else True
            if open_now != self.claude_open:
                self.claude_open = open_now
                self.timer.setInterval(int(max(5.0, st.poll_s) * 1000) if open_now else ASLEEP_POLL_MS)
                if not open_now:
                    self.write_widget(now, claude_open=False)
                    self.waiting, self.hidden, self.later, self.quiet, self.done_list = [], [], [], [], []
                    self.snoozed = []
                    self.focus = None
                    self.current, self.remote_current = None, []
                    self.readcheck, self.read_problem, self.remote_read = cb.ReadCheck(), None, []
                    self.changed.emit(0)
                self.awake.emit(open_now)
            if not open_now:
                return                               # asleep: no list, no icon, no reminder
            sessions = self.scanner.scan(now)
            metas = cb.with_transcripts(self.scanner.all, now, looks=self._looks,   # who really runs, doing what
                                        old_ms=int(st.list_max_age_days * 24 * cb.H),
                                        stuck_ms=int(st.stuck_after_min * cb.MIN))
            live = {m.desktop_id: m for m in metas}
            sessions = [live.get(s.desktop_id, s) for s in sessions]
            local = cb.waiting_list(sessions, include_review=st.include_review_ready,
                                    now_ms=now, max_age_days=st.list_max_age_days,
                                    include_finished=st.include_finished,
                                    finished_max_age_h=st.finished_max_age_h)
            if st.show_questions:                    # what each chat that needs you asked
                local = cb.with_questions(local, metas, cache=self._questions)
            front = cb.foreground_exe()
            on_screen = cb.in_view(sessions) if cb.claude_in_front(front) else None
            seen = [w for w in local if w.kind == cb.KIND_FINISHED and w.desktop_id == on_screen]
            for w in seen:                           # it finished while on screen: seen, never grey
                cb.mark_done(self.done_marks, w, now, keep_ms=int(st.list_max_age_days * 24 * cb.H))
            if seen:
                cb.save_done(self.done_marks)
            self.current = cb.read_current(st.current_client_file or None, now_ms=now)
            local = cb.with_handoffs(local, metas, now, every_working=st.list_working)   # work passed on: follow it
            local = cb.with_clients(cb.with_paths(local, metas),
                                    self.current["chats"] if self.current else {})
            shared = cb.read_shared(st.sync_dir, self.machine, now) if self.share else []
            if self.share:
                self.colors = {**cb.shared_colors(st.sync_dir, self.machine), self.here: self.share.color}
                self.remote_current = cb.remote_current(st.sync_dir, self.machine, now)
                self.remote_read = cb.remote_read_problems(st.sync_dir, self.machine, now)
            everyone = cb.with_shared(local, shared if st.list_remote else [],
                                      include_review=st.include_review_ready,
                                      now_ms=now, max_age_days=st.list_max_age_days)
            marks = [self.done_marks] + (cb.read_shared_done(st.sync_dir, self.machine) if self.share else [])
            done = cb.effective_done(marks)
            self.waiting, self.hidden = cb.split_done(everyone, done)
            self.done_list = cb.recently_done(self.hidden, done, now)
            self.snoozes = cb.effective_snoozes(marks)
            self.waiting, self.snoozed = cb.split_snoozed(self.waiting, self.snoozes, now)
            self.local_ids = {m.desktop_id for m in self.scanner.all}
            self.titles = {m.desktop_id: m.title for m in self.scanner.all if m.title}
            self._wake_opened(cb.effective_pins(marks), now)
            self.pins = cb.effective_pins(marks)
            self.later_ids = cb.effective_later(marks, now)
            self.waiting, self.later = cb.split_later(self.waiting, self.later_ids)
            by_id = {w.desktop_id: w for w in everyone}
            back = cb.due_rows(self.pins, now, by_id, local_ids=self.local_ids, include_remote=st.list_remote)
            self._replaced = {w.desktop_id: by_id[w.desktop_id] for w in back if w.desktop_id in by_id}
            self.waiting = [w for w in self.waiting if w.desktop_id not in self._replaced]
            self.waiting, self.quiet = cb.split_quiet(self.waiting, now, st.quiet_after_days,
                                                      cb.back_times(self.pins, now), st.idle_quiet_after_h)
            self.waiting = sorted(self.waiting + back, key=lambda w: w.since_ms)
            listed = {w.desktop_id for w in self.waiting + self.later + self.quiet + self.hidden + self.snoozed}
            self.waiting = cb.fold_handed(self.waiting, listed)     # its work is shown where it went
            self.quiet = cb.fold_handed(self.quiet, listed)
            self.focus = cb.focus_excess(self.waiting, st.focus_limit)
            due = []
            idle = cb.idle_ms()                      # no keyboard or mouse for this long (the phone alert)
            if self.has_lock():     # integrated: false until a running standalone has quit
                try:                # its own guard: an error there must not empty the list
                    self.write_time_log(now, on_screen)
                except Exception:
                    pass
                self.check_reading(now)
                try:                # read a little more of where the chats work (the Projects window)
                    self.work.poll(self.scanner.all, now)
                except Exception:
                    pass
                if self.share:
                    self.share.publish(local, now, self.done_marks,
                                       {"update": self.update_status,
                                        "problems": cb.folder_problems(st.sync_dir, self.machine),
                                        "read": self.read_problem or ""},
                                       cb.shared_current(self.current),
                                       input_ms=now - idle if idle is not None else None)
                viewing = {on_screen} if on_screen else set()
                if cb.remote_in_front(front):        # the Cloud PC's window: its own buddy shows them
                    viewing |= {w.desktop_id for w in shared}
                mine = [w for w in self.waiting if w.source is None]
                for w in self.waiting:               # a snooze just ended: it pops up at once
                    m = cb.snooze_of(w, self.snoozes)
                    if m is not None:
                        self.reminders.snooze(w.desktop_id, m["until"])
                due = self.reminders.due(self.waiting if st.remind_remote else mine, now, viewing=viewing)
                if st.phone_url:                     # away from every computer: tell the phone
                    after = int(st.phone_after_min * cb.MIN)
                    others = cb.remote_inputs(st.sync_dir, self.machine, now) if self.share else []
                    tell = self.phone.due(mine, now, after_ms=after, max_age_ms=int(st.toast_max_age_h * cb.H),
                                          is_away=cb.away(idle, others, after) and not self.paused())
                    if tell:
                        self.send_phone(*cb.phone_text(tell, self.here or cb.machine_label(self.machine), now,
                                                       titles=cb.phone_titles(st.phone_url)))
                self.write_widget(now)
            self.changed.emit(len(cb.actionable(self.waiting)))
            if due:
                self.toast(due, now)
        except Exception as e:                       # never stop polling, but leave a trace
            self.log_error(e)

    def log_error(self, e: Exception):
        """A failed poll in the update log (where, never what: no title), each place once an hour."""
        text, now = cb.error_text(e), time.time()
        if now - self._errors.get(text, 0) >= 3600:
            self._errors[text] = now
            cb.log_update(f"poll failed ({cb.VERSION}): {text}")

    def check_reading(self, now: int):
        """Can it still read Claude's chats (cb.ReadCheck)? When it no longer can, or can again:
        one line in the update log; a problem pops up once, unless reminders are paused (the
        list, the tray icon's tooltip and menu show it all along)."""
        problem = self.readcheck.update(self.scanner, now)
        if problem == self.read_problem:
            return
        self.read_problem = problem
        cb.log_update(f"reading Claude's chats ({cb.VERSION}): {problem or 'works again'}")
        if problem and problem != self._read_told and not self.paused():
            self._read_told = problem
            self.tray.showMessage("Claude Buddy can't read your Claude chats", f"{problem}.\n{cb.READ_HINT}",
                                  self.tray.icon(), TOAST_MS)
            self.tray.last_message_tag = None        # a click on it opens no chat

    def write_widget(self, now: int, *, claude_open: bool = True) -> bool:
        """The iPhone widget's status file, when the setting is on and its folder exists
        (Scriptable installed on an iPhone of the same iCloud account)."""
        st = self.settings
        folder = cb.widget_folder(st.widget_dir) if st.widget else None
        if folder is None or not self.has_lock():
            return False
        status = cb.widget_status(self.waiting if claude_open else [], now, self.here or cb.machine_label(self.machine),
                                  titles=st.widget_titles, paused=self.paused(), claude_open=claude_open)
        return self.widget.write(folder, status, now)

    def send_phone(self, title: str, body: str):
        """Send a message to the phone address, in a thread (the network can be slow); the
        result comes back through phone_said."""
        url = self.settings.phone_url
        threading.Thread(target=lambda: self.phone_said.emit(cb.send_phone(url, title, body)), daemon=True).start()

    def test_phone(self):
        """The Settings tab's "Send a test"."""
        here = self.here or cb.machine_label(self.machine)
        self.send_phone(f"Claude Buddy: a test from the {here}",
                        "Your phone alerts work. A real one comes when a chat waits for you and you are away "
                        "from your computers.")

    def _phone_result(self, why: str):
        self.phone_last = why
        if why:                                      # never the address: it is a secret
            cb.log_update(f"phone alert not sent: {why}")

    def toast(self, due, now):
        head, body = cb.toast_text(due, now)
        icon = self._toast_icon(len(cb.actionable(self.waiting))) if self._toast_icon else self.tray.icon()
        self.tray.showMessage(head, body, icon, TOAST_MS)
        self.tray.last_message_tag = TOAST_TAG
        self.toasted = list(due)

    # ------------------------------------------------------------------ #
    # User actions
    # ------------------------------------------------------------------ #
    def _wake_opened(self, pins: dict, now: int):
        """A pin back in the list since its wake-up time is unpinned once its chat is opened
        on this computer: it is part of the user's work again."""
        focused = {m.desktop_id: m.last_focused_ms for m in self.scanner.all}
        opened = [sid for sid, m in pins.items() if cb.is_due(m, now) and focused.get(sid, 0) >= m["wake"]]
        for sid in opened:
            cb.set_later(self.done_marks, sid, False, now)
        if opened:
            cb.save_done(self.done_marks)

    def _find(self, desktop_id: str):
        """The listed chat with this id: in the list, pinned, gone quiet or done this week."""
        return next((x for x in self.waiting + self.later + self.quiet + [w for w, _at in self.done_list]
                     if x.desktop_id == desktop_id), None)

    def open(self, desktop_id: str):
        w = self._find(desktop_id)
        if w is None and desktop_id in self.pins and desktop_id not in self.local_ids:
            pin = self.pins[desktop_id]                  # pinned on the other computer, not waiting there
            w = cb.Waiting(desktop_id, pin.get("title"), None, cb.KIND_DUE, pin["at"], None,
                           pin.get("where") or "other computer")
        if w is not None and w.source:
            if not cb.show_remote():                 # its window, since its chat cannot open here
                self.tray.showMessage(f"This chat is on your {w.source}", f"{cb.label(w)}\nOpen it there.",
                                      self.tray.icon(), 6000)
        else:
            cb.open_link(cb.deep_link(desktop_id))

    def set_color(self, color: str | None):
        """This computer's colour: its name in the header, the bar of its chats, here and
        (through the shared file, at the next poll) on the user's other computers."""
        if self.share is None or not color:
            return
        self.share.color = cb.computer_color(self.share.label, color)
        self.colors[self.here] = self.share.color

    def open_oldest(self):
        waiting = cb.actionable(self.waiting)
        if waiting:
            self.open(waiting[0].desktop_id)

    def mark_done(self, desktop_id: str):
        """Finished with this chat: off the list, the badge and the reminders, here and on
        the user's other computers, until it ends a new turn. A pinned chat is unpinned."""
        now = now_ms()
        w = next((x for x in self.waiting + self.later + self.quiet
                  if x.desktop_id == desktop_id and x.kind != cb.KIND_DUE), None) or self._replaced.get(desktop_id)
        pinned = self.pins.get(desktop_id, {}).get("on", False)
        if w is None and not pinned:
            return
        if w is not None:
            cb.mark_done(self.done_marks, w, now, keep_ms=int(self.settings.list_max_age_days * 24 * cb.H))
        if pinned:
            cb.set_later(self.done_marks, desktop_id, False, now)
        cb.save_done(self.done_marks)
        self.tick()

    def snooze(self, desktop_id: str, minutes: float):
        """This chat off the list, the count and the pop-ups for `minutes`, on the turn it
        waits on; back with a pop-up when the time is up, or as soon as the chat moves on.
        Here and on the user's other computers, also after a restart."""
        w = next((x for x in self.waiting if x.desktop_id == desktop_id), None)
        if w is None:
            return
        now = now_ms()
        cb.set_snooze(self.done_marks, w, now + int(minutes * cb.MIN), now)
        cb.save_done(self.done_marks)
        self.tick()

    def wake(self, desktop_id: str | None = None):
        """A snoozed chat (None: every one) back on the list now, on every computer."""
        now = now_ms()
        for w in self.snoozed:
            if desktop_id is None or w.desktop_id == desktop_id:
                cb.set_snooze(self.done_marks, w, now, now, back=True)
        cb.save_done(self.done_marks)
        self.tick()

    def undo_done(self, desktop_id: str):
        """One chat marked done back on the list (or the Desk), on every computer."""
        cb.undo_done(self.done_marks, desktop_id, now_ms())
        cb.save_done(self.done_marks)
        self.tick()

    def bring_back(self):
        """Every chat marked done back on the list (those still waiting)."""
        cb.clear_done(self.done_marks, now_ms())
        cb.save_done(self.done_marks)
        self.tick()

    def set_list_remote(self, on: bool):
        """Chats from this computer only, or from all the user's computers in one list
        (sync on); kept in claude_buddy.json. Reminders stay as they were (remind_remote)."""
        self.change_setting("list_remote", bool(on))

    def change_setting(self, key: str, value) -> bool:
        """One setting changed in the Settings window: written to claude_buddy.json (the other
        keys kept as written) and in use at once, no restart. False: not a setting, or a value
        of the wrong kind (nothing changed)."""
        v = cb.setting_value(key, value)
        if v is None:
            return False
        if getattr(self.settings, key) == v and key != "sync_dir":
            return True                              # nothing changed: the file stays as written
        setattr(self.settings, key, v)               # the reminders read this same Settings
        cb.save_setting(key, value)
        if key == "list_max_age_days":
            self.scanner.max_age_ms = int(v * 24 * cb.H)
        elif key in ("sync_dir", "sync_titles"):
            self._share_again()
        self.tick()
        return True

    def _share_again(self):
        """The shared folder (or sharing titles) changed: write this computer's status there
        from now on, in the same colour; None when the folder was emptied."""
        st, color = self.settings, (self.share.color if self.share else self.settings.color)
        self.share = (cb.StatusShare(st.sync_dir, self.machine, cb.machine_label(self.machine),
                                     titles=st.sync_titles, color=color) if st.sync_dir else None)
        self.here = self.share.label if self.share else None
        self.colors = {self.here: self.share.color} if self.share else {}

    def is_set_aside(self, desktop_id: str) -> bool:
        """This chat (or a chat it was started from) is pinned for later."""
        return desktop_id in self.later_ids or any(
            desktop_id == w.desktop_id or desktop_id in (i for i, _t in w.path) for w in self.later)

    def chat_title(self, desktop_id: str) -> str:
        w = self._find(desktop_id)
        pin = self.pins.get(desktop_id, {})
        return (cb.label(w) if w else None) or pin.get("title") or self.titles.get(desktop_id) or next(
            (t for x in self.waiting + self.later + self.quiet for i, t in x.path if i == desktop_id and t),
            "Untitled chat")

    def pin(self, desktop_id: str, note: str | None = None, wake: int | None = None):
        """Pin for later: this chat and the chats under it leave the list, the count and the
        reminders, whatever they write, until the wake-up time (then back in the list until
        opened) or until brought back; here and on the user's other computers."""
        w = self._find(desktop_id)
        where = w.source if w is not None and w.source else (
            self.pins.get(desktop_id, {}).get("where") if desktop_id not in self.local_ids else self.here)
        cb.set_later(self.done_marks, desktop_id, True, now_ms(), note=note, wake=wake,
                     title=self.chat_title(desktop_id), where=where)
        cb.save_done(self.done_marks)
        self.tick()

    def set_aside(self, desktop_id: str, on: bool = True):
        """Pin (on, no note, no date) or bring back to the list (off). Bringing one back
        also brings back the chat that pinned its tree, and counts as touching it (it does
        not go quiet again for quiet_after_days)."""
        if on:
            self.pin(desktop_id)
            return
        now = now_ms()
        w = self._find(desktop_id)
        for sid in {desktop_id} | ({i for i, _t in w.path} if w else set()):
            if sid in self.later_ids or sid == desktop_id:
                cb.set_later(self.done_marks, sid, False, now)
        cb.save_done(self.done_marks)
        self.tick()

    def open_desk(self):
        """The Desk window: pinned for later, gone quiet, done this week."""
        if self.desk is None:
            self.desk = DeskWindow(self)
        self.desk.present()

    def open_settings(self):
        """The list on its Settings tab: this computer's settings in plain words, in use at
        once (no list, panel: false: the settings file)."""
        if self.panel is not None:
            self.panel.show_tab("settings")
            return
        path = os.path.join(cb.data_dir(), cb.SETTINGS_FILE)
        if not os.path.exists(path):
            cb.save_setting("panel", False)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def open_projects(self):
        """The list, on its Projects tab: this computer's chats of the last days, by the folder
        they work in."""
        if self.panel is not None:
            self.panel.show_tab("projects")

    def project_list(self, now: int | None = None) -> list:
        """[cb.Project] for the Projects window, each chat with what the list shows of it."""
        listed = {w.desktop_id: w for w in self.waiting + self.later + self.quiet + self.snoozed
                  if w.source is None}
        return cb.project_groups(self.scanner.all, self.work.folder, listed, now or now_ms())

    def on_message(self):
        if getattr(self.tray, "last_message_tag", None) != TOAST_TAG:
            return              # another balloon of the same icon (tracker messages)
        ids = {w.desktop_id for w in self.waiting}
        target = next((w for w in self.toasted if w.desktop_id in ids), None)
        if target is not None:
            self.open(target.desktop_id)

    def paused(self) -> bool:
        return now_ms() < self.reminders.paused_until_ms

    def pause(self, minutes: int):
        self.reminders.paused_until_ms = now_ms() + minutes * cb.MIN
        self.changed.emit(len(cb.actionable(self.waiting)))

    def resume(self):
        self.reminders.paused_until_ms = 0
        self.changed.emit(len(cb.actionable(self.waiting)))

    def desk_items(self) -> list:
        """The Desk's pinned chats (DeskPin), not due yet."""
        return cb.desk_pins(self.pins, now_ms(), self.later, titles=self.titles, local_ids=self.local_ids,
                            include_remote=self.settings.list_remote)

    def desk_line(self) -> str:
        """'Desk · 2 pinned · 3 gone quiet'."""
        return cb.desk_head(len(self.desk_items()), len(self.quiet))

    def summary(self) -> str:
        n = len(cb.actionable(self.waiting))
        text = (f"{n} Claude chat{'s' if n > 1 else ''} waiting on you" if n else
                "Can't tell which Claude chats wait on you" if self.read_problem else
                "No Claude chat waiting on you")
        hidden = self.panel is not None and self.panel.list_hidden
        return (text + (" (reminders paused)" if self.paused() else "")
                + (" · ⚠ can't read Claude's chats" if self.read_problem and n else "")
                + (f" · list hidden ({'click' if cb.MAC else 'right-click'} here to show it)" if hidden else ""))

    def fill_menu(self, menu):
        """The waiting chats (oldest first, click to open), the chats marked done, and
        pause / resume."""
        menu.clear()
        now = now_ms()
        for who, text in self.read_lines():
            act = menu.addAction("⚠ " + (f"{who}: " if who else "") + text.replace("&", "&&"))
            act.setEnabled(False)
            act.setToolTip(cb.READ_HINT)
        if self.read_problem or self.remote_read:
            menu.addSeparator()
        if not self.waiting:
            menu.addAction("No chat it can read waits on you" if self.read_problem else
                           "No Claude chat is waiting on you").setEnabled(False)
        else:
            need = len(cb.actionable(self.waiting))
            finished = sum(1 for w in self.waiting if w.kind == cb.KIND_FINISHED)
            menu.addAction(f"Waiting on you ({need}), oldest first"
                           + (f" · {finished} finished" if finished else "")).setEnabled(False)
            for w in self.waiting[:12]:
                tag = {cb.KIND_REVIEW: "  [review]", cb.KIND_FINISHED: "  [finished]",
                       cb.KIND_WORKING: "  [working]", cb.KIND_DUE: "  [back from Desk]",
                       cb.KIND_STUCK: "  [looks stuck]"}.get(w.kind, "")
                if w.read:
                    tag = "  [read]"
                if w.kind == cb.KIND_HANDED and w.to:
                    tag = f"  [→ {cb.label(cb.Waiting(w.to[0], w.to[1], None, w.kind, 0, None), 32)}]"
                text = f"{cb.label(w, 48)}  ·  {cb.age_text(now - w.since_ms)}{cb.where(w)}{tag}"
                act = menu.addAction(text.replace("&", "&&"))
                sid = w.to[0] if w.kind == cb.KIND_HANDED and w.to and not w.source else w.desktop_id
                act.triggered.connect(lambda _=False, sid=sid: self.open(sid))
        if self.snoozed:
            menu.addSeparator()
            menu.addAction(f"Snoozed ({len(self.snoozed)})").setEnabled(False)
            for w in self.snoozed[:12]:
                text = f"⏰ {cb.label(w, 48)}  ·  {cb.snooze_text(w, self.snoozes)}{cb.where(w)}"
                act = menu.addAction(text.replace("&", "&&"))
                act.triggered.connect(lambda _=False, sid=w.desktop_id: self.open(sid))
            menu.addAction(wake_text(len(self.snoozed))).triggered.connect(lambda: self.wake())
        menu.addSeparator()
        menu.addAction(self.desk_line().replace("Desk", "Open the Desk", 1)).triggered.connect(self.open_desk)
        menu.addAction("Projects: your chats by folder").triggered.connect(self.open_projects)
        if self.hidden:
            menu.addSeparator()
            menu.addAction(bring_back_text(len(self.hidden))).triggered.connect(self.bring_back)
        if self.panel is not None:                   # tucked away (edge), hidden or lost: from here too
            menu.addSeparator()
            back = menu.addAction("Back to the top-right corner")
            back.setEnabled(self.panel.anchor is not None)
            back.triggered.connect(self.panel.reset_position)
            add_hide_action(menu, self.panel)        # hidden: the only way back
        menu.addSeparator()
        if self.paused():
            until = time.strftime("%H:%M", time.localtime(self.reminders.paused_until_ms / 1000))
            menu.addAction(f"Reminders paused until {until}: resume now").triggered.connect(self.resume)
        else:
            menu.addAction("Pause reminders for 1 hour").triggered.connect(lambda: self.pause(60))
        add_settings_lines(menu, self)

    def version_line(self) -> str:
        return cb.version_text(self.update_status, self.update_checked_ms)

    def read_lines(self) -> list:
        """[(None or the other computer's label, why)]: where chats waiting on you may be missing,
        because Claude Buddy cannot read them (cb.read_problem)."""
        return ([(None, self.read_problem)] if self.read_problem else []) + list(self.remote_read)


def add_version_line(menu, buddy):
    """The version and the last update check, greyed out, at the bottom of a right-click menu."""
    act = menu.addAction(buddy.version_line().replace("&", "&&"))
    act.setEnabled(False)
    return act


def add_settings_lines(menu, buddy):
    """The bottom of every right-click menu: "Settings…", then the version line."""
    menu.addSeparator()
    menu.addAction("Settings…").triggered.connect(buddy.open_settings)
    return add_version_line(menu, buddy)


# --------------------------------------------------------------------------- #
# The list in the top-right corner
# --------------------------------------------------------------------------- #
class _Clickable(QFrame):
    clicked = pyqtSignal()

    def __init__(self, name: str, tip: str = ""):
        super().__init__()
        self.setObjectName(name)
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)
        if tip:
            self.setToolTip(tip)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.rect().contains(ev.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)


class _Button(_Clickable):
    """A small button on a clickable row: its click is its own, never also the row's."""

    def mousePressEvent(self, ev):
        ev.accept()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.rect().contains(ev.pos()):
            self.clicked.emit()
        ev.accept()                                  # not passed on to the row (it would open the chat)


class _Handle(_Clickable):
    """The panel header: a click folds or unfolds the list, a drag moves the panel."""

    def __init__(self, panel, tip: str):
        super().__init__("head", tip)
        self.panel = panel
        self._press = None              # global point of the left-button press
        self._dragged = False

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return super().mousePressEvent(ev)
        self._press, self._dragged = ev.globalPos(), False
        self.panel.drag_start()
        ev.accept()

    def mouseMoveEvent(self, ev):
        if self._press is not None:
            delta = ev.globalPos() - self._press
            if self._dragged or delta.manhattanLength() >= QApplication.startDragDistance():
                self._dragged = True             # a drag, not a click, even when locked
                if not self.panel.locked:
                    self.setCursor(Qt.SizeAllCursor)
                    self.panel.drag_to(delta)
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.LeftButton or self._press is None:
            return super().mouseReleaseEvent(ev)
        dragged, self._press = self._dragged, None
        self.panel.drag_end(dragged and not self.panel.locked)
        if not dragged:
            super().mouseReleaseEvent(ev)            # a click: fold or unfold


def _rect(r) -> tuple:
    return r.x(), r.y(), r.width(), r.height()


def _label(text: str, *, name: str = "", size: float = 9, bold: bool = False, colour: str = "") -> QLabel:
    lab = QLabel(text)
    font = QFont(FONT_FAMILY) if FONT_FAMILY else QFont()
    font.setPointSizeF(size * FONT_SCALE * UI_SCALE)
    font.setWeight(QFont.DemiBold if bold else QFont.Normal)
    lab.setFont(font)
    lab.setTextFormat(Qt.PlainText)
    lab.setAttribute(Qt.WA_TransparentForMouseEvents)
    if name:
        lab.setObjectName(name)
    if colour:
        lab.setStyleSheet(f"color: {colour};")
    return lab


def _elided(lab: QLabel, text: str, width: int) -> QLabel:
    lab.setText(QFontMetrics(lab.font()).elidedText(text, Qt.ElideRight, width))
    return lab


def _age(r, size: float = 8) -> QLabel:
    """A row's waiting time: new (cb.freshness) in a small tag tinted with its dot's colour,
    then light grey, then dim; a pin's day as it is."""
    lab = _label(r.age, name="age", size=size, bold=r.fresh == "fresh" and not r.pinned)
    if r.pinned:
        return lab
    if r.fresh == "fresh":
        c = QColor(DOT_COLOURS.get(r.kind, DOT_COLOURS[cb.KIND_NEEDS_YOU]))
        lab.setStyleSheet(f"color: {c.name()}; background: rgba({c.red()}, {c.green()}, {c.blue()}, {FRESH_TINT});"
                          " border-radius: 4px; padding: 0px 5px;")
    else:
        lab.setStyleSheet(f"color: {AGE_COLOURS[r.fresh]};")
    return lab


def head_lines(waiting, paused: bool = False, *, blind: bool = False, snoozed: int = 0) -> tuple:
    """The list's header in two lines: (headline, its colour, the small line under it).
    The headline is the most urgent count ('2 need you', in its dot's colour); the small
    line, the others, the chats snoozed and 'reminders paused' ('1 to review · 1 working ·
    1 snoozed').
    'Nothing waiting' when empty, 'Can't tell what waits' when it cannot read the chats (blind)."""
    counts = [(f"{PIN_MARK} " if kind == cb.KIND_DUE else "") + f"{n} {words}"
              for n, words, kind in cb.head_counts(waiting)]
    kinds = [kind for _n, _w, kind in cb.head_counts(waiting)]
    if counts:
        headline, colour, rest = counts[0], DOT_COLOURS.get(kinds[0]) if kinds[0] in HEAD_KINDS else "", counts[1:]
    else:
        headline, colour, rest = ("Can't tell what waits", WARN_COLOUR, []) if blind else ("Nothing waiting", "", [])
    return headline, colour, " · ".join(rest + ([f"{snoozed} snoozed"] if snoozed else [])
                                        + (["reminders paused"] if paused else []))


def _hairline() -> QFrame:
    """The thin line between two chat trees in the list."""
    line = QFrame()
    line.setObjectName("hair")
    line.setFixedHeight(1)
    line.setStyleSheet(f"QFrame#hair {{ background: {HAIRLINE}; border: none; }}")
    return line


def _tag(computer: str, color: str) -> QLabel:
    """The name of the computer a chat runs on, in that computer's colour (never colour alone)."""
    lab = _label(computer, name="tag", size=7.5, bold=True)
    ink = _ink(color)
    lab.setStyleSheet(f"color: {ink}; border: 1px solid {ink}; border-radius: 4px; padding: 0px 4px;")
    return lab


PALETTE = (("Green", "#34d399"), ("Violet", "#c084fc"), ("Teal", "#2dd4bf"), ("Pink", "#f472b6"),
           ("Lime", "#a3e635"), ("Cyan", "#22d3ee"), ("Red", "#f87171"), ("White", "#e5e7eb"))
# never the dots' amber or blue, so a computer's colour is never read as a chat's status


def _waited(r) -> str:
    """'Waiting since 14:32' (the clock time, next to the duration shown in the row)."""
    if r.kind == cb.KIND_HANDED:
        return "Its last turn ended " + r.since.replace("since ", "", 1)
    if r.read:
        return "Read: you opened it after it finished. Ready " + r.since
    if r.pinned:
        return "Pinned for later: " + ("back in the list " + r.age if r.age != "No date" else "no date")
    if r.kind == cb.KIND_DUE:
        return "Back from your Desk " + r.since + ". Open it, or pin it again"
    return {cb.KIND_FINISHED: "Finished, not opened, ", cb.KIND_WORKING: "Working ",
            cb.KIND_STUCK: "Looks stuck: nothing new "}.get(r.kind, "Waiting ") + r.since


def _hint(r) -> str:
    """What a click on this chat's row does."""
    if r.source:
        return (f"On the {r.source}: click to bring its window to the front" if cb.MAC
                else f"On the {r.source}: open it there")
    if r.kind == cb.KIND_HANDED:
        return "Its work went on in that chat: click to open it."
    return "Click to open this chat."


def _desk_line(buddy, width: int, size: float = 8.5, *, open_: bool = False, on_click=None) -> QWidget:
    """'▤ Desk · 2 pinned · 3 gone quiet ▸' at the bottom of the list; a small orange dot
    (no glow) when a pinned chat needs an answer. A click unfolds the Desk under it, or
    folds it back (on_click)."""
    line = _Clickable("later", "Your Desk: chats pinned for later and chats gone quiet.\n"
                               + ("Click to fold it." if open_ else "Click to show them here."))
    ll = QHBoxLayout(line)
    ll.setContentsMargins(8, 3, 8, 3)
    ll.setSpacing(6)
    ll.addWidget(_label("▤", name="more", size=size))
    if any(p.kind in cb.NEEDS_KINDS for p in buddy.desk_items()):
        ll.addWidget(_label("●", colour=DOT_COLOURS[cb.KIND_NEEDS_YOU], size=6))
    ll.addWidget(_elided(_label("", name="more", bold=True, size=size), buddy.desk_line(), width - 60), 1)
    ll.addWidget(_label("▾" if open_ else "▸", name="chevron", size=size))
    line.clicked.connect(on_click or buddy.open_desk)
    return line


def _desk_window_line(more: int, width: int, size: float = 8.5) -> QWidget:
    """The unfolded Desk's last line: '+ 11 more · open the Desk window ›' (or just the
    window: Done this week, notes)."""
    line = _Clickable("later", "The Desk in a window of its own: everything pinned and gone quiet, "
                               "done this week, notes and days.")
    ll = QHBoxLayout(line)
    ll.setContentsMargins(22, 2, 8, 2)
    text = (f"+ {more} more · " if more else "") + "open the Desk window ›"
    ll.addWidget(_elided(_label("", name="more", size=size), text, width - 30), 1)
    return line


def desk_unfolded(buddy, now: int, limit: int) -> tuple:
    """(pinned rows, gone-quiet rows, how many did not fit) of the unfolded Desk: the pins
    first, then the chats gone quiet, newest first, `limit` rows in all."""
    pins = cb.desk_rows(buddy.desk_items(), now)
    quiet, _more = cb.panel_rows(buddy.quiet, now, limit=500)
    quiet = [replace(r, stale=True, depth=0) for r in quiet if r.kind != cb.KIND_GROUP]
    shown_pins = pins[:limit]
    shown_quiet = quiet[:max(0, limit - len(shown_pins))]
    return shown_pins, shown_quiet, len(pins) + len(quiet) - len(shown_pins) - len(shown_quiet)


def _focus_line(buddy, width: int, size: float = 8.5) -> QWidget:
    """'7 on the go, more than 6 · pin “Contoso renewals”?': the list holds more chat trees than
    focus_limit; a click offers to pin the least recently active one."""
    n, (sid, title) = buddy.focus
    line = _Clickable("later", f"{n} chat trees in the list, your limit is {buddy.settings.focus_limit} "
                               f"(focus_limit).\nClick to pin the quietest one for later: {title}")
    ll = QHBoxLayout(line)
    ll.setContentsMargins(8, 3, 8, 3)
    ll.addWidget(_elided(_label("", name="more", size=size),
                         f"{n} on the go, more than {buddy.settings.focus_limit} · pin “{title}”?", width - 30), 1)
    line.clicked.connect(lambda: ask_pin(buddy, sid))
    return line


def _ago(now: int, ms: int) -> str:
    """'now' under a minute, else cb.age_text ('12 min', '2h 05m', '3 d')."""
    return "now" if now - ms < cb.MIN else cb.age_text(now - ms)


def _count_pill(n: int, colour: str) -> QLabel:
    """A small count in a dot's colour, on a dark tint of it (the Projects tab)."""
    c = QColor(colour)
    lab = _label(str(n), bold=True, size=7.5)
    lab.setStyleSheet(f"color: {c.name()}; background: rgba({c.red()}, {c.green()}, {c.blue()}, 50);"
                      " border-radius: 7px; padding: 0px 6px;")
    return lab


def _read_line(who: str | None, text: str, width: int, size: float = 8) -> QWidget:
    """'⚠ Claude's chat files changed: Claude Buddy can't read them' (cb.read_problem), here or on
    another computer ('⚠ Cloud PC: ...'): why chats waiting on you may be missing from the list."""
    line = QFrame()
    line.setToolTip(cb.READ_HINT)
    ll = QHBoxLayout(line)
    ll.setContentsMargins(8, 2, 8, 2)
    lab = _label("⚠ " + (f"{who}: " if who else "") + text, colour=WARN_COLOUR, size=size)
    lab.setWordWrap(True)
    lab.setFixedWidth(width)
    ll.addWidget(lab, 1)
    return line


DONE_TIP = ("Done, or answered somewhere else (Teams, a call): hide this chat until it has something new")


def add_chat_actions(menu, buddy, sid: str):
    """A chat's right-click actions: pin it for later (or change its pin, or bring it back),
    open the Desk; done. A chat that waits on you can be snoozed for a while first."""
    w = next((x for x in buddy.waiting if x.desktop_id == sid), None)
    if w is not None and w.kind in (cb.KIND_NEEDS_YOU, cb.KIND_STUCK, cb.KIND_REVIEW) and not w.read:
        for minutes, text in cb.SNOOZE_CHOICES:
            menu.addAction(text).triggered.connect(lambda _=False, m=minutes: buddy.snooze(sid, m))
        menu.addSeparator()
    if buddy.is_set_aside(sid) or buddy.pins.get(sid, {}).get("on"):
        if sid in buddy.later_ids:
            menu.addAction("Change its pin…").triggered.connect(lambda: ask_pin(buddy, sid))
        menu.addAction("Back to the list").triggered.connect(lambda: buddy.set_aside(sid, False))
    else:
        menu.addAction("Pin for later…").triggered.connect(lambda: ask_pin(buddy, sid))
    menu.addAction(buddy.desk_line().replace("Desk", "Open the Desk", 1)).triggered.connect(buddy.open_desk)
    if buddy._find(sid) is not None or buddy.pins.get(sid, {}).get("on"):
        menu.addAction("Done, or answered elsewhere: hide this chat until it has something new").triggered.connect(
            lambda: buddy.mark_done(sid))


def _bar(r, name: str = "row") -> str:
    """The style of a row's left edge: its computer's colour on the top chat of a tree, lit
    only while the tree has something for you (dim grey otherwise); the chats under it keep
    their dot, the same room left empty so text lines up."""
    if not r.computer:
        return ""
    return f"QFrame#{name} {{ border-left: 3px solid {_bar_colour(r) if not r.depth else 'transparent'}; }}"


def _bar_colour(r) -> str:
    return r.color if r.hot else BAR_IDLE


def _target(r) -> str:
    """The chat a click on this row opens: where a handed chat's work is now, on this computer."""
    return r.to if r.to and not r.source else r.desktop_id


def color_menu(parent, panel) -> QMenu:
    """The colours this computer can take, the current one checked, then "Other colour…"."""
    menu = QMenu(parent)
    current = (panel.buddy.share.color if panel.buddy.share else "").lower()
    for name, value in PALETTE:
        swatch = QPixmap(14, 14)
        swatch.fill(QColor(value))
        act = menu.addAction(QIcon(swatch), name)
        act.setCheckable(True)
        act.setChecked(value == current)
        act.triggered.connect(lambda _=False, v=value: panel.set_color(v))
    menu.addSeparator()
    menu.addAction("Other colour…").triggered.connect(panel.pick_color)
    return menu


def _color_button(panel, here: str, color: str) -> QWidget:
    """The computer's name in the header, in its colour; a click opens color_menu (and
    neither folds nor drags the header)."""
    btn = _Button("tagbtn", f"{here}: this computer's colour in every list. Click to change it.")
    bl = QHBoxLayout(btn)
    bl.setContentsMargins(0, 0, 0, 0)
    bl.addWidget(_tag(here, color))
    btn.clicked.connect(lambda: color_menu(btn, panel).exec_(QCursor.pos()))
    return btn


def _indented(row: QWidget, indent: int) -> QWidget:
    """The row moved right by `indent`, its coloured bar with it, so a chat tree reads by level."""
    if not indent:
        return row
    holder = QWidget()
    hl = QHBoxLayout(holder)
    hl.setContentsMargins(indent, 0, 0, 0)
    hl.setSpacing(0)
    hl.addWidget(row)
    return holder


def _two_lines(lab: QLabel, text: str, width: int) -> QLabel:
    """`text` on at most two lines of `width`, broken between words, the rest cut with "…"."""
    fm = QFontMetrics(lab.font())
    words, first = text.split(), ""
    while words and fm.horizontalAdvance((first + " " + words[0]).strip()) <= width:
        first = (first + " " + words.pop(0)).strip()
    if not first:                                # one long word: cut it on the first line
        return _elided(lab, text, width)
    rest = " ".join(words)
    lab.setText(first + ("\n" + fm.elidedText(rest, Qt.ElideRight, width) if rest else ""))
    lab.setToolTip(text if rest and fm.horizontalAdvance(rest) > width else "")
    return lab


def _choices(choices, width: int) -> QWidget:
    """The answers Claude offered with its question, as small grey tags on one line ("+2"
    for those that do not fit); click the chat to answer."""
    box = QWidget()
    line = QHBoxLayout(box)
    line.setContentsMargins(0, 2, 0, 0)
    line.setSpacing(4)
    style = (f"color: {T['text2']}; background: {T['chip']}; border: 1px solid {T['hairline']}; "
             f"border-radius: 4px; padding: 0px 4px;")
    used = 0
    for i, text in enumerate(choices):
        tag = _elided(_label("", name="choice", size=7.5), text, 110)
        tag.setStyleSheet(style)
        w = tag.sizeHint().width() + 4
        rest = len(choices) - i - 1
        if used + w + (28 if rest else 0) > width and i:
            more = _label(f"+{len(choices) - i}", name="more", size=7.5)
            line.addWidget(more)
            break
        line.addWidget(tag)
        used += w
    line.addStretch(1)
    return box


def _client_tag(client: str) -> QLabel:
    lab = _label(client, name="client", size=7.5)
    lab.setStyleSheet(f"color: {CLIENT_COLOUR}; border: 1px solid {T['client_border']}; border-radius: 4px; padding: 0px 4px;")
    return lab


class _HeadDot(QWidget):
    """The dot before the header's large count, in its colour. When a chat starts waiting
    for you it grows and sends out a ring (level 0 to 1, from the list's alert)."""

    def __init__(self, colour: str, level: float = 0.0):
        super().__init__()
        self.colour, self.level = colour, level
        side = round(18 * UI_SCALE)              # grows with the list's size
        self.setFixedSize(side, side)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def set_level(self, level: float):
        if level != self.level:
            self.level = level
            self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c, g, k = QPointF(self.width() / 2, self.height() / 2), self.level, self.width() / 18
        if g:
            ring = QColor(self.colour)
            ring.setAlpha(int(150 * g))
            p.setPen(QPen(ring, 1.5 * k))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, (4.5 + 4 * g) * k, (4.5 + 4 * g) * k)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.colour))
        p.drawEllipse(c, (4.5 + 1 * g) * k, (4.5 + 1 * g) * k)


class _Breath(QObject):
    """One timer moves every slowly breathing mark (the glow of a dot that needs you, the
    fading ring of a working chat) BREATH_TICK_MS apart, all in step: far cheaper than an
    animation per dot at 60 frames a second. A mark whose widget is gone drops out."""

    def __init__(self):
        super().__init__()
        self.marks: list = []                    # (effect, its setter, value at rest, value at the peak)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    def add(self, effect, setter, rest: float, peak: float):
        self.marks.append((effect, setter, rest, peak))
        setter(effect, rest)
        if not self.timer.isActive():
            self.timer.start(BREATH_TICK_MS)
        return self

    def running(self) -> bool:
        return self.timer.isActive()

    def _tick(self):
        k = 0.5 - 0.5 * math.cos(2 * math.pi * (time.monotonic() * 1000 % GLOW_PERIOD_MS) / GLOW_PERIOD_MS)
        alive = []
        for mark in self.marks:
            effect, setter, rest, peak = mark
            try:
                setter(effect, rest + (peak - rest) * k)
                alive.append(mark)
            except RuntimeError:                 # its dot was deleted with its row
                pass
        self.marks = alive
        if not alive:
            self.timer.stop()


BREATH = None                   # the one _Breath, made with the first dot (a QApplication is needed)


def _breath() -> "_Breath":
    global BREATH
    if BREATH is None:
        BREATH = _Breath()
    return BREATH


def _dot(kind: str, activity: str | None = None, lit: bool = True, read: bool = False) -> QLabel:
    """The status dot; "lit" when the chat needs an answer: a glow that slowly breathes,
    so it stands out from the ones to review and the finished ones (lit=False: no glow, for
    the Later part). A ring for a chat with nothing for you now: dim amber when its work
    went to another chat; while a turn is running, what it is doing (🔨, ✏️, 🔎...) or a pale
    ring, slowly fading in and out."""
    if kind == cb.KIND_WORKING and activity in cb.ACTIVITIES:
        lab = _label(cb.ACTIVITIES[activity][0], size=8)
    elif kind == cb.KIND_DUE:                        # back from the Desk: its pin
        lab = _label(PIN_MARK, size=8)
    elif kind == cb.KIND_STUCK:                      # a warning sign: a shape, not a colour alone
        lab = _label("⚠", colour=DOT_COLOURS[cb.KIND_STUCK], size=8, bold=True)
    else:                                            # a review you opened since: a blue ring
        lab = _label("○" if kind in RINGS or read else "●", colour=DOT_COLOURS.get(kind, DOT_COLOURS[cb.KIND_FINISHED]))
    if kind == cb.KIND_WORKING:
        fade = QGraphicsOpacityEffect(lab)
        lab.setGraphicsEffect(fade)
        lab.pulse = _breath().add(fade, QGraphicsOpacityEffect.setOpacity, 1.0, 0.3)
    if kind == cb.KIND_NEEDS_YOU and lit:
        glow = QGraphicsDropShadowEffect(lab)
        glow.setColor(QColor(GLOW_COLOUR))
        glow.setBlurRadius(6)
        glow.setOffset(0, 0)
        lab.setGraphicsEffect(glow)
        lab.pulse = _breath().add(glow, QGraphicsDropShadowEffect.setBlurRadius, 6.0, 24.0)
    return lab


# --------------------------------------------------------------------------- #
# Native window bits: on every desktop (macOS), clicks passing through (the edge line)
# --------------------------------------------------------------------------- #
def _native() -> bool:
    """A real window system (not the offscreen test platform), where native calls are safe."""
    return QApplication.instance() is not None and QApplication.platformName() in ("windows", "cocoa")


def _objc():
    import ctypes
    import ctypes.util
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc, ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value


def _mac_window(widget, *, ignore_mouse: bool) -> bool:
    """macOS: the widget's NSWindow on every desktop and over full-screen apps, never hidden
    when the app is not active, and ignoring the mouse (the edge line) or not. To re-apply
    after every show; never through Qt's WindowTransparentForInput (it recreates the window)."""
    import ctypes
    objc, addr = _objc()
    sel = objc.sel_registerName
    # one exact prototype per call: objc_msgSend must not be called as a variadic on arm64
    send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
    send_bool = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)(addr)
    send_ulong = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(addr)
    window = send_id(int(widget.winId()), sel(b"window"))
    if not window:
        return False
    send_ulong(window, sel(b"setCollectionBehavior:"), (1 << 0) | (1 << 8))  # all Spaces, full-screen auxiliary
    send_bool(window, sel(b"setHidesOnDeactivate:"), False)
    send_bool(window, sel(b"setIgnoresMouseEvents:"), ignore_mouse)
    return True


def set_click_through(widget, on: bool) -> bool:
    """Clicks pass through the widget (on) or not. Windows: WS_EX_TRANSPARENT only; the
    window is already WS_EX_LAYERED (translucent, Qt's opacity needs it) and stays so.
    macOS: _mac_window, which also puts it on every desktop: to call after every show.
    False when it could not be done. Never raises."""
    try:
        if not _native():
            return False
        if os.name == "nt":
            import ctypes
            user32 = ctypes.windll.user32
            get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get.restype, get.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int]
            put.restype, put.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            hwnd = int(widget.winId())
            style = get(hwnd, -20)                                     # GWL_EXSTYLE
            new = style | 0x20 if on else style & ~0x20                # WS_EX_TRANSPARENT
            if new != style:
                put(hwnd, -20, new)
            return True
        if cb.MAC:
            return _mac_window(widget, ignore_mouse=on)
    except Exception:
        pass
    return False


# --------------------------------------------------------------------------- #
# Docked mode (Windows): the strip is an app bar, so maximized windows stop at it
# --------------------------------------------------------------------------- #
ABM_NEW, ABM_REMOVE, ABM_QUERYPOS, ABM_SETPOS = 0, 1, 2, 3
ABN_POSCHANGED, ABN_FULLSCREENAPP = 1, 2
ABE = {"left": 0, "top": 1, "right": 2, "bottom": 3}
DOCK_FILE = "claude_buddy_dock.json"           # the app bars of this run, to remove after a crash


def _win32():
    import ctypes
    from ctypes import wintypes

    class APPBARDATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                    ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]
    shell32, user32 = ctypes.windll.shell32, ctypes.windll.user32
    shell32.SHAppBarMessage.restype = ctypes.c_size_t
    shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(APPBARDATA)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    return ctypes, wintypes, APPBARDATA, shell32, user32


def appbar(msg: int, hwnd: int, *, callback: int = 0, edge: str = "right", rect=None) -> tuple:
    """SHAppBarMessage for the strip's window; the (left, top, right, bottom) it left in rc."""
    ctypes, wintypes, APPBARDATA, shell32, _user32 = _win32()
    abd = APPBARDATA()
    abd.cbSize = ctypes.sizeof(APPBARDATA)
    abd.hWnd = hwnd
    abd.uCallbackMessage = callback
    abd.uEdge = ABE.get(edge, 2)
    if rect is not None:
        abd.rc.left, abd.rc.top, abd.rc.right, abd.rc.bottom = rect
    shell32.SHAppBarMessage(msg, ctypes.byref(abd))
    return abd.rc.left, abd.rc.top, abd.rc.right, abd.rc.bottom


def monitor_rects() -> dict:
    """{device name ("\\\\.\\DISPLAY1", as QScreen.name()): (left, top, right, bottom)} in
    real pixels, for every monitor. {} on failure."""
    try:
        ctypes, wintypes, _abd, _shell32, user32 = _win32()

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD), ("szDevice", ctypes.c_wchar * 32)]
        out = {}
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                  wintypes.LPARAM)

        def each(hmon, _hdc, _rc, _data):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                out[info.szDevice] = (r.left, r.top, r.right, r.bottom)
            return True
        user32.EnumDisplayMonitors(None, None, proc(each), 0)
        return out
    except Exception:
        return {}


def left_button_down() -> bool | None:
    """The left mouse button is down right now, whichever app is in front; None when this
    cannot be told. Never raises."""
    try:
        if not _native():
            return None
        import ctypes
        if os.name == "nt":
            user32 = ctypes.windll.user32
            vk = 0x02 if user32.GetSystemMetrics(23) else 0x01   # SM_SWAPBUTTON: the physical right one
            return bool(user32.GetAsyncKeyState(vk) & 0x8000)
        if cb.MAC:
            objc, addr = _objc()
            pressed = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(addr)(
                objc.objc_getClass(b"NSEvent"), objc.sel_registerName(b"pressedMouseButtons"))
            return bool(pressed & 1)
    except Exception:
        pass
    return None


class EdgeLine(QWidget):
    """Edge mode: the small tab the tucked-away list leaves on the screen's edge: a dot and
    the header's large count ("2", need you), in the colour of what waits (amber, blue), or
    a grey dot. Its dot pulses with the list's alert. Clicks go through it to the window
    under it (a
    scrollbar is often there): the panel watches where the pointer rests instead
    (ClaudePanel._edge_poll), and the pointer on it brings the list out."""

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.colour = EDGE_IDLE
        self.side = "right"
        self.hot = False                         # the pointer is on it: it sticks out a little more
        self.text = ""                           # the header's large count ("" none)
        self.glow = 0.0                          # the list's alert, 0 to 1
        self._font = _label("", bold=True, size=8.5).font()

    def set_look(self, colour: str, side: str, hot: bool = False, text: str | None = None):
        text = self.text if text is None else text
        if (colour, side, hot, text) != (self.colour, self.side, self.hot, self.text):
            self.colour, self.side, self.hot, self.text = colour, side, hot, text
            self.update()

    def set_glow(self, glow: float):
        if glow != self.glow:
            self.glow = glow
            self.update()

    def tab_width(self) -> int:
        """Its width: room for the dot, the count, and to stick out more under the pointer."""
        text = QFontMetrics(self._font).horizontalAdvance(self.text) + 8 if self.text else 0
        return max(EDGE_LINE_W - 12, 8 + 8 + text + 8) + 6

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        body = w - (0 if self.hot else 6)        # the part out on the screen
        left = self.side == "left"
        x = 0 if left else w - body
        r = QRectF(x - 10 if left else x + 0.5, 0.5, body + 9.5, h - 1)   # its screen side off the edge: square
        p.setClipRect(QRectF(0, 0, w, h))
        p.setPen(QPen(_mix(BORDER, self.colour, 0.5), 1))
        p.setBrush(QColor(SURFACE))
        p.drawRoundedRect(r, 8, 8)
        tint = QColor(self.colour)
        tint.setAlpha(40)
        p.setBrush(tint)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 7, 7)
        cx = (8 if left else x + 8)              # the dot, then the count, in the visible part
        if left:
            cx = body - (8 + 8 + (QFontMetrics(self._font).horizontalAdvance(self.text) + 8 if self.text else 0) + 8) + 8
        c, g = QPointF(cx + 4, h / 2), self.glow      # the dot; with the alert, it grows and rings
        if g:
            ring = QColor(self.colour)
            ring.setAlpha(int(150 * g))
            p.setPen(QPen(ring, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 4 + 4 * g, 4 + 4 * g)
            p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.colour))
        p.drawEllipse(c, 4 + 1.2 * g, 4 + 1.2 * g)
        if self.text:
            p.setPen(QColor(self.colour) if not T.get("light") else QColor(T["text"]))
            p.setFont(self._font)
            p.drawText(QRectF(cx + 16, 0, w, h), Qt.AlignVCenter | Qt.AlignLeft, self.text)

    def showEvent(self, ev):
        super().showEvent(ev)
        set_click_through(self, True)             # macOS: also on every desktop


class ClaudePanel(QWidget):
    """The waiting chats in a small always-on-top list in the top-right corner,
    just under a maximized window's close X, newest first and growing downward
    (away from Windows notifications): click a chat to open it, click the header to fold
    the list into a one-line pill. Drag the header to move it anywhere on any screen:
    it stays there, also after a restart (<data_dir>/claude_buddy_panel.json), keeping
    its nearer side in place when it folds. The ✓ on a row marks that chat done (gone
    until it ends a new turn). Right-click: done, bring the done chats back, lock the
    position, or back to the top-right corner. Shown only by the process that reminds
    (the lock holder), only while a chat waits, and never takes the keyboard focus."""

    def __init__(self, buddy: ClaudeBuddy):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.buddy = buddy
        self.collapsed = buddy.settings.panel_collapsed
        self.rows: list = []                  # the row frames, for tests
        self.done_buttons: list = []          # their ✓ buttons, for tests
        self.tags: list = []                  # the header's computer tag (sync on), for tests
        self.client_lines: list = []          # "Cloud PC: Contoso · 1h 25m today", for tests
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)       # it is never the active window
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)  # macOS hides tool windows of inactive apps
        self.setAttribute(Qt.WA_TranslucentBackground)
        first = cb.load_panel_state()
        self.theme = apply_theme(first["theme"])                   # this computer's colours
        self.size_name = apply_size(first["size"])                 # ... and size
        self.setStyleSheet(PANEL_CSS)
        frame = QFrame()
        frame.setObjectName("panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW, SHADOW, SHADOW, SHADOW)   # room for its shadow (paintEvent)
        outer.setSizeConstraint(QLayout.SetFixedSize)    # the window shrinks and grows with its content
        outer.addWidget(frame)
        self.frame = frame
        self.edge = None                         # the status edge's colour, None: no edge
        self._glow = 0.0                         # the header dot's pulse now, 0 to 1
        self.head_dot = None
        self._busy = False                       # more chats wait for you than usual: the bar's light sweeps
        self._sweep = None                       # where that light is along the bar, 0 to 1; None: none
        self._sweep_at = None                    # time.monotonic() the running sweep began
        self._sweeps_left = 0
        self._sweep_end = 0.0
        self._seen_urgent: set = set()           # the chats waiting for you it already pulsed for
        self._pulse_at = None                    # time.monotonic() the last pulse began, None: none running
        self._breathe = False                    # a chat needs you: the edge breathes after the pulse
        self._breath_from = 0.0
        self._alert_timer = QTimer(self)
        self._alert_timer.timeout.connect(self._alert_tick)
        self.box = QVBoxLayout(frame)
        self.box.setContentsMargins(6, 6 + EDGE_W // 2, 6, 6)
        self.content = None
        state = cb.load_panel_state()
        self.anchor = state["anchor"]            # None: the top-right corner
        self.locked = state["locked"]
        self.mode = cb.effective_mode(state["mode"] or buddy.settings.panel_mode)
        self.dock_choice = state["dock"]         # docked: the edge picked for each screen in its menu
        self.color_choice = state["color"]       # this computer's colour, picked in the header
        self.list_hidden = state["hidden"]       # put away by the user: the tray icon brings it back
        self.desk_open = state["desk_open"]      # the Desk unfolded under the list
        self._usual = state["usual"]             # how many chats usually wait for you (cb.update_usual)
        self._usual_at = self._usual_saved = time.monotonic()
        buddy.set_color(self.color_choice)
        self.tucked = self.mode == "edge"        # edge mode: put away behind its line on the screen's edge
        self.line = None                         # ... that line (EdgeLine), made on first use
        self._edge_timer = QTimer(self)
        self._edge_timer.timeout.connect(self._edge_poll)
        self._rest_since = None                  # edge: since when the pointer rests on the line (monotonic)
        self._away_since = None                  # ... since when it is away from the list out of it
        self._fade = None                        # the running fade in or out
        self._cursor = QCursor.pos               # where the pointer is (tests put their own)
        self._drag_from = None                  # the panel's position when a header press began
        self._drag_at = 0.0                      # ... and when (time.monotonic)
        self.desk_line = None                   # the line that opens the Desk, for tests
        self.focus_line = None                   # "7 on the go, more than 6", for tests
        self.tab = "waiting"                     # the list's tab: "waiting" (as always), "projects" or "settings"
        self.settings_form = None                # Settings tab: its form, kept while the tab stays open
        self.settings_scroll = None              # ... in this scroll area
        self.held_back = False                   # a rebuild held back while typing in the Settings tab
        self.project = None                      # Projects tab: the project picked (casefolded name), None: all
        self.tabs: dict = {}                     # {tab: its button}, for tests
        self.chips: dict = {}                    # Projects tab: {project name or "All": its chip}, for tests
        self.project_lines: dict = {}            # ... all of them: {project name: its line}, for tests
        self.project_rows: list = []             # ... one of them: its chats' rows, for tests
        self.project_done: list = []             # ... and the ✓ on those that are for you, for tests
        self.warn_lines: list = []               # "⚠ Claude's chat files changed: ...", for tests
        self._stale = False                      # a poll came in during that press
        buddy.panel = self
        self.dock = DockManager(self) if os.name == "nt" else None   # the Mac's docked form: its menu bar
        buddy.changed.connect(self.refresh)

    def wanted(self) -> bool:
        """Shown by the process that reminds, while a chat waits or Time Tracker says which
        client you are on (here or on your other computer); not in docked mode (the strips),
        nor while the user has hidden it."""
        b = self.buddy
        projects = self.tab in ("projects", "settings")
        return bool(b.settings.panel and not self.list_hidden and (self.mode != "docked" or projects)
                    and b.holds_lock()
                    and (projects or b.waiting or b.later or b.quiet or b.current or b.remote_current
                         or b.read_lines()))

    def show_tab(self, tab: str):
        """The list on this tab ("waiting", "projects" or "settings"), shown and unfolded."""
        tab = tab if tab in ("waiting", "projects", "settings") else "waiting"
        if self.settings_form is not None and tab != "settings":
            self.settings_form.flush()           # what was typed, saved
            self.settings_scroll.hide()
            self.settings_scroll.deleteLater()
            self.settings_form = self.settings_scroll = None
        self.tab = tab
        self._set_focusable(tab == "settings")
        if tab != "waiting" and self.list_hidden:
            self.set_hidden(False)
        self.collapsed = False
        if self.mode == "edge" and self.tucked:
            self.reveal()
            return
        self.refresh()

    def _set_focusable(self, on: bool):
        """Settings tab: the list can take the keyboard (its boxes, once clicked); otherwise
        never, so it never takes it from the window you work in. Changing it hides the
        window: the refresh that follows shows it again (and redoes the macOS settings)."""
        if bool(self.windowFlags() & Qt.WindowDoesNotAcceptFocus) != bool(on):
            return
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not on)
        self.setAttribute(Qt.WA_ShowWithoutActivating, not on)

    def pick_project(self, key: str | None):
        """Projects tab: one project's chats (its casefolded name), or all the projects (None)."""
        self.project = key
        self.refresh()

    def set_hidden(self, on: bool):
        """Hide the list (and the docked strips) until shown again from the tray or menu bar
        icon, also after a restart; the icon, its count and the reminders carry on."""
        self.list_hidden = bool(on)
        self._save()
        self.buddy.changed.emit(len(cb.actionable(self.buddy.waiting)))   # the list, the strips, the tooltip

    def set_color(self, color: str):
        """This computer's colour, picked by clicking its name in the header; kept, and sent
        to the other computers with the next status write."""
        self.color_choice = color
        self._save()
        self.buddy.set_color(color)
        self.buddy.tick()

    def pick_color(self):
        current = self.buddy.share.color if self.buddy.share else "#34d399"
        c = QColorDialog.getColor(QColor(current), None, "Colour of this computer")
        if c.isValid():
            self.set_color(c.name())

    def set_dock_edge(self, screen_name: str, edge: str):
        """Docked: this screen's strip on that edge ("off": none), remembered."""
        self.dock_choice = dict(self.dock_choice, **{screen_name: edge})
        self._save()
        if self.dock is not None:
            self.dock.sync()

    # ------------------------------------------------------------------ #
    # Mode: floating, or edge (tucked away behind a line on the screen's edge until hovered)
    # ------------------------------------------------------------------ #
    def set_mode(self, mode: str):
        self.mode = cb.effective_mode(mode)
        self.tucked = False                          # picked in a menu: stays out until the pointer leaves it
        if self._fade is not None:
            self._fade.stop()
        self.setWindowOpacity(1.0)
        self._save()
        self.refresh()                               # also shows or gives back the docked strips

    def _apply_mode(self):
        """After every show: macOS, on every desktop and over full-screen apps (it loses
        that otherwise); edge mode, watch where the pointer is."""
        set_click_through(self, False)
        self._watch_edge()

    def _watch_edge(self):
        on = self.mode == "edge" and self.wanted()
        if on and not self._edge_timer.isActive():
            self._edge_timer.start(EDGE_POLL_MS)
        elif not on:
            self._edge_timer.stop()
            self._rest_since = self._away_since = None

    def _show_line(self):
        """The tucked list's line: on its side's edge, level with its top, in the colour of
        what waits."""
        screen, anchor = self._where()
        if screen is None:
            return
        if self.line is None:
            self.line = EdgeLine()
        side = anchor["side"] if anchor else "right"
        counts = {kind: n for n, _w, kind in cb.head_counts(self.buddy.waiting)}
        kind = next((k for k in HEAD_KINDS if counts.get(k)), None)   # the header's large count: "2" need you
        self.line.set_look(DOT_COLOURS[kind] if kind else EDGE_IDLE, side, self._rest_since is not None,
                           str(counts[kind]) if kind else "")
        self.line.set_glow(self._glow if kind else 0.0)
        x, y, w, h = cb.edge_line_rect(self.y() + SHADOW, _rect(screen.availableGeometry()), side,
                                       w=self.line.tab_width(), h=EDGE_LINE_H)
        self.line.setGeometry(x, y, w, h)
        self.line.show()
        self.line.raise_()

    def _hide_line(self):
        if self.line is not None:
            self.line.hide()

    def reveal(self):
        """Edge mode: the list comes out of its line, fading in."""
        if self.mode != "edge" or not self.tucked:
            return
        self.tucked, self._rest_since, self._away_since = False, None, None
        self.setWindowOpacity(0.0)
        self.refresh()                               # up to date, shown
        self._fade_to(1.0)

    def tuck(self):
        """Edge mode: the list fades out, back behind its line."""
        if self.mode != "edge" or self.tucked:
            return
        self.tucked, self._rest_since, self._away_since = True, None, None
        self._fade_to(0.0, then=self.refresh)        # refresh: hidden, the line shown

    def _fade_to(self, opacity: float, then=None):
        if self._fade is not None:
            self._fade.stop()
        fade = QPropertyAnimation(self, b"windowOpacity", self)
        fade.setDuration(EDGE_FADE_MS)
        fade.setStartValue(self.windowOpacity())
        fade.setEndValue(opacity)
        if then is not None:
            fade.finished.connect(then)
        fade.start()
        self._fade = fade

    def _edge_poll(self):
        """Edge mode, every EDGE_POLL_MS: the pointer resting EDGE_SHOW_MS on the line, with
        no button down (a scrollbar being dragged), brings the list out; away from the list
        EDGE_HIDE_MS, with no menu or dialog of it open, puts it back."""
        if self.mode != "edge" or not self.wanted():
            self._watch_edge()
            return
        pos, now = self._cursor(), time.monotonic()
        if self.tucked:
            line = self.line
            on = line is not None and line.isVisible() and line.frameGeometry().adjusted(-4, -4, 4, 4).contains(pos)
            if not on or left_button_down():
                self._rest_since = None
            elif self._rest_since is None:
                self._rest_since = now
            elif now - self._rest_since >= EDGE_SHOW_MS / 1000:
                self.reveal()
                return
            if line is not None:
                line.set_look(line.colour, line.side, self._rest_since is not None)
            return
        gap = PANEL_MARGIN + 4                       # the list stands this far from the edge its line was on
        near = self.isVisible() and self.frameGeometry().adjusted(-gap, -10, gap, 10).contains(pos)
        if (near or self.dragging() or QApplication.activePopupWidget() or QApplication.activeModalWidget()
                or self.tab == "settings"):
            self._away_since = None                  # Settings: out until another tab is picked
        elif self._away_since is None:
            self._away_since = now
        elif now - self._away_since >= EDGE_HIDE_MS / 1000:
            self.tuck()

    def hideEvent(self, ev):
        self._drag_from = None                       # a press it had is over
        super().hideEvent(ev)

    def toggle(self):
        self.collapsed = not self.collapsed
        self.refresh()

    def refresh(self, _count=None):
        if self.dock is not None:
            self.dock.sync()
        try:
            if self.dragging():
                self._stale = True                   # rebuilding now would drop the header being dragged
                return
            if self.tab == "settings" and self.settings_form is not None and self.settings_form.typing():
                self.held_back = True                # rebuilt once the keyboard leaves its box
                return
            self.held_back = False
            if not self.wanted():
                self.hide()
                self._hide_line()
                self._watch_edge()
                return
            content = self._build(now_ms())          # before taking the old one away: an error keeps it
            if self.settings_scroll is not None and self.settings_scroll.parentWidget() is not content:
                self.settings_scroll.setParent(None)     # folded: kept for when it unfolds
            if self.content is not None:
                self.box.removeWidget(self.content)
                self.content.hide()                  # deleteLater only runs at the next event loop pass
                self.content.deleteLater()
            self.content = content
            self.box.addWidget(self.content)
            self.layout().activate()                 # the new size now, not at the next layout pass
            self._place()
            if self.mode == "edge" and self.tucked:  # put away: only its line shows
                self.hide()
                self._show_line()
                self._watch_edge()
                return
            self._hide_line()
            self.show()
            self._apply_mode()
        except Exception as e:
            self.buddy.log_error(e)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._place()                                # keep the anchored corner where it is

    # ------------------------------------------------------------------ #
    # Moving it
    # ------------------------------------------------------------------ #
    def drag_start(self):
        self._drag_from, self._drag_at = self.pos(), time.monotonic()

    def dragging(self) -> bool:
        """A header press is going on. Its release can get lost (the Cloud PC's window left
        mid-press, a menu taking the mouse), and the list would then never be rebuilt: a
        press with the button up, or older than DRAG_MAX_S, is over."""
        if self._drag_from is not None and (left_button_down() is False
                                            or time.monotonic() - self._drag_at > DRAG_MAX_S):
            self._drag_from = None
        return self._drag_from is not None

    def drag_to(self, delta):
        if self._drag_from is not None:
            self.move(self._drag_from + delta)

    def drag_end(self, dragged: bool):
        self._drag_from = None
        if dragged:
            g = self.frameGeometry()
            screen = QApplication.screenAt(g.center()) or QApplication.primaryScreen()
            area = _rect(screen.availableGeometry())
            self.anchor = cb.panel_anchor(g.x(), g.y(), g.width(), area)
            snap = cb.snap_side(g.x() + SHADOW, g.width() - 2 * SHADOW, area, near=SNAP_PX)
            if self.mode == "floating" and snap:     # pushed against the screen's side: tucks away there
                self.anchor = dict(self.anchor, side=snap, x=area[0] if snap == "left" else area[0] + area[2])
                self.mode, self.tucked = "edge", False   # out until the pointer leaves it
            elif self.mode == "edge" and not cb.snap_side(g.x() + SHADOW, g.width() - 2 * SHADOW, area,
                                                          near=UNSNAP_PX):
                self.mode = "floating"               # dragged well away from the side: floats there
                self._hide_line()
            self._save()
        if dragged or self._stale:
            self._stale = False
            self.refresh()
            self._watch_edge()

    def set_locked(self, on: bool):
        self.locked = bool(on)
        self._save()
        self.refresh()

    def reset_position(self):
        self.anchor = None
        self._save()
        self.refresh()

    def _save(self):
        cb.save_panel_state({"anchor": self.anchor, "locked": self.locked, "mode": self.mode,
                             "dock": self.dock_choice, "color": self.color_choice, "hidden": self.list_hidden,
                             "desk_open": self.desk_open, "theme": self.theme, "size": self.size_name,
                             "usual": self._usual})

    def set_size(self, name: str):
        """Size: the list (and the Desk, and the Settings tab) grow or shrink at once; remembered."""
        if name == self.size_name:
            return
        self.size_name = apply_size(name)
        self._save()
        desk = self.buddy.desk
        if desk is not None:
            desk.refresh(force=True)
        if self.settings_form is not None:
            self.settings_form.build()           # its letters take the new size too
        self.refresh()

    def set_theme(self, name: str):
        """Colours: the list, the Desk and the docked strips take theme `name` at once; remembered."""
        self.theme = apply_theme(name)
        self._save()
        self.setStyleSheet(PANEL_CSS)
        desk = self.buddy.desk
        if desk is not None:
            desk.setStyleSheet(DESK_CSS)
            desk.refresh(force=True)
        if self.settings_form is not None:
            self.settings_scroll.setStyleSheet(SCROLL_CSS_T.substitute(T))
            self.settings_form.restyle()
            self.settings_form.sync()
        if self.dock is not None:
            for bar in self.dock.bars.values():
                bar.setStyleSheet(PANEL_CSS + DOCK_CSS)
            self.dock.sync()
        if self.line is not None:
            self.line.update()
        self.refresh()

    def toggle_desk(self):
        """Unfold the Desk under the list, or fold it back; remembered."""
        self.desk_open = not self.desk_open
        self._save()
        self.refresh()
        if self.dock is not None:
            self.dock.sync()

    def _desk_budget(self, now_rows: int) -> int:
        """How many Desk rows fit under the list's chat rows, DESK_ROWS at most, 2 at least."""
        screen, _anchor = self._where()
        if screen is None:
            return DESK_ROWS
        free = screen.availableGeometry().height() - PANEL_TOP - PANEL_MARGIN - 170 - now_rows * ROW_H
        return max(2, min(DESK_ROWS, free // ROW_H))

    def _row_id(self, pos) -> str | None:
        """desktop_id of the chat row at pos (panel coordinates), None elsewhere."""
        w = self.childAt(pos)
        while w is not None and w is not self:
            sid = w.property("desktop_id")
            if sid:
                return sid
            w = w.parentWidget()
        return None

    def contextMenuEvent(self, ev):
        menu = QMenu(self)
        sid = self._row_id(ev.pos())
        if sid is not None:
            add_chat_actions(menu, self.buddy, sid)
        else:
            menu.addAction(self.buddy.desk_line().replace("Desk", "Open the Desk", 1)).triggered.connect(
                self.buddy.open_desk)
            menu.addAction("Projects: your chats by folder").triggered.connect(self.buddy.open_projects)
        if self.buddy.hidden:
            menu.addAction(bring_back_text(len(self.buddy.hidden))).triggered.connect(self.buddy.bring_back)
        if self.buddy.snoozed:
            menu.addAction(wake_text(len(self.buddy.snoozed))).triggered.connect(lambda: self.buddy.wake())
        if not menu.isEmpty():
            menu.addSeparator()
        if self.buddy.paused():
            menu.addAction("Resume reminders").triggered.connect(self.buddy.resume)
        else:
            menu.addAction("Pause reminders for 1 hour").triggered.connect(lambda: self.buddy.pause(60))
        add_hide_action(menu, self)
        size_menu = menu.addMenu("Size")
        for key, text in SIZE_NAMES.items():
            act = size_menu.addAction(f"{text} ({round(cb.PANEL_SIZES[key] * 100)}%)")
            act.setCheckable(True)
            act.setChecked(self.size_name == key)
            act.triggered.connect(lambda _=False, k=key: self.set_size(k))
        lock = menu.addAction("Lock position")
        lock.setCheckable(True)
        lock.setChecked(self.locked)
        lock.toggled.connect(self.set_locked)
        add_settings_lines(menu, self.buddy)     # colours, list style, chats from: in Settings
        menu.exec_(ev.globalPos())

    def paintEvent(self, ev):
        """The frame (drawn once, see _frame_picture), then the light sweeping its top bar."""
        p = QPainter(self)
        p.setClipRegion(ev.region())
        p.drawPixmap(0, 0, self._frame_picture())
        if self._sweep is not None and self.edge:
            p.setRenderHint(QPainter.Antialiasing)
            r = QRectF(self.frame.geometry())
            path = QPainterPath()
            path.addRoundedRect(r, 8, 8)
            p.setClipPath(path, Qt.IntersectClip)
            w = r.width() * 0.35
            x = r.x() - w + (r.width() + w) * self._sweep
            light = QLinearGradient(x, 0, x + w, 0)
            for at, alpha in ((0.0, 0), (0.5, 235), (1.0, 0)):
                light.setColorAt(at, QColor(255, 250, 235, alpha))
            p.fillRect(QRectF(x, r.y(), w, EDGE_W), light)

    def _frame_picture(self) -> QPixmap:
        key = (self.size(), self.frame.geometry(), self.edge, THEME, self.devicePixelRatioF())
        if getattr(self, "_picture_key", None) != key:
            ratio = self.devicePixelRatioF()
            pic = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            pic.setDevicePixelRatio(ratio)
            pic.fill(Qt.transparent)
            q = QPainter(pic)
            self._paint_frame(q)
            q.end()
            self._picture, self._picture_key = pic, key
        return self._picture

    def _paint_frame(self, p):
        """A soft shadow, the raised surface, the status edge along its top, its border."""
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = QRectF(self.frame.geometry())
        for i in range(SHADOW, 0, -1):           # layers that add up: darker near the list
            p.setBrush(QColor(0, 0, 0, T["shadow"]))
            p.drawRoundedRect(r.adjusted(-i, -i + 2, i, i + 2), 8 + i, 8 + i)
        path = QPainterPath()
        path.addRoundedRect(r, 8, 8)
        p.fillPath(path, QColor(SURFACE))
        if self.edge:
            p.save()
            p.setClipPath(path)
            p.fillRect(QRectF(r.x(), r.y(), r.width(), EDGE_W), QColor(self.edge))
            p.restore()
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

    def _update_alert(self):
        """A chat starts waiting for you (needs you, back from the Desk, or to review): the
        header's dot pulses PULSES times, then breathes while one needs you. When more chats
        wait for you than usual (cb.busier_than_usual), a light also sweeps the top bar, SWEEPS
        times, then every SWEEP_EVERY_S while it stays so. Nothing while reminders are paused."""
        b = self.buddy
        urgent = {w.desktop_id for w in b.waiting
                  if w.kind in cb.NEEDS_KINDS or (w.kind == cb.KIND_REVIEW and not w.read)}
        now = time.monotonic()
        usual = self._usual
        self._usual, self._usual_at = cb.update_usual(usual, len(urgent), now - self._usual_at), now
        if now - self._usual_saved >= USUAL_SAVE_S:
            self._usual_saved = now
            self._save()
        new, self._seen_urgent = urgent - self._seen_urgent, urgent
        quiet = b.paused()
        self._busy = not quiet and cb.busier_than_usual(len(urgent), usual, at_least=BUSY_MIN)
        if new and not quiet:
            self._pulse_at = now
            if self._busy:
                self._sweeps_left = SWEEPS
        breathe = not quiet and any(w.kind in cb.NEEDS_KINDS for w in b.waiting)
        if breathe and not self._breathe:
            self._breath_from = now
        self._breathe = breathe
        if (self._pulse_at is not None or self._breathe or self._busy or self._sweeps_left) \
                and not self._alert_timer.isActive():
            self._alert_timer.start(ALERT_TICK_MS)

    def _alert_tick(self):
        t, glow, sweep = time.monotonic(), 0.0, None
        if self._pulse_at is not None:
            d = t - self._pulse_at
            if d < PULSES * PULSE_S:
                glow = 0.5 - 0.5 * math.cos(2 * math.pi * d / PULSE_S)
            else:
                self._pulse_at, self._breath_from = None, t
        if self._pulse_at is None and self._breathe:
            glow = BREATH_MAX * (0.5 - 0.5 * math.cos(2 * math.pi * (t - self._breath_from) / BREATH_S))
        if self._sweep_at is not None:
            d = t - self._sweep_at
            if d < SWEEP_S:
                sweep = d / SWEEP_S
            else:
                self._sweep_at, self._sweep_end = None, t
        if self._sweep_at is None and (self._sweeps_left or (self._busy and t - self._sweep_end >= SWEEP_EVERY_S)):
            self._sweeps_left = max(0, self._sweeps_left - 1)
            self._sweep_at, sweep = t, 0.0
        idle = (self._pulse_at is None and not self._breathe and self._sweep_at is None and not self._busy
                and not self._sweeps_left)
        shown = self.isVisible() or (self.line is not None and self.line.isVisible())
        if idle or not shown:
            self._alert_timer.stop()             # the next refresh starts it again
            if not shown:
                glow, sweep, self._sweep_at = 0.0, None, None
        self._set_glow(glow)
        self._set_sweep(sweep)

    def _set_glow(self, glow: float):
        if glow == self._glow:
            return
        self._glow = glow
        if self.head_dot is not None:
            try:
                self.head_dot.set_level(glow)
            except RuntimeError:                 # rebuilt meanwhile
                self.head_dot = None
        if self.line is not None and self.line.isVisible():
            self.line.set_glow(glow)

    def _set_sweep(self, sweep):
        if sweep == self._sweep:
            return
        self._sweep = sweep
        if self.isVisible():                     # only the top bar is drawn again
            f = self.frame.geometry()
            self.update(QRect(f.x(), f.y(), f.width(), EDGE_W + 1))

    def _edge_colour(self) -> str | None:
        """Amber when a chat needs you (or is back from the Desk), blue when one is to review,
        red when it cannot read the chats, else none."""
        kinds = {kind for _n, _w, kind in cb.head_counts(self.buddy.waiting)}
        if kinds & set(cb.NEEDS_KINDS):
            return DOT_COLOURS[cb.KIND_NEEDS_YOU]
        if cb.KIND_REVIEW in kinds:
            return DOT_COLOURS[cb.KIND_REVIEW]
        return WARN_COLOUR if self.buddy.read_problem else None

    def _build(self, now: int) -> QWidget:
        b = self.buddy
        self.edge = self._edge_colour()
        self.update()
        self._update_alert()
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        tip = ("Click to show the list" if self.collapsed else "Click to fold into one line") + \
              ("\nPosition locked: right-click to unlock" if self.locked else
               "\nDrag to move it; against the screen's side, it tucks away there\nRight-click for options")
        problems = b.read_lines()
        if problems:
            tip += "".join("\n⚠ " + (f"{who}: " if who else "") + text for who, text in problems)
        head = _Handle(self, tip)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(8, 4, 8, 4)
        headline, colour, small = head_lines(b.waiting, b.paused(), blind=bool(b.read_problem),
                                             snoozed=len(b.snoozed))
        self.head_text = headline + (" · " + small if small else "")
        self.head_dot = _HeadDot(colour or DOT_COLOURS[cb.KIND_FINISHED], self._glow)   # pulses (_alert_tick)
        if self.collapsed:                           # the pill: one line, the headline (and the client you are on)
            hl.addWidget(self.head_dot)
            extra = [cb.current_text(b.current)] if b.current else []
            pill = _label("", bold=True)
            pill.setTextFormat(Qt.RichText)
            pill.setText(f'<span style="color:{colour or T["text"]}">{html.escape(headline)}</span>'
                         + "".join(f'<span style="color:{SEP_COLOUR}"> · </span>{html.escape(x)}' for x in extra)
                         + (f'<span style="color:{T["text2"]}"> · paused</span>' if b.paused() else ""))
            head.setToolTip(self.head_text + "\n" + tip)
            hl.addWidget(pill, 1)
        else:                                        # the headline, big, and the rest small under it
            hl.setContentsMargins(10, 6, 8, 6)
            col = QVBoxLayout()
            col.setSpacing(0)
            top = QHBoxLayout()
            top.setSpacing(4)
            top.addWidget(self.head_dot)
            top.addWidget(_label(headline, bold=True, size=10.5, colour=colour), 1)
            col.addLayout(top)
            if small:
                line = _elided(_label("", name="more", size=8), small, PANEL_W - 110)
                line.setContentsMargins(22, 0, 0, 0)     # under the headline's words, not its dot
                col.addWidget(line)
            hl.addLayout(col, 1)
        if b.here:                                   # which computer this list is on; click: its colour
            hl.addWidget(_color_button(self, b.here, b.colors.get(b.here) or cb.computer_color(b.here)))
        if problems:                                 # also in the folded pill
            hl.addWidget(_label("⚠", colour=WARN_COLOUR, size=9))
        hl.addWidget(_label("▲" if self.collapsed else "▼", name="chevron", size=8))
        head.clicked.connect(self.toggle)
        lay.addWidget(head)
        self.head = head
        self.rows, self.done_buttons, self.tags, self.client_lines, self.warn_lines = [], [], [], [], []
        self.tabs, self.chips, self.project_lines, self.project_rows = {}, {}, {}, []
        self.project_done = []
        if self.collapsed:
            return w
        w.setFixedWidth(PANEL_W)
        text_w = PANEL_W - 120
        projects = b.project_list(now)
        lay.addWidget(self._tab_bar(len(cb.actionable(b.waiting)), len(projects)))
        if self.tab == "projects":
            self._build_projects(lay, projects, now)
            return w
        if self.tab == "settings":
            self._build_settings(lay)
            return w
        lines = ([(b.here or "Here", cb.current_text(b.current))] if b.current else []) + list(b.remote_current)
        for who, text in lines:                      # the client you are on, here and on the other computer
            lab = _elided(_label("", name="detail", size=8), f"{who}: {text}", PANEL_W - 30)
            lab.setContentsMargins(10, 0, 8, 2)
            lay.addWidget(lab)
            self.client_lines.append(lab)
        for who, text in problems:                   # chats it cannot read, here or on the other computer
            line = _read_line(who, text, PANEL_W - 30)
            lay.addWidget(line)
            self.warn_lines.append(line)
        rows, more = cb.panel_rows(b.waiting, now, stale_after_h=b.settings.toast_max_age_h,
                                   limit=self._max_rows(), here=b.here, colors=b.colors)
        budget, used, keep = self._max_rows() * ROW_H, 0, 0
        for r in rows:                               # a line of answers makes a row taller
            used += ROW_H + (CHOICES_H if r.choices else 0)
            if used > budget and keep:
                break
            keep += 1
        more += sum(1 for r in rows[keep:] if r.kind != cb.KIND_GROUP)
        rows = rows[:keep]
        self._add_rows(lay, rows, text_w)
        if more:
            lay.addWidget(_label(f"   + {more} more in the tray icon menu", name="more", size=8))
        self.focus_line = _focus_line(b, PANEL_W - 30) if b.focus else None
        if self.focus_line is not None:              # more chat trees than focus_limit
            lay.addWidget(self.focus_line)
        self.desk_line = None
        if b.quiet or b.desk_items():                # pinned or gone quiet: one line, a click unfolds them
            self.desk_line = _desk_line(b, PANEL_W - 30, open_=self.desk_open, on_click=self.toggle_desk)
            lay.addWidget(self.desk_line)
            if self.desk_open:
                pins, quiet, more = desk_unfolded(b, now, self._desk_budget(len(rows)))
                for title, part, total in (("Pinned", pins, len(b.desk_items())), ("Gone quiet", quiet, len(b.quiet))):
                    if part:
                        head = _label(f"{title} · {total}", name="more", size=7.5)
                        head.setContentsMargins(22, 2, 8, 0)
                        lay.addWidget(head)
                        self._add_rows(lay, part, text_w, lit=False)
                window = _desk_window_line(more, PANEL_W - 30)
                window.clicked.connect(b.open_desk)
                lay.addWidget(window)
        return w

    # ------------------------------------------------------------------ #
    # Tabs: Waiting (the list as always) and Projects (chips, then one line per chat)
    # ------------------------------------------------------------------ #
    def _tab_bar(self, waiting: int, projects: int) -> QWidget:
        bar = QWidget()
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(4, 0, 4, 4)
        bl.setSpacing(4)
        for key, text, tip in (("waiting", f"Waiting {waiting}", "The chats waiting on you"),
                               ("projects", f"Projects {projects}",
                                f"Your chats of the last {cb.PROJECT_DAYS} days, by the folder they work in")):
            on = self.tab == key
            tab = _Clickable("tabon" if on else "tab", tip)
            tl = QHBoxLayout(tab)
            tl.setContentsMargins(6, 3, 6, 3)
            tl.addWidget(_label(text, name="" if on else "more", bold=on, size=8.5), 0, Qt.AlignCenter)
            tab.clicked.connect(lambda k=key: self.show_tab(k))
            bl.addWidget(tab, 1)
            self.tabs[key] = tab
        on = self.tab == "settings"
        gear = _Clickable("tabon" if on else "tab", "Close the settings" if on else "Settings")
        gl = QHBoxLayout(gear)
        gl.setContentsMargins(9, 3, 9, 3)
        gl.addWidget(_label("⚙", name="" if on else "more", size=9.5), 0, Qt.AlignCenter)
        gear.clicked.connect(lambda: self.show_tab("waiting" if self.tab == "settings" else "settings"))
        bl.addWidget(gear, 0)
        self.tabs["settings"] = gear
        return bar

    def _build_settings(self, lay):
        """Settings tab: the form (kept while the tab stays open, so a rebuild at a poll loses
        nothing), scrolling when it is taller than the screen allows."""
        if self.settings_form is None:
            self.settings_form = SettingsForm(self.buddy)
            self.settings_form.build()
            scroll = QScrollArea()
            scroll.setObjectName("setscroll")
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setStyleSheet(SCROLL_CSS_T.substitute(T))
            scroll.setWidget(self.settings_form)
            scroll.viewport().setAutoFillBackground(False)
            self.settings_scroll = scroll
        screen, _anchor = self._where()
        room = (screen.availableGeometry().height() if screen else 800) - PANEL_TOP - PANEL_MARGIN - 110
        want = self.settings_form.sizeHint().height() + 2
        self.settings_scroll.setFixedHeight(max(200, min(want, room)))
        lay.addWidget(self.settings_scroll)
        self.settings_scroll.show()

    def _chip(self, text: str, key, attention: int, colour: str, tip: str) -> QWidget:
        chip = _Clickable("chipon" if key == self.project else "chip", tip)
        cl = QHBoxLayout(chip)
        cl.setContentsMargins(8, 1, 8, 1)
        cl.setSpacing(4)
        cl.addWidget(_label(text, name="" if attention or key is None or key == self.project else "more", size=8,
                            bold=key == self.project and key is not None))
        if attention:
            cl.addWidget(_label(str(attention), colour=colour, bold=True, size=8))
        chip.clicked.connect(lambda: self.pick_project(key))
        self.chips[text] = chip
        return chip

    def _chip_rows(self, lay, projects: list, width: int, max_lines: int = 2):
        """'All', then a chip per project (its name and, in its dot's colour, how many of its chats
        are for you), the newest first, on max_lines lines at most: the others are under All."""
        total, kind = cb.attention_total(projects)
        chips = [self._chip("All", None, total, DOT_COLOURS.get(kind, ""),
                            "All your projects, one line each" + (f"\n{total} for you" if total else ""))]
        for p in projects:
            n, colour = cb.project_attention(p)
            chips.append(self._chip(p.name if len(p.name) <= 22 else p.name[:21] + "…", p.name.casefold(), n,
                                    DOT_COLOURS.get(colour, ""), f"{cb.project_head(p)}\nClick to see its chats."))
        lines, line, used, shown = [], [], 0, 0
        for chip in chips:
            cw = chip.sizeHint().width()
            if line and used + cw > width:
                lines.append(line)
                line, used = [], 0
                if len(lines) == max_lines:
                    break
            line.append(chip)
            used += cw + 4
            shown += 1
        if line and len(lines) < max_lines:
            lines.append(line)
        for chip in chips[shown:]:
            chip.deleteLater()
        if shown < len(chips):                       # the rest: under All
            more = self._chip(f"+{len(chips) - shown}", None, 0, "", "More projects: see them all under All")
            last = lines[-1]
            while last and sum(c.sizeHint().width() + 4 for c in last) + more.sizeHint().width() > width:
                last.pop().deleteLater()
            last.append(more)
        placed = [c for line in lines for c in line]
        self.chips = {k: v for k, v in self.chips.items() if any(v is c for c in placed)}
        for line in lines:
            row = QHBoxLayout()
            row.setContentsMargins(4, 0, 4, 0)
            row.setSpacing(4)
            for chip in line:
                row.addWidget(chip)
            row.addStretch(1)
            lay.addLayout(row)

    def _build_projects(self, lay, projects: list, now: int):
        keys = {p.name.casefold() for p in projects}
        if self.project not in keys:
            self.project = None                      # gone quiet for a week: back to all
        self._chip_rows(lay, projects, PANEL_W - 20)
        lay.addSpacing(2)
        limit = self._max_rows() * 2                 # one-line rows: twice as many as the chat rows
        if not projects:
            lay.addWidget(_label(f"   No chat in the last {cb.PROJECT_DAYS} days.", name="more", size=8.5))
        elif self.project is None:
            for p in projects[:limit]:
                self.project_lines[p.name] = self._project_line(p, now)
                lay.addWidget(self.project_lines[p.name])
            if len(projects) > limit:
                lay.addWidget(_label(f"   + {len(projects) - limit} more", name="more", size=8))
        else:
            p = next(p for p in projects if p.name.casefold() == self.project)
            for c in p.chats[:limit]:
                self.project_rows.append(self._chat_line(c, now))
                lay.addWidget(self.project_rows[-1])
            if len(p.chats) > limit:
                lay.addWidget(_label(f"   + {len(p.chats) - limit} older", name="more", size=8))

    def _project_line(self, p, now: int) -> QWidget:
        """All projects: 'Contoso  [1] [1]  ·  12 min  ›', a click shows its chats."""
        line = _Clickable("row", f"{cb.project_head(p)}\nClick to see its chats.")
        hl = QHBoxLayout(line)
        hl.setContentsMargins(8, 4, 8, 4)
        hl.setSpacing(6)
        need = sum(1 for c in p.chats if c.kind in cb.NEEDS_KINDS)
        review = sum(1 for c in p.chats if c.kind == cb.KIND_REVIEW and not c.read)
        busy = any(c.kind == cb.KIND_WORKING for c in p.chats)
        lit = bool(need or review or busy)
        pills = [_count_pill(n, DOT_COLOURS[kind]) for n, kind in ((need, cb.KIND_NEEDS_YOU), (review, cb.KIND_REVIEW)) if n]
        hl.addWidget(_elided(_label("", name="" if lit else "more", bold=lit, size=9), p.name,
                             PANEL_W - 110 - 34 * len(pills)), 1)
        for pill in pills:
            hl.addWidget(pill)
        hl.addWidget(_label(_ago(now, p.activity_ms), name="age", size=8))
        hl.addWidget(_label("›", name="chevron", size=9))
        line.clicked.connect(lambda key=p.name.casefold(): self.pick_project(key))
        return line

    def _chat_line(self, c, now: int) -> QWidget:
        """One project: '● Invoice export    12 min', one line; a chat with nothing for you in grey."""
        words = "read" if c.kind == cb.KIND_REVIEW and c.read else PROJECT_WORDS.get(c.kind, "nothing for you")
        title = c.title or "Untitled chat"
        row = _Clickable("row", f"{title}\n{words[:1].upper() + words[1:]} · active {_ago(now, c.activity_ms)} ago"
                                f"\nClick to open it.")
        row.setProperty("desktop_id", c.desktop_id)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(20 if c.side else 8, 3, 8, 3)
        rl.setSpacing(7)
        rl.addWidget(_dot(c.kind, c.doing, False, c.read) if c.kind else _label("○", colour=IDLE_COLOUR, size=8))
        lit = c.kind is not None and not (c.kind == cb.KIND_REVIEW and c.read) and c.kind != cb.KIND_HANDED
        rl.addWidget(_elided(_label("", colour="" if lit else T["text3"], size=9),
                             ("↳ " if c.side else "") + title, PANEL_W - 110), 1)
        rl.addWidget(_label("working" if c.kind == cb.KIND_WORKING else _ago(now, c.activity_ms), name="age", size=8))
        if c.kind in cb.NEEDS_KINDS or (c.kind == cb.KIND_REVIEW and not c.read):   # for you: the ✓ is here too
            done = _Button("done", DONE_TIP)
            dl = QHBoxLayout(done)
            dl.setContentsMargins(6, 2, 6, 2)
            dl.addWidget(_label("✓", name="tick", size=10))
            done.clicked.connect(lambda sid=c.desktop_id: self.buddy.mark_done(sid))
            rl.addWidget(done, 0, Qt.AlignVCenter)
            self.project_done.append(done)
        row.clicked.connect(lambda sid=c.desktop_id: self.buddy.open(sid))
        return row

    def _add_rows(self, lay, rows, text_w: int, *, lit: bool = True):
        """One line per chat (a chat's ancestors as grey lines), a thin line between two chat
        trees; lit=False: no glow."""
        for i, r in enumerate(rows):
            indent = INDENT * r.depth
            if i and not r.depth:                    # a new chat tree begins
                lay.addWidget(_hairline())
            if r.kind == cb.KIND_GROUP:              # the chat a waiting one was started from
                first = r.title.split(" › ")[0]
                row = _Clickable("row", f"{r.title}\nWhere the chat below comes from: nothing for you there now.\n"
                                        f"Click to open {first}.")
                row.setProperty("desktop_id", r.desktop_id)
                rl = QHBoxLayout(row)
                rl.setContentsMargins(8, 2, 4, 1)
                row.setStyleSheet(_bar(r))
                room = text_w + 40 - indent
                if r.source:                         # on another computer: its name, in its colour
                    tag = self._computer_tag(r)
                    rl.addWidget(tag)
                    room -= tag.sizeHint().width() + 6
                rl.addWidget(_elided(_label("", name="more", size=8), r.title, room), 1)
                row.clicked.connect(lambda sid=r.desktop_id: self.buddy.open(sid))
                lay.addWidget(_indented(row, indent))
                continue
            answers = f"Answers: {' · '.join(r.choices)}\n" if r.choices else ""
            row = _Clickable("row", f"{r.title}\n{r.detail}\n{answers}{_waited(r)}\n{_hint(r)}")
            row.setProperty("desktop_id", r.desktop_id)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(8, 6, 4, 6)
            rl.setSpacing(8)
            if r.depth:
                rl.addWidget(_label("↳", name="more", size=8), 0, Qt.AlignTop)
            rl.addWidget(_dot(r.kind, r.activity, lit, r.read), 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(1)
            width = text_w - indent - (12 if r.depth else 0)
            if r.source:                             # on another computer: its name before the title
                top = QHBoxLayout()
                top.setSpacing(6)
                tag = self._computer_tag(r)
                top.addWidget(tag)
                top.addWidget(_elided(_label("", name="stale" if r.stale else "", bold=True), r.title,
                                      width - tag.sizeHint().width() - 6), 1)
                col.addLayout(top)
            else:
                col.addWidget(_elided(_label("", name="stale" if r.stale else "", bold=True), r.title, width))
            row.setStyleSheet(_bar(r))               # its computer: a coloured bar on the tree's top chat
            if r.client:                             # its client, as a tag before the ask
                line = QHBoxLayout()
                line.setSpacing(6)
                ctag = _client_tag(r.client)
                line.addWidget(ctag)
                line.addWidget(_elided(_label("", name="detail", size=8), r.detail,
                                       max(40, width - ctag.sizeHint().width() - 6)), 1)
                col.addLayout(line)
            elif r.choices:                          # Claude's question: on two lines if need be
                col.addWidget(_two_lines(_label("", name="detail", size=8), r.detail, width))
            else:
                col.addWidget(_elided(_label("", name="detail", size=8), r.detail, width))
            if r.choices:                            # the answers Claude offered, as small tags
                col.addWidget(_choices(r.choices, width))
            rl.addLayout(col, 1)
            rl.addWidget(_age(r), 0, Qt.AlignTop)
            if r.kind != cb.KIND_WORKING:            # a running chat: nothing to be done with yet
                done = _Button("done", DONE_TIP)
                dl = QHBoxLayout(done)
                dl.setContentsMargins(6, 2, 6, 2)
                dl.addWidget(_label("✓", name="tick", size=10))
                done.clicked.connect(lambda sid=r.desktop_id: self.buddy.mark_done(sid))
                rl.addWidget(done, 0, Qt.AlignVCenter)
                self.done_buttons.append(done)
            row.clicked.connect(lambda sid=_target(r): self.buddy.open(sid))
            lay.addWidget(_indented(row, indent))
            self.rows.append(row)

    def _computer_tag(self, r) -> QLabel:
        """The other computer a row's chat runs on, as a small tag in that computer's colour."""
        return _tag(r.source, r.color or self.buddy.colors.get(r.source) or cb.computer_color(r.source))

    def _where(self) -> tuple:
        """(screen, anchor): the screen it was dropped on, or the primary screen and the
        top-right corner when it was never moved or that screen is gone (unplugged)."""
        if self.anchor is not None:
            screen = QApplication.screenAt(QPoint(*cb.anchor_point(self.anchor)))
            if screen is not None:
                return screen, self.anchor
        return QApplication.primaryScreen(), None

    def _max_rows(self) -> int:
        """As many chat rows as fit between PANEL_TOP and the taskbar, 8 at most
        (a panel dropped lower moves up while unfolded, to stay on the screen)."""
        screen, _anchor = self._where()
        if screen is None:
            return 8
        free = screen.availableGeometry().height() - PANEL_TOP - PANEL_MARGIN - 80   # header, "+ N more"
        return max(1, min(8, free // ROW_H))

    def _place(self):
        if self.dragging():
            return                                   # the user is moving it
        screen, anchor = self._where()
        if screen is None:
            return
        area = _rect(screen.availableGeometry())
        if self.mode == "edge" and anchor is not None:   # against the edge of its side, at its height
            sx, _sy, sw, _sh = area
            inset = PANEL_MARGIN - SHADOW
            anchor = dict(anchor, x=sx + sw - inset if anchor["side"] == "right" else sx + inset)
        self.move(*cb.panel_position(self.width(), self.height(), area, anchor,
                                     margin=PANEL_MARGIN - SHADOW, top=PANEL_TOP - SHADOW))


def add_hide_action(menu, panel):
    """"Hide the list" (the strips, docked), or "Show the list again" while it is hidden."""
    what = "strips" if panel.mode == "docked" else "list"
    if panel.list_hidden:
        act = menu.addAction(f"Show the {what} again")
    else:
        act = menu.addAction(f"Hide the {what} ({'menu bar' if cb.MAC else 'tray'} icon brings it back)")
    act.triggered.connect(lambda: panel.set_hidden(not panel.list_hidden))
    return act


# --------------------------------------------------------------------------- #
# The Desk: pinned for later, gone quiet, done this week, in a window of its own
# --------------------------------------------------------------------------- #
DESK_CSS_T = Template("""
QWidget#desk { background: $desk_bg; }
QScrollArea, QWidget#deskbody { border: none; background: transparent; }
QLabel { color: $text; background: transparent; }
QLabel#detail, QLabel#age, QLabel#more, QLabel#tick { color: $text2; }
QLabel#section { color: $desk_section; }
QLabel#pill { color: $needs; border: 1px solid $desk_pill_border; border-radius: 4px; padding: 0px 6px; }
QLabel#nodate { color: $text2; border: 1px solid $border; border-radius: 4px; padding: 0px 6px; }
QFrame#row { border-radius: 6px; background: $desk_row; }
QFrame#row:hover { background: $hover; }
QFrame#act { border-radius: 4px; border: 1px solid $border; background: transparent; }
QFrame#act:hover { background: $tab_on; }
""")
DESK_W, DESK_H = 520, 620


def place_window(win, panel, w: int, h: int):
    """A window opened from a menu (Settings, the Desk): on the screen the pointer is on (where
    the menu was), beside the list when the list is there (cb.window_place). Only when it
    opens: one already open stays where the user put it."""
    if win.isVisible():
        return
    screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
    if screen is None:
        win.resize(w, h)
        return
    near = None
    if panel is not None and panel.isVisible() and not getattr(panel, "tucked", False):
        g = panel.frameGeometry()
        near = (g.x() + SHADOW, g.y() + SHADOW, g.width() - 2 * SHADOW, g.height() - 2 * SHADOW)
    x, y, w, h = cb.window_place(w, h, _rect(screen.availableGeometry()), near)
    win.resize(w, h)
    win.move(x, y)


def take_keyboard(widget):
    """The list's Settings tab clicked: this app active and the widget's window the one typed
    into (macOS: a menu-bar app is never active on its own)."""
    _activate_app()
    widget.activateWindow()


def bring_to_front(widget):
    """Show a window that takes the keyboard (the Desk, the pin dialog) in front of the
    others; macOS: activate the app first, a menu-bar app is never active on its own."""
    _activate_app()
    widget.show()
    widget.raise_()
    widget.activateWindow()


def _activate_app():
    try:
        if cb.MAC and _native():
            import ctypes
            objc, addr = _objc()
            sel = objc.sel_registerName
            send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
            send_bool = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)(addr)
            app = send_id(objc.objc_getClass(b"NSApplication"), sel(b"sharedApplication"))
            if app:
                send_bool(app, sel(b"activateIgnoringOtherApps:"), True)
    except Exception:
        pass


class PinDialog(QDialog):
    """Pin for later: a note (what's next) and when the chat comes back to the list."""

    def __init__(self, title: str, mark: dict | None = None):
        super().__init__(None, Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("Pin for later")
        lay = QVBoxLayout(self)
        head = QLabel()
        head.setTextFormat(Qt.PlainText)
        _elided(head, title, 380)
        font = head.font()
        font.setBold(True)
        head.setFont(font)
        lay.addWidget(head)
        self.note = QLineEdit()
        self.note.setMaxLength(cb.PIN_TEXT_MAX)
        self.note.setPlaceholderText("What's next, in a few words (optional)")
        self.note.setMinimumWidth(380)
        lay.addWidget(self.note)
        row = QHBoxLayout()
        row.addWidget(QLabel("Back in the list:"))
        self.when = QComboBox()
        for key, text in cb.WAKE_CHOICES:
            self.when.addItem(text, key)
        row.addWidget(self.when, 1)
        self.date = QDateEdit(QDate.currentDate().addDays(1))
        self.date.setCalendarPopup(True)
        self.date.setMinimumDate(QDate.currentDate())
        self.date.setDisplayFormat("ddd d MMM yyyy")
        self.date.setMinimumWidth(QFontMetrics(self.date.font()).horizontalAdvance("Wed 30 Sep 2026") + 40)
        row.addWidget(self.date)
        lay.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Pin")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.when.currentIndexChanged.connect(lambda _i: self.date.setEnabled(self.when.currentData() == "date"))
        if mark:                                     # changing a pin: what it says now
            self.note.setText(mark.get("note") or "")
            if mark.get("wake"):
                t = time.localtime(mark["wake"] / 1000)
                self.date.setDate(QDate(t.tm_year, t.tm_mon, t.tm_mday))
                self.when.setCurrentIndex(self.when.findData("date"))
        self.date.setEnabled(self.when.currentData() == "date")

    def values(self, now: int) -> tuple:
        """(note or None, wake-up time or None)."""
        d = self.date.date()
        wake = cb.wake_time(self.when.currentData(), now, (d.year(), d.month(), d.day()))
        return (self.note.text().strip() or None), wake


def ask_pin(buddy, sid: str) -> bool:
    """The pin dialog for this chat (filled in when it is pinned already); pins it on "Pin"."""
    pin = buddy.pins.get(sid, {})
    dlg = PinDialog(buddy.chat_title(sid), pin if pin.get("on") else None)
    bring_to_front(dlg)
    if dlg.exec_() != QDialog.Accepted:
        return False
    note, wake = dlg.values(now_ms())
    buddy.pin(sid, note, wake)
    return True


def _act(text: str, tip: str, slot) -> QWidget:
    """A small text button on a Desk row (its click is not the row's)."""
    btn = _Button("act", tip)
    bl = QHBoxLayout(btn)
    bl.setContentsMargins(7, 2, 7, 2)
    bl.addWidget(_label(text, size=8))
    btn.clicked.connect(slot)
    return btn


class DeskWindow(QWidget):
    """The Desk, a window of its own (the list in the corner stays small): the chats pinned
    for later with their note and wake-up time, the chats gone quiet (waiting longer than
    quiet_after_days), and the chats marked done this week. Click a chat to open it; each
    row has its own buttons. Closing it only hides it."""

    def __init__(self, buddy):
        super().__init__(None, Qt.Window)
        self.buddy = buddy
        self.setObjectName("desk")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(DESK_CSS)
        self.setWindowTitle("Claude Buddy · Desk")
        self.resize(DESK_W, DESK_H)
        self.setMinimumWidth(420)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self.rows: dict = {"pinned": [], "quiet": [], "done": []}   # the row frames, for tests
        self._sig = None                         # what the Desk shows now: rebuilt only when it changes
        buddy.changed.connect(self.refresh)

    def present(self):
        self.refresh(force=True)
        place_window(self, self.buddy.panel, self.width(), self.height())
        bring_to_front(self)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.isVisible():
            self.refresh(force=True)                 # the titles are cut to the new width

    def refresh(self, _count=None, *, force: bool = False):
        if not force and not self.isVisible():
            return                                   # rebuilt when shown again
        try:
            b, now = self.buddy, now_ms()
            quiet, _more = cb.panel_rows(b.quiet, now, limit=200, here=None)
            quiet = [r for r in quiet if r.kind != cb.KIND_GROUP]
            pins = b.desk_items()
            sig = repr((pins, [(r.desktop_id, r.kind, r.title, r.detail, r.age, r.read) for r in quiet],
                        [(w.desktop_id, at) for w, at in b.done_list], time.strftime("%Y%m%d%H"),
                        b.settings.quiet_after_days, b.settings.idle_quiet_after_h, b.settings.focus_limit,
                        b.version_line()))
            if sig == self._sig and not force:
                return                               # nothing new: keep the scroll position and the hover
            self._sig = sig
            body = QWidget()
            body.setObjectName("deskbody")
            lay = QVBoxLayout(body)
            lay.setContentsMargins(2, 2, 6, 2)
            lay.setSpacing(4)
            self.rows = {"pinned": [], "quiet": [], "done": []}
            self._pinned(lay, pins, now)
            self._quiet(lay, quiet)
            self._done(lay)
            st = b.settings
            lay.addSpacing(8)
            lay.addWidget(_label(f"Gone quiet after {st.quiet_after_days:g} days (nothing for you: "
                                 f"{st.idle_quiet_after_h:g} hours) · focus limit {st.focus_limit or 'off'} · "
                                 "in claude_buddy.json", name="more", size=7.5))
            lay.addWidget(_label(b.version_line(), name="more", size=7.5))
            lay.addStretch(1)
            bar = self.scroll.verticalScrollBar()
            at = bar.value()
            self.scroll.setWidget(body)              # the previous body is deleted
            bar.setValue(at)
        except Exception as e:
            self.buddy.log_error(e)

    def _text_w(self) -> int:
        return max(200, self.width() - 230)

    def _section(self, lay, title: str, n: int, hint: str):
        lay.addSpacing(6)
        lay.addWidget(_label(f"{title} · {n}" if n else title, name="section", bold=True, size=10))
        lay.addWidget(_label(hint, name="more", size=8))

    def _row(self, lay, sid: str, title: str, detail: str, *, mark: QWidget, side: list, tip: str = "",
             source: str | None = None) -> QWidget:
        row = _Clickable("row", tip or f"{title}\nClick to open this chat.")
        row.setProperty("desktop_id", sid)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(8, 6, 6, 6)
        rl.setSpacing(8)
        rl.addWidget(mark, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        width = self._text_w()
        if source:
            tag = _tag(source, self.buddy.colors.get(source) or cb.computer_color(source))
            top.addWidget(tag)
            width -= tag.sizeHint().width() + 6
        top.addWidget(_elided(_label("", bold=True), title, width), 1)
        col.addLayout(top)
        col.addWidget(_elided(_label("", name="detail", size=8), detail, self._text_w()))
        rl.addLayout(col, 1)
        for w in side:
            rl.addWidget(w, 0, Qt.AlignVCenter)
        row.clicked.connect(lambda: self.buddy.open(sid))
        lay.addWidget(row)
        return row

    def _pinned(self, lay, pins: list, now: int):
        b = self.buddy
        self._section(lay, "Pinned for later", len(pins),
                      "Off the list and silent until their day comes, then back in the list until you open them.")
        if not pins:
            lay.addWidget(_label("Nothing pinned. Right-click a chat in the list, then Pin for later.",
                                 name="detail", size=8.5))
        for p in pins:
            mark = _dot(p.kind, lit=False) if p.kind else _label(PIN_MARK, size=8)
            pill = _label(cb.wake_text(p.wake, now), name="pill" if p.wake else "nodate", size=7.5)
            side = [pill,
                    _act("Change", "Change its note or its day", lambda sid=p.desktop_id: ask_pin(b, sid)),
                    _act("To list", "Back in the list now", lambda sid=p.desktop_id: b.set_aside(sid, False)),
                    _act("✓", "Done with it: unpinned, and off the list until it has something new",
                         lambda sid=p.desktop_id: b.mark_done(sid))]
            pinned_on = time.strftime("%a %d %b", time.localtime(p.at / 1000))
            self.rows["pinned"].append(self._row(
                lay, p.desktop_id, p.title, p.note or f"Pinned {pinned_on}, no note", mark=mark, side=side,
                tip=f"{p.title}\n{p.note or 'No note'}\nPinned {pinned_on}\nClick to open this chat.",
                source=p.source))

    def _quiet(self, lay, rows: list):
        b = self.buddy
        days, hours = b.settings.quiet_after_days, b.settings.idle_quiet_after_h
        self._section(lay, "Gone quiet", len(rows), f"Waiting on you more than {days:g} days, or nothing for you for "
                                                    f"more than {hours:g} hours. Pin, bring back, or mark done.")
        if not rows:
            lay.addWidget(_label("Nothing has gone quiet.", name="detail", size=8.5))
        for r in rows:
            side = [_act("Pin", "Pin it for later, with a note and a day", lambda sid=r.desktop_id: ask_pin(b, sid)),
                    _act("To list", "Back in the list for a few more days",
                         lambda sid=r.desktop_id: b.set_aside(sid, False)),
                    _act("✓", "Done with it: off the list until it has something new",
                         lambda sid=r.desktop_id: b.mark_done(sid))]
            self.rows["quiet"].append(self._row(lay, r.desktop_id, r.title, f"{r.detail} · waiting {r.age}",
                                                mark=_dot(r.kind, r.activity, False, r.read), side=side))

    def _done(self, lay):
        b = self.buddy
        self._section(lay, "Done this week", len(b.done_list), "Marked ✓. Undo puts one back.")
        if not b.done_list:
            lay.addWidget(_label("Nothing marked done this week.", name="detail", size=8.5))
        for w, at in b.done_list[:30]:
            when = time.strftime("%a %d %b %H:%M", time.localtime(at / 1000))
            side = [_act("Undo", "Back where it was", lambda sid=w.desktop_id: b.undo_done(sid))]
            self.rows["done"].append(self._row(lay, w.desktop_id, cb.label(w, 80), f"Done {when}",
                                               mark=_label("✓", name="tick", size=9), side=side, source=w.source))


PROJECT_WORDS = {cb.KIND_NEEDS_YOU: "needs you", cb.KIND_REVIEW: "to review", cb.KIND_FINISHED: "finished",
                 cb.KIND_WORKING: "working now", cb.KIND_HANDED: "work passed on", cb.KIND_DUE: "back from the Desk",
                 cb.KIND_STUCK: "looks stuck"}
IDLE_COLOUR = "#807e77"        # a chat with nothing for you in the Projects tab


DOCK_CSS_T = Template("""
QFrame#dock { background: $surface; border: 1px solid $border; }
QFrame#chip { border-radius: 6px; background: $chip; }
QFrame#chip:hover { background: $chip_hover; }
""")
DOCK_ROW_H = 34                # one chat in a side strip
DOCK_CHIP_W = 170              # one chat in a top or bottom strip


# --------------------------------------------------------------------------- #
# Settings: claude_buddy.json in the list's Settings tab, every change in use at once
# --------------------------------------------------------------------------- #
SETTINGS_CSS_T = Template("""
QWidget#settings, QWidget#setbody { background: transparent; }
QLabel { color: $text; background: transparent; }
QLabel#hint { color: $text3; }
QLabel#section { color: $text2; }
QLabel#bad { color: $warn; }
QFrame#group { background: transparent; border: 1px solid $hairline; border-radius: 8px; }
QFrame#rule { background: $hairline; border: none; }
QSpinBox, QDoubleSpinBox, QLineEdit { background: $surface; color: $text; border: 1px solid $border;
    border-radius: 5px; padding: 2px 6px; selection-background-color: $chip_on; selection-color: $text; }
QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus { border-color: $chip_on_border; }
QSpinBox:disabled, QDoubleSpinBox:disabled, QLineEdit:disabled { color: $idle; }
QPushButton { background: $chip; color: $text2; border: 1px solid $border; border-radius: 5px; padding: 3px 9px; }
QPushButton:hover { background: $chip_hover; color: $text; }
QPushButton:checked { background: $chip_on; color: $text; border-color: $chip_on_border; }
QPushButton:disabled { color: $idle; }
""")
SCROLL_CSS_T = Template("""
QScrollArea#setscroll { background: transparent; border: none; }
QWidget#qt_scrollarea_viewport { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0px; }
QScrollBar::handle:vertical { background: $chip_on; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: $chip_on_border; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
""")
THEME_NAMES = {"claude": "Dark", "orange": "Orange", "light": "Light", "midnight": "Midnight"}
MODE_NAMES = (("floating", "Floating"), ("edge", "On the edge"), ("docked", "Docked"))
# (setting, label, hint, smallest, largest, unit) for the number boxes
NUMBERS = {
    "first_after_min": ("First pop-up after", "", 1, 240, "min"),
    "repeat_every_min": ("Then again every", "", 1, 480, "min"),
    "max_reminders": ("Pop-ups per waiting chat", "Opening the chat starts over", 1, 20, ""),
    "finished_max_age_h": ("", "", 1, 168, "h"),
    "quiet_after_days": ("Move to the Desk after", "Chats left untouched · 0: never", 0, 90, "days"),
    "stuck_after_min": ("Mark a chat stuck after", "Nothing new while working · 0: never", 0, 240, "min"),
    "phone_after_min": ("When you are away for", "No keyboard or mouse on any computer", 1, 240, "min"),
}
SETTINGS_SAVE_MS = 600          # a number or a name is saved once the typing stops this long


class _Switch(QAbstractButton):
    """An on/off switch in the theme's greys (no status colour: amber and blue mean a chat)."""

    def __init__(self, on: bool):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(bool(on))
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(self.sizeHint())

    def sizeHint(self):
        return QSize(34, 19)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        track = QColor(T["text2"] if self.isChecked() else T["chip_on"])
        knob = QColor(T["surface"] if self.isChecked() else T["text3"])
        if not self.isEnabled():
            track.setAlpha(90)
            knob.setAlpha(120)
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), (h - 1) / 2, (h - 1) / 2)
        d = h - 6
        p.setBrush(knob)
        p.drawEllipse(QRectF(w - d - 3 if self.isChecked() else 3, 3, d, d))


class SettingsForm(QWidget):
    """The list's Settings tab: this computer's settings in plain words, the look, the
    reminders, the list, the user's computers and the time log. Each change is written to
    claude_buddy.json and used at once (ClaudeBuddy.change_setting); the look is kept with
    the list's place (ClaudePanel). Rarer settings stay in the file, which a button opens.
    Made when the tab opens, kept while it stays open (the list is rebuilt at every poll)."""

    def __init__(self, buddy):
        super().__init__()
        self.buddy = buddy
        self.setObjectName("settings")
        self.setAttribute(Qt.WA_StyledBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = None
        self.fields: dict = {}                   # {setting or part: its control}, for sync and the tests
        self.themes: dict = {}                   # {theme: its button}
        self.modes: dict = {}                    # {list mode: its button}
        self.sizes: dict = {}                    # {size: its button}
        self._pending: dict = {}                 # {setting: value typed, not saved yet}
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self.flush)
        self.restyle()
        buddy.changed.connect(self.sync)
        buddy.phone_said.connect(self._phone_said)

    # ------------------------------------------------------------------ #
    def typing(self) -> bool:
        """The keyboard is in one of its boxes: the list waits before it is rebuilt."""
        w = QApplication.focusWidget()
        return w is not None and isinstance(w, (QLineEdit, QSpinBox, QDoubleSpinBox)) and self.isAncestorOf(w)

    def eventFilter(self, obj, ev):
        if ev.type() == ev.MouseButtonPress:     # the list never takes the keyboard on its own
            take_keyboard(self.window())
        return False

    def restyle(self):
        """The theme in use (set again when the user picks another one)."""
        self.setStyleSheet(SETTINGS_CSS_T.substitute(T))
        for sw in self.findChildren(_Switch):
            sw.update()

    def flush(self):
        """Save what was typed and not saved yet (the typing stopped, or the tab closed)."""
        try:
            for box in self.findChildren(QSpinBox) + self.findChildren(QDoubleSpinBox):
                box.interpretText()              # a number typed, Return not pressed: still saved
        except RuntimeError:
            pass
        self._save_timer.stop()
        pending, self._pending = self._pending, {}
        for key, value in pending.items():
            self.buddy.change_setting(key, value)

    def _later(self, key: str, value):
        self._pending[key] = value
        self._save_timer.start(SETTINGS_SAVE_MS)

    # ------------------------------------------------------------------ #
    def build(self):
        b, st, panel = self.buddy, self.buddy.settings, self.buddy.panel
        self.flush()
        body = QWidget()
        body.setObjectName("setbody")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(2, 0, 4, 4)
        lay.setSpacing(4)
        self.fields, self.themes, self.modes, self.sizes = {}, {}, {}, {}

        if panel is not None:
            g = self._group(lay, "Look")
            row = QHBoxLayout()
            row.setSpacing(4)
            for key, text in THEME_NAMES.items():
                btn = self._choice(text, panel.theme == key)
                btn.clicked.connect(lambda _=False, k=key: self.pick_theme(k))
                self.themes[key] = btn
                row.addWidget(btn)
            self._row(g, "Colours", "Orange is harder to tell apart with red-green colour blindness", row,
                      under=True)
            row = QHBoxLayout()
            row.setSpacing(4)
            for key, text in SIZE_NAMES.items():
                btn = self._choice(text, panel.size_name == key)
                btn.clicked.connect(lambda _=False, k=key: self.pick_size(k))
                self.sizes[key] = btn
                row.addWidget(btn)
            self._row(g, "Size", "Bigger letters and a wider list; it stays on top of your windows", row,
                      under=True)
            row = QHBoxLayout()
            row.setSpacing(4)
            for mode, text in MODE_NAMES:
                if mode == "docked" and os.name != "nt":
                    continue                     # Windows only: the Mac keeps its menu bar
                btn = self._choice(text, panel.mode == mode)
                btn.clicked.connect(lambda _=False, m=mode: self.pick_mode(m))
                self.modes[mode] = btn
                row.addWidget(btn)
            self._row(g, "Where the list sits", "On the edge: a small tab; rest the pointer on it", row, under=True)
            back = QPushButton("Move it back")
            back.clicked.connect(self.move_back)
            self.fields["back"] = back
            self._row(g, "Back in the top-right corner", "", back)
            if b.share is not None:
                tag = QPushButton()
                tag.clicked.connect(lambda: color_menu(tag, panel).exec_(QCursor.pos()))
                self.fields["color"] = tag
                self._row(g, "This computer's colour", "", tag)

        g = self._group(lay, "Reminders")
        for key in ("first_after_min", "repeat_every_min", "max_reminders"):
            text, hint = NUMBERS[key][:2]
            self._row(g, text, hint, self._number(key))

        g = self._group(lay, "The list")
        row = QHBoxLayout()
        row.setSpacing(8)
        hours = self._number("finished_max_age_h", prefix="for ")
        hours.setEnabled(st.include_finished)
        row.addWidget(hours)
        fin = self._switch("include_finished")
        fin.toggled.connect(hours.setEnabled)
        row.addWidget(fin)
        self._row(g, "Show finished chats", "In grey, until you open them", row)
        self._row(g, "Show chats that are working", "", self._switch("list_working"))
        self._row(g, "Show Claude's question", "And the answers it offers, under a chat that needs you",
                  self._switch("show_questions"))
        for key in ("stuck_after_min", "quiet_after_days"):
            text, hint = NUMBERS[key][:2]
            self._row(g, text, hint, self._number(key))

        g = self._group(lay, "Your computers")
        folder = QHBoxLayout()
        folder.setSpacing(4)
        path = _label("", name="hint" if not st.sync_dir else "", size=8.5)
        _elided(path, st.sync_dir or "Off", 170)
        path.setToolTip(st.sync_dir)
        self.fields["sync_dir"] = path
        folder.addWidget(path)
        pick = QPushButton("Choose…")
        pick.clicked.connect(self.pick_folder)
        folder.addWidget(pick)
        if st.sync_dir:
            off = QPushButton("Off")
            off.clicked.connect(lambda: self.set_folder(""))
            folder.addWidget(off)
        folder.insertStretch(1, 1)
        self._row(g, "Shared folder", "Synced by all your computers: one list across them", folder, under=True)
        for key, text, hint in (("list_remote", "List the other computers' chats", ""),
                                ("remind_remote", "Pop-ups for them too", ""),
                                ("sync_titles", "Share chat titles with them", "Off: they only see which computer")):
            sw = self._switch(key)
            sw.setEnabled(b.share is not None)
            self._row(g, text, hint, sw)

        g = self._group(lay, "Your phone")
        url = QLineEdit(st.phone_url)
        url.setPlaceholderText("https://…")
        url.setEchoMode(QLineEdit.PasswordEchoOnEdit)   # a secret: hidden unless you edit it
        url.setFixedWidth(128)
        url.textChanged.connect(lambda t: self._later("phone_url", t.strip()))
        url.editingFinished.connect(self.flush)
        self.fields["phone_url"] = url
        self._row(g, "Send to", "A Teams workflow or ntfy address · empty: off", url)
        text, hint = NUMBERS["phone_after_min"][:2]
        self._row(g, text, hint, self._number("phone_after_min"))
        test = QPushButton("Send a test")
        test.clicked.connect(self.test_phone)
        test.setEnabled(bool(st.phone_url))
        url.textChanged.connect(lambda t: test.setEnabled(bool(t.strip())))
        self.fields["phone_test"] = test
        said = _label("", name="hint", size=8)
        said.setWordWrap(True)
        said.hide()                              # until a test was sent
        self.fields["phone_said"] = said
        self._row(g, "Try it", "Teams gets the chat titles; ntfy only how many", test)
        g.addWidget(said)
        ready = cb.widget_folder(st.widget_dir) is not None
        self._row(g, "iPhone widget", "Through the free Scriptable app: counts on your home screen" if ready
                  else "Install the free Scriptable app on your iPhone first (iCloud on)", self._switch("widget"))
        names = self._switch("widget_titles")
        names.setEnabled(st.widget)
        self.fields["widget"].toggled.connect(names.setEnabled)
        self._row(g, "Chat titles in the widget", "They go through iCloud", names)

        g = self._group(lay, "Time log")
        self._row(g, "Write it for Time Tracker", "Only when Time Tracker shares a folder",
                  self._switch("time_log"))
        names = QLineEdit(st.time_log_folders)
        names.setPlaceholderText("Team handbook; Admin")
        names.setFixedWidth(128)
        names.textChanged.connect(lambda t: self._later("time_log_folders", t.strip()))
        names.editingFinished.connect(self.flush)
        self.fields["time_log_folders"] = names
        self._row(g, "Also note these folders", "Besides Clients, with ; between", names)
        pattern = QLineEdit(st.time_log_tickets)
        pattern.setPlaceholderText(r"TICKET-\d+")
        pattern.setFixedWidth(128)
        self.fields["time_log_tickets"] = pattern
        self._row(g, "Ticket numbers look like", "A regular expression", pattern)
        sample = QLineEdit()
        sample.setPlaceholderText("TICKET-1042")
        sample.setFixedWidth(128)
        self.fields["ticket_sample"] = sample
        said = _label("", name="hint", size=8)
        said.setWordWrap(True)
        self.fields["ticket_said"] = said
        self._row(g, "Try it on", "", sample)
        g.addWidget(said)
        pattern.textChanged.connect(self._tickets)
        sample.textChanged.connect(self._tickets)
        self._tickets()

        lay.addSpacing(4)
        foot = QHBoxLayout()
        foot.addWidget(_label("Changes apply at once.", name="hint", size=7.5))
        foot.addStretch(1)
        open_file = QPushButton("Open the settings file")
        open_file.setToolTip("claude_buddy.json: every setting, the rarer ones too")
        open_file.clicked.connect(self.open_file)
        foot.addWidget(open_file)
        lay.addLayout(foot)
        lay.addStretch(1)
        if self.body is not None:
            self.layout().removeWidget(self.body)
            self.body.hide()
            self.body.deleteLater()
        self.body = body
        self.layout().addWidget(body)
        for box in self.findChildren(QLineEdit) + self.findChildren(QSpinBox) + self.findChildren(QDoubleSpinBox):
            box.installEventFilter(self)
            if hasattr(box, "editingFinished"):
                box.editingFinished.connect(self.done_typing)
        self.sync()

    def done_typing(self):
        """The keyboard left a box: save it, and let the list catch up on what it held back."""
        self.flush()
        panel = self.buddy.panel
        if panel is not None and panel.held_back:
            QTimer.singleShot(0, panel.refresh)

    def sync(self, _count=None):
        """The look as it is now: the list may have moved to the edge, or changed colour."""
        panel = self.buddy.panel
        if panel is None or not self.themes:
            return
        try:
            for key, btn in self.themes.items():
                btn.setChecked(panel.theme == key)
            for mode, btn in self.modes.items():
                btn.setChecked(panel.mode == mode)
            for key, btn in self.sizes.items():
                btn.setChecked(panel.size_name == key)
            if "back" in self.fields:
                self.fields["back"].setEnabled(panel.anchor is not None)
            if "color" in self.fields and self.buddy.share is not None:
                colour = self.buddy.share.color
                name = next((n for n, v in PALETTE if v.lower() == colour.lower()), colour)
                swatch = QPixmap(12, 12)
                swatch.fill(QColor(colour))
                self.fields["color"].setIcon(QIcon(swatch))
                self.fields["color"].setText(name)
        except RuntimeError:
            pass                                 # its controls were deleted (the tab was built again)

    # ------------------------------------------------------------------ #
    def pick_theme(self, key: str):
        self.buddy.panel.set_theme(key)          # restyles this tab too
        self.sync()

    def pick_mode(self, mode: str):
        self.buddy.panel.set_mode(mode)
        self.sync()

    def pick_size(self, key: str):
        self.buddy.panel.set_size(key)           # builds this tab again, in the new size

    def move_back(self):
        self.buddy.panel.reset_position()
        self.sync()

    def pick_folder(self):
        start = self.buddy.settings.sync_dir or os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self, "Shared folder for your computers", start)
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder: str):
        self.buddy.change_setting("sync_dir", folder)
        self.build()                             # the computers' switches follow the folder
        if self.buddy.panel is not None:
            self.buddy.panel.refresh()           # its new height

    def test_phone(self):
        self.flush()                             # the address just typed
        self._said("Sending…", ok=True)
        self.buddy.test_phone()

    def _phone_said(self, why: str):
        self._said("Sent. Check your phone." if not why else f"Not sent: {why}.", ok=not why)

    def _said(self, text: str, *, ok: bool):
        try:
            said = self.fields.get("phone_said")
            if said is None:
                return
            said.setText(text)
            said.setVisible(bool(text))
            said.setObjectName("hint" if ok else "bad")
            said.style().unpolish(said)
            said.style().polish(said)
        except RuntimeError:
            pass                                 # the tab was built again, or closed

    def open_file(self):
        path = os.path.join(cb.data_dir(), cb.SETTINGS_FILE)
        if not os.path.exists(path):
            cb.save_setting("list_max_age_days", self.buddy.settings.list_max_age_days)   # a file to open
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _tickets(self, _text=None):
        pattern, said = self.fields["time_log_tickets"], self.fields["ticket_said"]
        ok, words = cb.ticket_test(pattern.text(), self.fields["ticket_sample"].text())
        said.setText(words)
        said.setObjectName("hint" if ok else "bad")
        said.style().unpolish(said)              # the new name's colour
        said.style().polish(said)
        if ok and pattern.text().strip() != self.buddy.settings.time_log_tickets:
            self._later("time_log_tickets", pattern.text().strip())
        else:
            self._pending.pop("time_log_tickets", None)   # kept as it was until it reads

    # ------------------------------------------------------------------ #
    def _group(self, lay, title: str) -> QVBoxLayout:
        lay.addSpacing(4)
        lay.addWidget(_label(title, name="section", size=8.5, bold=True))
        box = QFrame()
        box.setObjectName("group")
        inner = QVBoxLayout(box)
        inner.setContentsMargins(10, 3, 10, 3)
        inner.setSpacing(0)
        lay.addWidget(box)
        return inner

    def _row(self, group, text: str, hint: str, control, *, under: bool = False):
        """A line of the group: the words on the left (a hint under them), the control on the
        right, or under the words (`under`) when it is wide. A hairline between lines."""
        if group.count():
            rule = QFrame()
            rule.setObjectName("rule")
            rule.setFixedHeight(1)
            group.addWidget(rule)
        line = QWidget()
        outer = QVBoxLayout(line) if under else QHBoxLayout(line)
        outer.setContentsMargins(0, 5, 0, 5)
        outer.setSpacing(5 if under else 8)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(_label(text, size=8.5))
        if hint:
            h = _label(hint, name="hint", size=7.5)
            h.setWordWrap(True)
            words.addWidget(h)
        outer.addLayout(words, 1)
        if isinstance(control, QLayout):
            if under and not any(control.itemAt(i).spacerItem() for i in range(control.count())):
                control.addStretch(1)            # buttons to the left, unless the layout placed them
            outer.addLayout(control)
        else:
            outer.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)
        group.addWidget(line)

    def _choice(self, text: str, on: bool) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setChecked(on)
        btn.setAutoExclusive(False)              # checked by sync, from what is in use
        btn.setCursor(Qt.PointingHandCursor)
        return btn

    def _switch(self, key: str) -> _Switch:
        sw = _Switch(getattr(self.buddy.settings, key))
        sw.toggled.connect(lambda on, k=key: self.buddy.change_setting(k, bool(on)))
        self.fields[key] = sw
        return sw

    def _number(self, key: str, prefix: str = ""):
        _text, _hint, low, high, unit = NUMBERS[key]
        value = getattr(self.buddy.settings, key)
        whole = isinstance(value, int) or float(value).is_integer()
        box = QSpinBox() if isinstance(value, int) else QDoubleSpinBox()
        if isinstance(box, QDoubleSpinBox):
            box.setDecimals(0 if whole else 1)
        box.setRange(low, max(high, value))
        box.setValue(value)
        box.setSuffix(f" {unit}" if unit else "")
        box.setPrefix(prefix)
        box.setFixedWidth(QFontMetrics(box.font()).horizontalAdvance(f"{prefix}{high} {unit}") + 44)
        box.setAlignment(Qt.AlignRight)
        box.setKeyboardTracking(False)           # arrows and Return save; typing saves when it stops
        box.valueChanged.connect(lambda v, k=key, t=type(value): self._later(k, t(v)))
        self.fields[key] = box
        return box


# --------------------------------------------------------------------------- #
# Colour themes, picked per computer in the Settings window
# --------------------------------------------------------------------------- #
_CLAUDE = dict(
    surface="#353432", border="#55534e", text="#faf9f5", text2="#b8b5ab", text3="#a29f96", hover="#42413d",
    done_hover="#4f4e49", tab_on="#4a4945", chip="#403f3c", chip_hover="#4a4945", chip_on="#57554f",
    chip_on_border="#6e6c66", hairline="#45443f", bar_idle="#4a4945", sep="#75736c", idle="#807e77",
    age_recent="#d6d3ca", age_old="#9c9a92", client="#d6d3ca", client_border="#5f5d57", edge_idle="#a29f96",
    needs="#e9b44c", review="#7aa7e0", finished="#9c9a92", working="#d6d3ca", handed="#a17a1d", glow="#eaa53a",
    warn="#fca5a5", desk_bg="#262624", desk_row="#30302e", desk_section="#ece9e1", desk_pill_border="#6b5626",
    shadow=14, light=False)
THEMES = {
    "claude": ("Claude dark", _CLAUDE),
    "orange": ("Claude orange (needs you in Claude's orange)",
               dict(_CLAUDE, needs="#d97757", glow="#e0825f", desk_pill_border="#6b3a2a")),
    "light": ("Light", dict(
        surface="#ffffff", border="#d9d6cc", text="#1f1e1d", text2="#5e5d59", text3="#73726c", hover="#f0eee6",
        done_hover="#e8e6dc", tab_on="#ebe9e1", chip="#f0eee6", chip_hover="#e8e6dc", chip_on="#e0ddd3",
        chip_on_border="#c9c6bb", hairline="#ebe9e1", bar_idle="#d9d6cc", sep="#a3a199", idle="#b8b5ab",
        age_recent="#3d3d3a", age_old="#73726c", client="#3d3d3a", client_border="#c9c6bb", edge_idle="#8a8880",
        needs="#b7791f", review="#2f6fbf", finished="#8a8880", working="#5e5d59", handed="#9a6b12", glow="#d99a2b",
        warn="#c0392b", desk_bg="#faf9f5", desk_row="#ffffff", desk_section="#1f1e1d", desk_pill_border="#e3c48a",
        shadow=7, light=True)),
    "midnight": ("Midnight (near black, more contrast)", dict(
        surface="#1a1d24", border="#343a46", text="#ffffff", text2="#b9c0cc", text3="#9aa3b2", hover="#252a33",
        done_hover="#2e343f", tab_on="#2c323d", chip="#232831", chip_hover="#2c323d", chip_on="#363d4a",
        chip_on_border="#4a5262", hairline="#272c35", bar_idle="#343a46", sep="#5c6575", idle="#6b7485",
        age_recent="#e2e6ec", age_old="#9aa3b2", client="#e2e6ec", client_border="#4a5262", edge_idle="#9aa3b2",
        needs="#fbbf24", review="#60a5fa", finished="#9aa3b2", working="#e2e6ec", handed="#a17a1d", glow="#f59e0b",
        warn="#fca5a5", desk_bg="#12141a", desk_row="#1a1d24", desk_section="#f1f3f6", desk_pill_border="#6b5a1e",
        shadow=16, light=False)),
}
T: dict = {}                    # the theme in use (apply_theme)
THEME = "claude"


def apply_theme(name) -> str:
    """Make theme `name` (a THEMES key; anything else: Claude dark) the one in use: its
    colours in the constants, the dots and the style sheets. Windows already made take it
    when they set their style sheet again (ClaudePanel.set_theme). Returns the name used."""
    global THEME, SURFACE, BORDER, SEP_COLOUR, HAIRLINE, BAR_IDLE, GLOW_COLOUR, CLIENT_COLOUR, WARN_COLOUR
    global EDGE_IDLE, IDLE_COLOUR, PANEL_CSS, DESK_CSS, DOCK_CSS
    THEME = name if name in THEMES else "claude"
    T.clear()
    T.update(THEMES[THEME][1])
    SURFACE, BORDER, SEP_COLOUR, HAIRLINE, BAR_IDLE = T["surface"], T["border"], T["sep"], T["hairline"], T["bar_idle"]
    GLOW_COLOUR, CLIENT_COLOUR, WARN_COLOUR, EDGE_IDLE, IDLE_COLOUR = (T["glow"], T["client"], T["warn"],
                                                                      T["edge_idle"], T["idle"])
    DOT_COLOURS.update({cb.KIND_NEEDS_YOU: T["needs"], cb.KIND_REVIEW: T["review"], cb.KIND_FINISHED: T["finished"],
                        cb.KIND_HANDED: T["handed"], cb.KIND_WORKING: T["working"], cb.KIND_DUE: T["needs"],
                        cb.KIND_STUCK: T["needs"]})
    AGE_COLOURS.update(recent=T["age_recent"], old=T["age_old"])
    PANEL_CSS, DESK_CSS, DOCK_CSS = PANEL_CSS_T.substitute(T), DESK_CSS_T.substitute(T), DOCK_CSS_T.substitute(T)
    return THEME


def _mix(a: str, b: str, k: float) -> QColor:
    """Colour a, moved k (0 to 1) of the way to colour b."""
    ca, cb_ = QColor(a), QColor(b)
    return QColor(*(round(x + (y - x) * k) for x, y in ((ca.red(), cb_.red()), (ca.green(), cb_.green()),
                                                        (ca.blue(), cb_.blue()))))


def _ink(colour: str) -> str:
    """A computer's colour as text: darker on a light theme, so a pale one stays readable."""
    return QColor(colour).darker(170).name() if T.get("light") else colour


apply_theme("claude")


def apply_size(name) -> str:
    """Make size `name` (a cb.PANEL_SIZES key; anything else: normal) the one in use: the letters,
    the list's width and a chat row's height grow by it, the width never past the screen. Windows
    already made take it when they are built again (ClaudePanel.set_size). Returns the name used."""
    global SIZE, UI_SCALE, PANEL_W, ROW_H, CHOICES_H
    SIZE = name if name in cb.PANEL_SIZES else "normal"
    UI_SCALE = cb.PANEL_SIZES[SIZE]
    width = round(BASE_PANEL_W * UI_SCALE)
    screen = QApplication.primaryScreen() if QApplication.instance() else None
    if screen is not None:
        width = min(width, screen.availableGeometry().width() - 2 * (PANEL_MARGIN + SHADOW))
    PANEL_W = max(BASE_PANEL_W, width)
    ROW_H, CHOICES_H = round(BASE_ROW_H * UI_SCALE), round(BASE_CHOICES_H * UI_SCALE)
    return SIZE


@contextlib.contextmanager
def _normal_size():
    """Build a window that keeps its own fixed sizes (the docked strips) at the normal size."""
    global UI_SCALE
    kept, UI_SCALE = UI_SCALE, 1.0
    try:
        yield
    finally:
        UI_SCALE = kept


class DockBar(QWidget):
    """The docked strip on one screen: a Windows app bar on the chosen edge, so maximized
    windows stop at it, like at the taskbar. On a side, the waiting chats as a narrow list;
    on top or at the bottom, one line of chips. Re-placed when Windows says the taskbar or
    the screens changed, hidden while a full-screen app runs. Click a chat to open it;
    right-click for its edge, the list style, done and pause."""

    def __init__(self, manager, screen_name: str, edge: str):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.manager, self.buddy = manager, manager.panel.buddy
        self.screen_name, self.edge = screen_name, edge
        self.hwnd, self.callback, self.registered, self.fullscreen = 0, 0, False, False
        self.rows: list = []                     # chat rows or chips, for tests
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self.setStyleSheet(PANEL_CSS + DOCK_CSS)
        frame = QFrame()
        frame.setObjectName("dock")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        self.box = QVBoxLayout(frame)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.content = None

    def screen_(self):
        return next((s for s in QApplication.screens() if s.name() == self.screen_name), None)

    def side(self) -> bool:
        return self.edge in ("left", "right")

    def start(self):
        self.setWindowOpacity(min(1.0, max(0.7, self.buddy.settings.docked_opacity)))
        self.show()
        if _native() and os.name == "nt":
            try:
                _c, _w, _a, _s, user32 = _win32()
                self.hwnd = int(self.winId())
                self.callback = user32.RegisterWindowMessageW("ClaudeBuddyAppBar")
                appbar(ABM_NEW, self.hwnd, callback=self.callback, edge=self.edge)
                self.registered = True
            except Exception:
                self.registered = False
        self.place()
        self.rebuild()

    def place(self):
        """Ask Windows for the strip's room on its edge (QUERYPOS: off the taskbar and the
        other app bars), take it (SETPOS), and move there."""
        screen = self.screen_()
        if screen is None:
            return
        g = screen.geometry()
        size = cb.strip_size(self.edge, screen.logicalDotsPerInch() / 96.0)
        mon = monitor_rects().get(self.screen_name) if self.registered else None
        mon = mon or (g.x(), g.y(), g.x() + g.width(), g.y() + g.height())
        rect = cb.dock_rect(mon, self.edge, size)
        if self.registered:
            try:
                rect = cb.fit_rect(appbar(ABM_QUERYPOS, self.hwnd, edge=self.edge, rect=rect), self.edge, size)
                rect = appbar(ABM_SETPOS, self.hwnd, edge=self.edge, rect=rect)
                _c, _w, _a, _s, user32 = _win32()
                user32.SetWindowPos(self.hwnd, -1, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1],
                                    0x0010)      # HWND_TOPMOST, SWP_NOACTIVATE
            except Exception:
                pass
        left, top, right, bottom = rect
        self.setFixedSize(right - left, bottom - top)
        if not self.registered:
            self.move(left, top)

    def nativeEvent(self, event_type, message):
        """Windows' app bar notices: the taskbar or a screen changed, a full-screen app came or went."""
        try:
            if self.registered and bytes(event_type) == b"windows_generic_MSG":
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == self.callback:
                    if msg.wParam == ABN_POSCHANGED:
                        QTimer.singleShot(0, self.place)
                    elif msg.wParam == ABN_FULLSCREENAPP:
                        self.fullscreen = bool(msg.lParam)
                        self.setVisible(not self.fullscreen)
        except Exception:
            pass
        return False, 0

    def stop(self):
        """Give the room back to the other windows (ABM_REMOVE) and hide."""
        if self.registered:
            try:
                appbar(ABM_REMOVE, self.hwnd, edge=self.edge)
            except Exception:
                pass
            self.registered = False
        self.hide()

    def rebuild(self):
        try:
            if self.content is not None:
                self.box.removeWidget(self.content)
                self.content.hide()
                self.content.deleteLater()
            with _normal_size():                 # the strips keep their own size
                self.content = self._build_side() if self.side() else self._build_line()
            self.box.addWidget(self.content)
        except Exception:
            pass

    def _chat_tip(self, r) -> str:
        return f"{r.title}\n{r.detail}\n{_waited(r)}\n" + (f"On the {r.source}" if r.source else _hint(r))

    def _build_side(self) -> QWidget:
        b, now = self.buddy, now_ms()
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(2)
        width = self.width() - 12
        kinds = {x.kind for x in cb.actionable(b.waiting)}
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 4, 2)
        head.addWidget(_dot(next((k for k in HEAD_KINDS if k in kinds), cb.KIND_FINISHED)))
        head.addWidget(_elided(_label("", bold=True, size=8.5), cb.panel_head(b.waiting, b.paused())[8:]
                               or "nothing waiting", width - 70), 1)
        if b.here:
            head.addWidget(_color_button(self.manager.panel, b.here, b.colors.get(b.here) or cb.computer_color(b.here)))
        lay.addLayout(head)
        lines = ([(b.here or "Here", cb.current_text(b.current))] if b.current else []) + list(b.remote_current)
        for who, text in lines:
            lab = _elided(_label("", name="detail", size=7.5), f"{who}: {text}", width - 8)
            lab.setContentsMargins(6, 0, 4, 0)
            lay.addWidget(lab)
        fit = max(1, (self.height() - 70 - 16 * len(lines)) // DOCK_ROW_H)
        rows, more = cb.panel_rows(b.waiting, now, stale_after_h=b.settings.toast_max_age_h, limit=fit,
                                   here=b.here, colors=b.colors)
        self.rows = []
        self._side_rows(lay, rows, width)
        if more:
            lay.addWidget(_label(f"  + {more} more", name="more", size=7.5))
        panel = self.manager.panel
        if b.quiet or b.desk_items():                # pinned or gone quiet: one line, as in the list
            lay.addWidget(_desk_line(b, width, size=7.5, open_=panel.desk_open, on_click=panel.toggle_desk))
            if panel.desk_open:
                room = max(2, (self.height() - 110 - 16 * len(lines)) // DOCK_ROW_H - len(self.rows))
                pins, quiet, more = desk_unfolded(b, now, min(DESK_ROWS, room))
                self._side_rows(lay, pins + quiet, width, lit=False)
                window = _desk_window_line(more, width, size=7.5)
                window.clicked.connect(b.open_desk)
                lay.addWidget(window)
        lay.addStretch(1)
        return w

    def _side_rows(self, lay, rows, width: int, *, lit: bool = True):
        for r in rows:
            indent = 8 * r.depth
            row = _Clickable("row", self._chat_tip(r) if r.kind != cb.KIND_GROUP else r.title)
            row.setProperty("desktop_id", r.desktop_id)
            row.setStyleSheet(_bar(r))
            rl = QHBoxLayout(row)
            rl.setContentsMargins(4, 3, 4, 3)
            rl.setSpacing(5)
            row.clicked.connect(lambda sid=_target(r): self.buddy.open(sid))
            if r.kind == cb.KIND_GROUP:
                rl.addWidget(_elided(_label("", name="more", size=7.5), r.title, width - 12 - indent), 1)
                lay.addWidget(_indented(row, indent))
                continue
            rl.addWidget(_dot(r.kind, r.activity, lit, r.read), 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(_elided(_label("", name="stale" if r.stale else "", bold=True, size=8), r.title,
                                  width - 30 - indent))
            line = QHBoxLayout()                     # its time (coloured while new), then the rest
            line.setSpacing(5)
            room = width - 30 - indent
            if r.kind != cb.KIND_HANDED:
                age = _age(r, 7.5)
                line.addWidget(age)
                room -= age.sizeHint().width() + 5
            rest = r.detail if r.kind in (cb.KIND_HANDED, cb.KIND_WORKING) or r.pinned else (r.client or "")
            line.addWidget(_elided(_label("", name="detail", size=7.5), rest, max(20, room)), 1)
            col.addLayout(line)
            rl.addLayout(col, 1)
            lay.addWidget(_indented(row, indent))
            self.rows.append(row)

    def _build_line(self) -> QWidget:
        b, now = self.buddy, now_ms()
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(8, 1, 8, 1)
        lay.setSpacing(6)
        kinds = {x.kind for x in cb.actionable(b.waiting)}
        lay.addWidget(_dot(next((k for k in HEAD_KINDS if k in kinds), cb.KIND_FINISHED)))
        text = cb.panel_head(b.waiting, b.paused())
        if b.current:
            text += "  ·  " + cb.current_text(b.current)
        for who, other in b.remote_current:
            text += f"  ·  {who}: {other}"
        head = _label(text, bold=True, size=8)
        lay.addWidget(head)
        if b.here:
            lay.addWidget(_color_button(self.manager.panel, b.here, b.colors.get(b.here) or cb.computer_color(b.here)))
        room = self.width() - head.sizeHint().width() - 140
        rows, more = cb.panel_rows(b.waiting, now, stale_after_h=b.settings.toast_max_age_h, limit=50,
                                   here=b.here, colors=b.colors)
        chats = [r for r in rows if r.kind != cb.KIND_GROUP]
        fit = max(0, room // (DOCK_CHIP_W + 6))
        self.rows = []
        for r in chats[:fit]:
            chip = _Clickable("chip", self._chat_tip(r))
            chip.setProperty("desktop_id", r.desktop_id)
            if r.computer:
                chip.setStyleSheet(f"QFrame#chip {{ border-left: 3px solid {_bar_colour(r)}; }}")
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(6, 1, 6, 1)
            cl.setSpacing(4)
            cl.addWidget(_dot(r.kind, r.activity, read=r.read))
            cl.addWidget(_elided(_label("", name="stale" if r.stale else "", size=8), r.title, DOCK_CHIP_W - 30))
            chip.clicked.connect(lambda sid=_target(r): self.buddy.open(sid))
            lay.addWidget(chip)
            self.rows.append(chip)
        hidden = len(chats) - len(self.rows) + more
        if hidden > 0:
            lay.addWidget(_label(f"+ {hidden} more", name="more", size=8))
        if b.quiet or b.desk_items():                # the Desk: its counts, a click opens it
            desk = _Clickable("chip", "Your Desk: pinned for later, gone quiet, done this week. Click to open it.")
            dl = QHBoxLayout(desk)
            dl.setContentsMargins(6, 1, 6, 1)
            dl.addWidget(_label("▤ " + b.desk_line(), name="more", size=8))
            desk.clicked.connect(b.open_desk)
            lay.addWidget(desk)
        lay.addStretch(1)
        return w

    def contextMenuEvent(self, ev):
        menu = QMenu(self)
        w, sid = self.childAt(ev.pos()), None
        while w is not None and w is not self and sid is None:
            sid = w.property("desktop_id") or None
            w = w.parentWidget()
        if sid:
            add_chat_actions(menu, self.buddy, sid)
        else:
            menu.addAction(self.buddy.desk_line().replace("Desk", "Open the Desk", 1)).triggered.connect(
                self.buddy.open_desk)
            menu.addAction("Projects: your chats by folder").triggered.connect(self.buddy.open_projects)
        if self.buddy.hidden:
            menu.addAction(bring_back_text(len(self.buddy.hidden))).triggered.connect(self.buddy.bring_back)
        if self.buddy.snoozed:
            menu.addAction(wake_text(len(self.buddy.snoozed))).triggered.connect(lambda: self.buddy.wake())
        if not menu.isEmpty():
            menu.addSeparator()
        edge_menu = menu.addMenu("This screen's strip")
        for edge in cb.DOCK_EDGES:
            act = edge_menu.addAction(edge.capitalize() if edge != "off" else "Off (no strip on this screen)")
            act.setCheckable(True)
            act.setChecked(edge == self.edge)
            act.triggered.connect(lambda _=False, e=edge: self.manager.panel.set_dock_edge(self.screen_name, e))
        menu.addSeparator()
        if self.buddy.paused():
            menu.addAction("Resume reminders").triggered.connect(self.buddy.resume)
        else:
            menu.addAction("Pause reminders for 1 hour").triggered.connect(lambda: self.buddy.pause(60))
        add_hide_action(menu, self.manager.panel)
        add_settings_lines(menu, self.buddy)
        menu.exec_(ev.globalPos())


class DockManager(QObject):
    """One DockBar per screen whose edge is not "off" (docked mode only), kept in step with
    the screens, the chats and the Claude app; every strip given back on exit. A strip left
    by a run that was killed (its window gone) is given back at start."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel, self.buddy = panel, panel.buddy
        self.bars: dict = {}
        app = QApplication.instance()
        if app is not None:
            app.screenAdded.connect(lambda _s: self.sync())
            app.screenRemoved.connect(lambda _s: self.sync())
            app.aboutToQuit.connect(self.release_all)
        self.clear_stale()

    def wanted(self) -> bool:
        b = self.buddy
        return bool(self.panel.mode == "docked" and b.settings.panel and not self.panel.list_hidden
                    and b.holds_lock() and b.claude_open is not False)

    def edges(self) -> dict:
        primary = QApplication.primaryScreen()
        screens = [(s.name(), s.geometry().width(), s.geometry().height(), s is primary)
                   for s in QApplication.screens()]
        return cb.dock_edges(screens, self.panel.dock_choice, self.buddy.settings.dock_edges)

    def sync(self):
        try:
            if not self.wanted():
                self.release_all()
                return
            edges = self.edges()
            for name, bar in list(self.bars.items()):
                if edges.get(name, "off") != bar.edge:
                    bar.stop()
                    bar.deleteLater()
                    del self.bars[name]
            for name, edge in edges.items():
                if edge != "off" and name not in self.bars:
                    self.bars[name] = DockBar(self, name, edge)
                    self.bars[name].start()
            for bar in self.bars.values():
                if not bar.fullscreen:
                    bar.rebuild()
            self._remember()
        except Exception:
            pass

    def release_all(self):
        for bar in self.bars.values():
            bar.stop()
            bar.deleteLater()
        self.bars = {}
        self._remember()

    def _remember(self):
        try:
            path = os.path.join(cb.data_dir(), DOCK_FILE)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump([bar.hwnd for bar in self.bars.values() if bar.registered], f)
            os.replace(path + ".tmp", path)
        except OSError:
            pass

    def clear_stale(self):
        """App bars of a run that ended without giving them back (killed, crashed): their
        window is gone, so give their room back (ABM_REMOVE with the old window id)."""
        try:
            with open(os.path.join(cb.data_dir(), DOCK_FILE), encoding="utf-8") as f:
                hwnds = [h for h in json.load(f) if isinstance(h, int)]
        except (OSError, ValueError):
            return
        if not (_native() and os.name == "nt"):
            return
        try:
            _c, _w, _a, _s, user32 = _win32()
            for h in hwnds:
                if not user32.IsWindow(h):
                    appbar(ABM_REMOVE, h)
        except Exception:
            pass
        self._remember()
