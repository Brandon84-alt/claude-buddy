"""
claude_buddy_tray.py - Claude Buddy: a tray icon (macOS: menu-bar icon) that
reminds you when a Claude Desktop code session is waiting on you.

    pythonw claude_buddy_tray.py            # run (one instance per user)
    python  claude_buddy_tray.py --check    # print what it sees (no titles) and exit

It starts at login but shows itself only while the Claude desktop app is open:
no icon, list or reminder while Claude is closed (only_with_claude).

Windows and macOS. With sync_dir set (a folder your computers all sync, such
as OneDrive), the Mac's list also shows your other computers' waiting chats
(Windows: only with list_remote, since it cannot open them).

The Time Tracker now does the same on its own tray icon (claude_buddy_enabled,
default on). While it does, this app does not start, and a running copy quits
within one poll: you never get the same reminder twice. Keep it only on a PC
without the tracker, or with claude_buddy_enabled set to false.

The icon shows how many chats are waiting. A reminder pops up 5 min after a
chat starts waiting on you (or after you last looked at it), then every
20 min, 4 times at most. Left-click the icon or a reminder to open the oldest
waiting chat; right-click for the list, pause and quit. The waiting chats also
show in a small list in the top-right corner of the screen (one click per chat;
click its header to fold it into one line). Tune the timings and the list in
<data_dir>/claude_buddy.json (keys: claude_buddy.Settings).

Rules and file reading: claude_buddy.py; Qt side: claude_buddy_qt.py.
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claude_buddy as cb  # noqa: E402


UPDATE_EVERY_MS = 5 * 60 * 1000


def now_ms() -> int:
    return int(time.time() * 1000)


def update_step(st, here: str) -> tuple:
    """(action, why). action: "updated" when a newer version (the newest GitHub release with
    update_repo, else the sync folder's) was copied over this install (restart now),
    "published" when this install was newer and is now in the sync folder for the user's
    other computers, else None; why says so in words (both logged). Never raises."""
    if not st.auto_update:
        return None, "auto-update off"
    if st.update_repo:                                      # from GitHub: no sync folder in between
        try:
            m, why = cb.check_github(st.update_repo)
            if m is None:
                return None, why
            failed = cb.apply_update(m, here)
            if failed:
                return None, f"{m['version']} could not be copied over this install ({failed})"
            why = f"updated {cb.VERSION} -> {m['version']} (GitHub)"
            cb.log_update(why)
            return "updated", why
        except Exception as e:                              # noqa: BLE001  (never stop the app)
            return None, f"update check failed: {e}"
    if not st.sync_dir:
        return None, "no sync folder, no update_repo"
    try:
        m, why = cb.check_update(st.sync_dir)
        if m is not None:
            failed = cb.apply_update(m, here)
            if not failed:
                why = f"updated {cb.VERSION} -> {m['version']}"
                cb.log_update(why)
                return "updated", why
            return None, f"{m['version']} could not be copied over this install ({failed})"
        current = cb.published_manifest(st.sync_dir)
        if current is None and os.path.exists(os.path.join(st.sync_dir, cb.UPDATE_FILE)):
            return None, why            # there, but unreadable or incomplete: never overwrite it blindly
        if current is None or cb.version_tuple(cb.VERSION) > cb.version_tuple(current["version"]):
            if cb.publish_app(here, st.sync_dir):
                cb.remove_legacy_app_dir(st.sync_dir)
                why = f"published {cb.VERSION}"
                cb.log_update(why)
                return "published", why
            return None, f"could not publish {cb.VERSION} to the sync folder"
        return None, why
    except Exception as e:                                  # noqa: BLE001  (never stop the app)
        return None, f"update check failed: {e}"


def check() -> int:
    st = cb.load_settings()
    roots = cb.session_roots()
    print(f"Claude Buddy {cb.VERSION}")
    print("session folders:")
    for r in roots or ["(none found)"]:
        print(f"  {r}")
    now = now_ms()
    scanner = cb.SessionScanner(max_age_days=st.list_max_age_days)
    sessions = scanner.scan(now)
    waiting = cb.waiting_list(sessions, include_review=st.include_review_ready, now_ms=now,
                              max_age_days=st.list_max_age_days)
    tracker = cb.claim_active(os.path.join(cb.data_dir(), cb.CLAIM_FILE), time.time(), max(90.0, 3 * st.poll_s))
    print(f"Claude app open: {'yes' if cb.claude_app_open(with_remote=st.awake_with_remote) else 'no'}"
          + (" (or Windows App)" if cb.MAC and st.awake_with_remote else "")
          + ("" if st.only_with_claude else " (shown either way: only_with_claude is off)"))
    print(f"sessions: {len(sessions)}, waiting: {len(waiting)}, foreground: {cb.foreground_exe()}, "
          f"in view: {(cb.in_view(sessions) or '-')[:14]}, tracker reminds: {'yes' if tracker else 'no'}")
    for w in waiting:
        print(f"  {w.desktop_id[:14]}  {w.kind:9}  waiting {cb.age_text(now - w.since_ms)}")
    s = scanner.stats
    unseen = cb.unseen_desktop_chats({m.cli_id for m in scanner.all if m.cli_id}, now)
    problem = cb.read_problem(s, unseen)
    print(f"reading Claude's chats: {'PROBLEM: ' + problem if problem else 'ok'} "
          f"({s['recent']} chat files changed in 7 days, {s['readable']} read; {s['with_status']} of "
          f"{s['ended']} ended turns with a status" + (f", unknown: {', '.join(s['unknown'])}" if s['unknown'] else "")
          + f"; {unseen} Code-tab chats in the last 2 h with no file)")
    if st.sync_dir:
        name = cb.machine_name()
        shared = cb.read_shared(st.sync_dir, name, now)
        print(f"sync folder: {st.sync_dir} ({'found' if os.path.isdir(st.sync_dir) else 'MISSING'}), "
              f"this computer: {name} shown as \"{cb.machine_label(name)}\", "
              f"titles shared: {'yes' if st.sync_titles else 'no'}")
        for label, other, version, age, status in cb.shared_computers(st.sync_dir, name, now):
            state = "on" if age <= cb.SYNC_STALE_MS else "off or asleep"
            print(f"other computer: {other} (\"{label}\"), Claude Buddy {version or 'older than 1.1.0'}, "
                  f"last seen {cb.age_text(age)} ago ({state})")
            if status.get("update"):
                print(f"  its auto-update: {status['update']}")
            for problem in status.get("problems") or []:
                print(f"  it cannot read: {problem}")
            if status.get("read"):
                print(f"  it cannot read its Claude chats: {status['read']}")
        for problem in cb.folder_problems(st.sync_dir, name):
            print(f"this computer cannot read: {problem}")
        print(f"other computers' waiting chats: {len(shared)}"
              + ("" if st.list_remote else " (not in this computer's list: list_remote is off)"))
        for w in shared:
            print(f"  {w.desktop_id[:14]}  {w.kind:9}  waiting {cb.age_text(now - w.since_ms)}  on {w.source}")
    else:
        print("sync: off (no sync_dir in claude_buddy.json)")
    if st.update_repo:
        why = cb.check_github(st.update_repo)[1] or "a newer release is ready to take"
        print(f"auto-update from GitHub ({st.update_repo}): {'on' if st.auto_update else 'off'}, {why}")
    elif st.sync_dir:
        why = cb.check_update(st.sync_dir)[1] or "a newer version is ready to take"
        print(f"auto-update from the sync folder: {'on' if st.auto_update else 'off'}, {why}")
    return 0


def run() -> int:
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
    from PyQt5.QtWidgets import QApplication, QMenu, QSystemTrayIcon

    import claude_buddy_qt as cbq

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    cbq.hide_dock_icon()            # macOS: a menu-bar app, no Dock icon

    def make_icon(n: int) -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#d97706") if n else QColor("#64748b"))
        p.drawEllipse(2, 2, 60, 60)
        p.setPen(QColor("white"))
        font = QFont(cbq.FONT_FAMILY) if cbq.FONT_FAMILY else QFont()   # macOS: no Segoe UI lookup
        font.setPointSize(30 if n < 10 else 22)
        font.setBold(True)
        p.setFont(font)
        p.drawText(pm.rect(), Qt.AlignCenter, str(n) if n else "✓")
        p.end()
        return QIcon(pm)

    tray = QSystemTrayIcon(make_icon(0))
    buddy = cbq.ClaudeBuddy(tray, integrated=False, toast_icon=make_icon)
    if buddy.tracker_active() or not buddy.has_lock():
        return 0                # the tracker reminds, or Claude Buddy is already running
    if not QSystemTrayIcon.isSystemTrayAvailable():
        buddy.release()
        return 1

    count = [-1]

    def refresh(n: int):
        if n != count[0]:
            count[0] = n
            tray.setIcon(make_icon(n))
        tray.setToolTip("Claude Buddy: " + buddy.summary())

    def build_menu():
        buddy.fill_menu(menu)
        menu.addAction("Quit Claude Buddy").triggered.connect(app.quit)

    menu = QMenu()
    menu.aboutToShow.connect(build_menu)
    tray.setContextMenu(menu)
    if not cb.MAC:                  # macOS: a click on the menu-bar icon opens its menu
        tray.activated.connect(lambda reason: buddy.open_oldest() if reason == QSystemTrayIcon.Trigger else None)
    buddy.changed.connect(refresh)
    buddy.superseded.connect(app.quit)
    buddy.awake.connect(tray.setVisible)   # the icon comes and goes with the Claude app
    panel = cbq.ClaudePanel(buddy)  # noqa: F841  (kept alive for the app's lifetime)
    tray.setToolTip("Claude Buddy")
    here = os.path.dirname(os.path.abspath(__file__))

    def check_update():
        action, why = update_step(buddy.settings, here)
        if action is None and why != buddy.update_status:
            cb.log_update(why)          # each change of reason, not every 5 minutes
        buddy.update_status = why       # in this computer's shared file, for --check elsewhere
        buddy.update_checked_ms = now_ms()   # the menus' last line: "up to date (checked 18:35)"
        if action == "updated":
            buddy.release()
            cb.relaunch(os.path.join(here, "claude_buddy_tray.py"))
            app.quit()

    updater = QTimer()
    updater.timeout.connect(check_update)
    updater.start(UPDATE_EVERY_MS)
    QTimer.singleShot(30 * 1000, check_update)
    buddy.start()
    try:
        return app.exec_()
    finally:
        buddy.release()


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv[1:] else run())
