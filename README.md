# Claude Buddy

A small reminder for the Claude desktop app. When a chat in the **Code** tab is waiting on
you (Claude asked you something, or finished work for you to review), it shows up in a small
list that stays on top of your windows, and you get a pop-up. Chats stop sitting there
forgotten while you are on a call or another task.

Windows and macOS. No admin rights. It never changes your chats and never sends them
anywhere. It comes and goes with the Claude app: nothing on screen while Claude is closed.

<img src="docs/panel.png" width="408" alt="The list, with made-up chats: the header says 2 need you, with 2 to review, 1 working and 1 finished under it; the Waiting and Projects tabs; chats that need you in amber, chats to review in blue, one working, one finished in grey, and the Desk line at the bottom">

## What you get

- **A small list, always on top**, in the top-right corner of the screen to start. Drag it
  anywhere, or push it against a side of the screen to tuck it away. It shows while there is
  something to show (a chat waiting on you, a chat on the Desk, the client you are on), and
  never takes the keyboard from the window you type in.
- **A pop-up** when a chat has waited a few minutes, and a **tray icon** (macOS: a menu bar
  icon) with the same list.
- **Only while the Claude app is open.** It starts with your session and stays out of sight
  (no icon, no list, no pop-up) until you open Claude. It appears within a few seconds, and
  disappears when you quit Claude.
- **Projects:** every chat of the last 7 days, by the folder or repository it works in.
- **The Desk:** where the chats you will come back to later wait, so the list stays short.
- **It fits Claude:** the warm greys of Claude's dark theme by default, or one of three
  other colour themes.
- **It says when it can no longer read Claude's chats**, for example after a Claude app
  update, instead of showing an empty list (see "How it works").
- **Optional: one list across your computers**, for example a Mac and a Windows Cloud PC you
  use from it (see "One list across your computers").

### The list

- **The header** says the most urgent count in large text, in its colour ("2 need you" in
  amber), and the others small and grey under it ("2 to review · 1 working · 1 finished").
  With nothing waiting it says "Nothing waiting", and "Can't tell what waits" in red when it
  cannot read Claude's chats. **Click the header** to fold the list into a small pill that
  keeps only the large line; hover the pill for all the counts, click it to unfold.
- **A thin edge along its top** tells you what waits from the corner of your eye: amber when
  a chat needs you, blue when one is to review, red when it cannot read Claude's chats, none
  when nothing waits. The folded pill has it too.
- **Two tabs** under the header: **Waiting**, the list below, and **Projects** (see
  "Projects").
- **One line per waiting chat**, newest first. An amber dot that glows and slowly breathes
  means Claude needs your answer. A blue dot means work is ready for your review.
  - Under the title: the one-line ask written by the Claude app. On the right: how long it
    has been waiting since Claude's last message (`12 min`, `15h 05m`, `2 d`); hover the
    chat for the clock time ("Waiting since 14:32").
  - **Claude's own question.** When a chat that needs you asked a question (a question card,
    a plan to approve, or the question in its next-step box), the list shows that question
    instead, on up to two lines, with the answers it offers as small grey tags under it
    ("CSV", "Excel", "Both"). You see whether it's a quick yes or needs thought before you
    switch. Click the chat to answer in Claude. Read from the end of that chat's transcript on
    this computer, and kept like the titles: in memory, and in the sync file when you share
    titles. "Show Claude's question" in Settings turns it off.
  - **Looks stuck**: a ⚠ in amber for a chat whose turn still runs but has written nothing
    for 20 minutes (2 hours while a helper or a background job runs), or whose last 3 tool
    calls failed with the same error. It counts as waiting on you ("1 looks stuck" in the
    header), with its pop-ups, so you find out before you come back to nothing done. A turn
    silent for more than a day is left alone. "Mark a chat stuck after" in Settings sets the
    20 minutes (0: never).
  - A chat started from another one (a side chat) shows under it, indented, like in the
    Claude app's sidebar. The chat it came from shows as a grey line if it is not waiting
    itself; click it to open it.
  - Greyed out: waiting for more than 12 hours, so there are no more pop-ups for it.
  - Grey dot, at the bottom: a chat that **finished** (nothing asked of you) and that you
    have not opened since. No pop-up, not in the count. It leaves the list when you open the
    chat, or after 24 hours. A chat that finishes while it is on your screen counts as seen.
  - **Working right now**: every chat whose turn is running shows what it is doing, from the
    moment you start it, as one emoji that slowly fades in and out: 🔨 building or testing,
    ✏️ editing files, 🔎 reading files, 🌐 in the browser, 👥 helpers at work, ⏳ waiting on a
    long job, ⌨️ running commands, 🔌 using a connector, 💭 thinking. Counted in the header
    ("1 working"), never a pop-up, no ✓. Read from the end of that chat's transcript on this
    computer; only the kind (never a command) goes to your other computers. A chat whose turn
    ended or was stopped is not "working", and one waiting on a question card, or whose turn
    ended on a question in the next-step box, counts as needing you. A chat silent for
    15 minutes stops counting as working, or after 2 hours while it waits on a tool call (a
    build, a helper). `list_working: false` lists them only under a chat that waits on you.
  - **Chats that work together.** When a chat's last turn passed its work to another chat
    (it sent that chat a message, started a side chat, has a side chat still working, or only
    passed on a side chat's report while that side chat still waits on you, works, or has
    moved on since), it no longer counts as waiting on you: it shows a dim amber ring and
    "→ the other chat", with that chat's state ("working now", "needs you there",
    "finished there"). A click opens the chat the work is in. If that chat passed the work on
    again later, the list follows it to the end; if the work came back, the first chat keeps it.
- **Read.** A chat ready for your review that you opened after it finished shows a dim blue
  ring and "Read": not counted, no pop-up. Click its ✓ when you are done with it. (A chat that
  asked you something stays amber until you answer: opening it is not answering.)
- **What's new stands out.** For its first 15 minutes, a chat's waiting time sits in a small
  tag in its dot's colour (amber: needs you or back from the Desk; blue: to review). Then it
  turns light grey, and dim after 2 hours.
- **One row per thing to do.** A chat that only passed its work to a chat in the list has
  no row of its own: it joins a grey line above that chat ("Website redesign › Image
  cleanup"), and leaves with it when you ✓, pin it, or it goes quiet.
- **Focus limit.** More than 6 chat trees in the list (`focus_limit`) and a line under them
  offers to pin the quietest one: "7 on the go, more than 6 · pin “...”?".
- **Click a chat** to open it in Claude.
- **Click the ✓** when you are finished with a chat and don't want to answer it. It leaves
  the list, the count and the pop-ups. It comes back only if Claude writes something new in
  that chat. To undo, right-click the list, or open the tray icon menu, then pick
  "Bring back N chats marked done".
- **Right-click a chat** for "Remind me in 30 min" or "in 1 h" (see "Snooze one chat"),
  "Pin for later…", "Done", and "Open the Desk". **Right-click the list** for "Open the
  Desk", "Projects", "Bring back", "Pause reminders for 1 hour", "Hide the list", "Lock
  position" and "Settings…".
- **Settings, in the list itself.** The ⚙ next to the Waiting and Projects tabs (or
  "Settings…" at the bottom of every right-click menu, and of the tray or menu bar icon's
  menu) turns the list to its Settings tab: this computer's settings in plain words, colours,
  where the list sits, reminders, which chats the list shows, your computers and the time log.
  A change is used at once, no restart. Click ⚙ again, or another tab, to go back (see
  "Settings").
- **Which version?** The last line of every right-click menu (the list, the docked strip,
  the tray or menu bar icon): "Claude Buddy 1.18.0 · up to date (checked 18:35)", or what
  stopped the last update check. Also at the bottom of the Desk.

### When a chat waits

- **It catches your eye.** When a chat starts waiting for you, the dot before the header's
  large count grows and sends out a ring, 3 times (about 3 seconds); while a chat needs you,
  it then breathes slowly. The list itself stays still. Claude Buddy learns how many chats
  usually wait for you (an average of about the last working day, kept on this computer):
  when at least 3 wait and more than usual, a light also sweeps the top edge, 3 times, then
  once every 8 seconds while it stays so.
- **Pop-ups**: the first one 5 minutes after a chat starts waiting, then every 20 minutes,
  4 at most per turn. They stop while you are looking at that chat.
- **Snooze one chat.** Right-click a chat that waits on you, then "Remind me in 30 min" or
  "Remind me in 1 h". It leaves the list, the count and the pop-ups until then, and the
  header's small line says "1 snoozed". When the time is up it comes back, with a pop-up at
  once (even past the usual 4 pop-ups or 12 hours: you asked for it). The snooze holds the
  turn it waits on: when the chat moves on (you answer it, or Claude writes again), it is
  back at once with its new state; opening it without answering keeps it snoozed. The tray
  icon menu lists the snoozed chats with when they come back; "Bring back N snoozed chats
  now" there or in the list's right-click menu ends it early, with no pop-up. A restart keeps
  it, and with one list across your computers the chat is snoozed on all of them.
- **Your phone, when you are away** (off until you set it up, in Settings, "Your phone"): when
  a chat has waited 10 minutes and none of your computers had keyboard or mouse input for
  10 minutes, one message goes to your phone, once per waiting turn. Give it a web address:
  - a **Teams workflow** (Power Automate, "Post to a chat when a webhook request is
    received"): the message names the chats and their questions; it stays in your
    Microsoft 365;
  - or an **ntfy** topic (`https://ntfy.sh/your-topic`, with the ntfy app on your phone):
    only how many chats wait, never a title, since chat titles often carry client names.

  "Send a test" checks the address. With one list across your computers, each computer
  tells your phone about its own chats, and you count as away only when every one of them is
  idle. Nothing goes while reminders are paused.
- **An iPhone widget** (Settings, "Your phone", "iPhone widget"): your counts on the home
  screen ("2 need you", "1 looks stuck · 1 to review", the oldest chat's waiting time), and on
  the medium and large widgets the chats themselves, with the time it was last updated.
  1. Install the free **Scriptable** app on your iPhone, with iCloud on for it (the same
     Apple account as your computer). Its folder then shows in iCloud Drive on the computer.
  2. Turn on "iPhone widget". Claude Buddy writes a small status file and the widget's script
     ("Claude Buddy") into that folder, and keeps the status up to date.
  3. On the iPhone: touch and hold the home screen, add a Scriptable widget, then edit it
     and pick the "Claude Buddy" script.

  iOS refreshes widgets on its own schedule, often every 15 minutes or so: it is for a glance,
  the phone message is for news. It updates while Claude Buddy runs (the Claude app open), and
  says "Claude is closed" or "not updated since 18:05" otherwise. On the Mac, the list holds
  the Cloud PC's chats too, so one widget covers both. The file goes through iCloud: counts
  and times only, unless you turn on "Chat titles in the widget".
- **Pause reminders for 1 hour** (right-click the list, or the tray icon menu): no pop-up, no
  pulse, no sweep, no phone message for any chat until it ends or you pick "Resume reminders". The chats stay
  in the list. To set one chat aside for days, pin it for later (see "The Desk").

### Where it sits

- **Drag the header** to move the list to any screen. It stays where you drop it, also after
  a restart. "Lock position" (right-click the list) keeps it from moving. "Back to the
  top-right corner" (the tray or menu bar icon's menu, or Settings) puts it back.
- **Push it against the left or right side of the screen** and it tucks away there: only a
  small tab stays on the edge, with a dot and the header's count in the colour of what waits
  ("● 2" in amber). Rest the pointer on the tab and the list comes out; move away and it
  tucks back. Drag it well away from the side and it floats again.
- **Where the list sits** (Settings):
  - **Floating**: the movable list above.
  - **On the edge**: the list tucks away and leaves a small tab on the edge of the
    screen it sits on (right or left), level with its top, so it never gets in the way. The
    tab shows a dot and the header's count, amber when a chat needs you, blue for a review,
    a grey dot otherwise; its dot pulses like the header's. Pushing the list against the
    side of the screen picks this style too. Rest the pointer on the tab for a moment and
    the list fades in, against that edge; move away and it tucks away again a second later
    (not while one of its menus is open). Clicks go through the tab to the window under it,
    and a pointer passing over it with a button down (dragging a scrollbar) does not bring
    the list out. Pop-ups and the tray icon carry on as usual. Drag the list's header to
    move it to the other side or to another height; drag it well away from the side and it
    floats again. (Before 1.18.0 this was the see-through "Ghost list", now replaced.)
  - **Docked** (Windows): a strip on the edge of the screen that maximized windows stop
    at, like the taskbar. On the right for a landscape screen, on top for a portrait one;
    right-click the strip, "This screen's strip", to put it on another edge or turn it off
    per screen. On a side it lists the chats; on top or at the bottom, one line of chips. It
    hides while a video or another app is full screen. On the Mac, the menu bar icon plays
    that role (macOS does not let an app reserve screen space).
- On the Mac, the list shows on every desktop and over full-screen apps (the Windows App
  included).
- **Hide the list** (right-click the list, or the tray icon menu): the list, or the docked
  strips, leave the screen until you pick "Show the list again" in the tray icon menu (the
  menu bar icon on the Mac), also after a restart. The icon, its count and the pop-ups carry
  on; pause those separately if you want quiet.

### Colours

- **It stands out from Claude.** The list uses the warm greys of Claude's dark theme, a step
  lighter than Claude's window, with a soft shadow, so it never melts into the Claude window
  behind it.
- **Easy to read with colour blindness.** Amber (needs you) and blue (to review) stay easy to
  tell apart with red-green colour blindness, and every state also has its own shape or
  words: a glowing dot, a ring, 📌, ⚠, and the header's words.
- **Four themes.** In Settings, "Colours": **Dark** (Claude's dark theme, the default),
  **Orange** (needs you in Claude's own orange; harder to tell apart with red-green colour
  blindness), **Light**, or **Midnight** (near black, more contrast). Each computer
  keeps its own choice.

### Projects

<img src="docs/projects.png" width="408" alt="The Projects tab, with made-up projects: chips for All, Contoso, Northwind, Website and Fabrikam with their counts, then one line per project with its counts and when it was last active">

Under the list's header, the **Projects** tab shows every chat of this computer from the last
7 days, by project.

- **A row of chips** on top: "All", then one per project, the newest first, with how many of
  its chats are for you in its dot's colour ("Contoso 1").
- **"All"** shows one line per project, with its counts (amber: needs you, blue: to review)
  and when it was last active. Click one, or its chip, to see its chats, one line each: its
  dot, its title, how long ago. Chats with nothing for you are grey. Click a chat to open it.
- **"Projects"** in the tray icon menu (the menu bar icon on the Mac) opens the list on that
  tab, even with nothing waiting.
- **A chat's project** is the git repository it runs in (a worktree counts as its
  repository); else the folder it works in, right under the folder it was started in (a chat
  started in `Clients` that edits files in `Clients/Contoso/` is in "Contoso"); else the
  project of the chat it came from; else the folder it was started in.

### The Desk

The list is for what you work on now; the Desk holds the rest. Click "▤ Desk · 2 pinned ·
3 gone quiet ▸" at the bottom of the list: the list grows to show them under your chats
(pinned first, then gone quiet, dimmed; up to 6, whatever fits above the taskbar). Click it
again to fold them; it stays as you left it. Its last line, "open the Desk window", and "Open
the Desk" in the tray icon menu (the menu bar icon on the Mac) open the whole Desk in a window
of its own. Three parts:

- **Pinned for later.** Right-click a chat, "Pin for later…": a note on what's next
  (optional) and when it comes back (tomorrow morning, Monday morning, in a week, a date
  of your choice, or no date). The chat and the chats under it leave the list, the count
  and the pop-ups, whatever they write. On its day (9:00) it comes back to the list with
  a 📌 and your note, counted and reminded like a chat that needs you, until you open it.
  A pin with no date stays on the Desk until you bring it back.
- **Gone quiet.** A chat that has waited on you for more than 3 days without a move
  (`quiet_after_days`) moves from the list to the Desk by itself; one with nothing for
  you (finished, a review you already read, work passed on) after 2 hours
  (`idle_quiet_after_h`). "To list" brings it back; "Pin" pins it; ✓ marks it done.
- **Done this week.** The chats you marked ✓, with an Undo each.

With one list across your computers, your other computers follow (pins, notes and dates
included; with `sync_titles: false` the titles and notes stay on the computer that wrote
them).

### Your computers and clients

- **Chats from this computer only, or from all your computers** (with "One list across your
  computers"): in Settings, "List the other computers' chats". Kept in `claude_buddy.json`
  as `list_remote`; the Mac starts with all, Windows with this computer.
- The top chat of each tree has a coloured bar on its left: the colour of the computer it
  runs on (named in the header). The chats under it have no bar, only their dot. The bar
  lights up only on a chat tree that has something for you; otherwise it is dim grey.
  **Click the computer's name in the header** to choose its colour (8 colours, or any
  other); your other computers use it too.
- **The client you are on** (when a time tracker shares it, see below): a line under the
  header, "Cloud PC: Contoso · 1h 25m today", one for your other computer ("Mac: Internal
  · 1 min ago"), and a client tag on each chat.

## How it works

The Claude desktop app keeps a small JSON file for each Code-tab chat. Claude Buddy reads
those files every 15 seconds, **read-only**. A chat is waiting when the app's own summary of
its latest turn says Claude is blocked on you or is ready for review.

- Windows: `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude-code-sessions`
  (Microsoft Store build) or `%APPDATA%\Claude\claude-code-sessions`.
- macOS: `~/Library/Application Support/Claude/claude-code-sessions`.

A click opens the chat with the app's own link, `claude://code/continue?session=<id>`.

These files are not a public interface of the Claude app. An update of the app can change
them, and Claude Buddy then misses chats until it is updated too. So it never mistakes that
for "nothing waiting": when it sees the change, the list shows a red line
("⚠ Claude's chat files changed: Claude Buddy can't read them"), even with nothing in it, and
so do the tray icon's tooltip and menu. You also get one pop-up. It looks for four signs:

- the chat files changed this week no longer read;
- 3 or more chats whose turn ended carry no end-of-turn status;
- a chat has a status it does not know (the name is in the line);
- the Claude app worked in 2 or more Code-tab chats in the last 2 hours (their transcripts
  say so) with no chat file it can find: the folder moved.

A sign counts once seen 3 polls in a row (the folder: two looks 10 minutes apart). It is gone
from the list at the next poll after a fix. With "One list across your computers", your
other computers show it too ("⚠ Cloud PC: ..."). Each start and end of a problem is noted in
`claude_buddy_update.log`. Run it with `--check` to see what it finds: its
"reading Claude's chats" line gives the counts behind these signs.

## Install on Windows

You need the Claude desktop app, [Git](https://git-scm.com/downloads), and Python 3.10 or
newer on the PATH ([python.org](https://www.python.org/downloads/), tick "Add to PATH").

In **PowerShell** (normal, not as administrator):

```powershell
git clone https://github.com/Brandon84-alt/claude-buddy.git
cd claude-buddy
powershell -ExecutionPolicy Bypass -File .\Install-ClaudeBuddy.ps1 -GitHub
```

If it stops on "PyQt5 missing", run the command it prints, then run it again.

`-GitHub` makes it update itself when a new version is released (see "Update to a new
version"); keep the `claude-buddy` folder where it is. Without Git: download this repository
(Code, Download ZIP), unzip it, and run the same installer command without `-GitHub` from
that folder; you then update by hand.

It copies the app to `%LOCALAPPDATA%\TimeTracker\claude_buddy\`, adds a "Claude Buddy"
shortcut to your Startup folder, starts it, and prints what it sees:

- `Claude app open: no`: it waits out of sight until you open Claude.
- `session folders:` empty: no Code-tab chat on this PC yet.
- `waiting: 0`: it works. Nothing waits on you, so there is nothing to show yet.

Its tray icon may hide behind the `^` of the taskbar. The list on the screen is the part to
watch: it appears in the top-right corner as soon as a chat waits on you.

Remove it: `powershell -ExecutionPolicy Bypass -File .\Install-ClaudeBuddy.ps1 -Uninstall`

## Install on macOS

You need the Claude desktop app and Python 3.9 or newer (`python3`). PyQt5 is installed into
Claude Buddy's own virtual environment, nothing system-wide.

```bash
git clone https://github.com/Brandon84-alt/claude-buddy.git ~/claude-buddy
bash ~/claude-buddy/install-claude-buddy-mac.sh --github
```

(macOS may ask once to let git use your GitHub sign-in: "Always Allow".) Without git:
download the ZIP, then `bash install-claude-buddy-mac.sh` from its folder, and update by hand.

It installs into `~/Library/Application Support/TimeTracker/claude_buddy/`, starts at every
login (LaunchAgent `local.claudebuddy`, started again if it ever crashes), and
prints what it sees. Errors go to
`~/Library/Application Support/TimeTracker/data/claude_buddy.log`.

On a Mac it also stays up while **Windows App** (or Microsoft Remote Desktop) is open, even
with the Claude app closed on the Mac: you are then working in the Cloud PC's Claude, and
its chats are in the list. `"awake_with_remote": false` turns that off.

Remove it: `bash install-claude-buddy-mac.sh --uninstall`

## Update to a new version

**Recommended: install from a git clone with `-GitHub` / `--github`, once** (as in the
install steps above). Each computer then updates itself: every 5 minutes it fetches the
repository's release tags (`v1.9.0`, ...) and takes the newest one when it is newer than what
it runs. A release tag is set only after that version's tests passed on Windows and macOS. It
reads the three files straight from git (the clone's working copy is never changed), takes
them only if they are valid Python and their `VERSION` is the tag's, keeps the previous files
in `previous`, and restarts. Nothing goes through OneDrive, so nothing macOS can refuse.

- Windows (PowerShell): `git clone https://github.com/Brandon84-alt/claude-buddy.git`, then
  from that folder `powershell -ExecutionPolicy Bypass -File .\Install-ClaudeBuddy.ps1 -GitHub`
  (add `-Sync` if you use "One list across your computers")
- macOS: `git clone https://github.com/Brandon84-alt/claude-buddy.git ~/claude-buddy && bash ~/claude-buddy/install-claude-buddy-mac.sh --github`
  (add `--sync` if you use it; macOS may ask once to let git use your GitHub sign-in:
  "Always Allow").

`--check` prints "auto-update from GitHub (...)": up to date, a newer release ready, or why
not (for example "GitHub not reached: ..." when git has no GitHub sign-in on that computer).
Releasing: push to `main`, wait for the tests to pass on both systems, then
`git tag vX.Y.Z && git push origin vX.Y.Z` (the tag's version must match `VERSION`).

**Without a clone:** get the new files, then run the installer again. It replaces
the app and restarts it. Your settings, list position and chats marked done stay.

- Windows: `git pull` (or download the ZIP again), then
  `powershell -ExecutionPolicy Bypass -File .\Install-ClaudeBuddy.ps1`, with `-Sync` if you
  use "One list across your computers".
- macOS: `git pull` (or the ZIP), then `bash install-claude-buddy-mac.sh`, with `--sync` if
  you use it.

`--check` prints the version on its first line. With "One list across your computers", it
also prints the version each of your other computers runs, so an outdated one shows up.

**Older way, through OneDrive (computers installed without `-GitHub`):** with "One list
across your computers", you update one computer and the others follow.
The newest version sits in one file of the shared OneDrive folder,
`claude-buddy-update.json`, next to the computers' status files: a computer with a newer
version puts it there, and every other one takes it within about 5 minutes (plus OneDrive's
sync). It only takes a version whose files are whole (checksums) and valid Python, keeps the
previous files in a `previous` folder next to the app, and restarts itself. Each update, and
each reason it could not update, is logged in `claude_buddy_update.log` in the data folder;
`--check` on your other computer shows that reason too. Turn it off with
`"auto_update": false`. (Before 1.4.1 the update sat in an `app` subfolder, which macOS
does not let the Mac's background buddy read; 1.4.1 removes that folder.)
The checksums catch a file that is still syncing, not a tampered one: this is why the
shared folder must be your own OneDrive, never a folder other people can write to.
On a Mac this way does not work: macOS refuses the background buddy that file
(`System Policy ... deny file-read-data` in `log show`), so use `--github` there.

## One list across your computers (optional)

Useful if you run Claude on two computers, for example a Mac and a Windows Cloud PC that
you use from that Mac. Each Claude Buddy writes its waiting chats to a small file in a
folder that both computers sync, and reads the other's.

- Turn it on on each computer: Windows `.\Install-ClaudeBuddy.ps1 -Sync`, Mac
  `bash install-claude-buddy-mac.sh --sync`. Both use the `Claude Buddy` folder of your
  **work OneDrive**.
- On the Mac, the list also shows the Cloud PC's chats, marked "Cloud PC". A click brings
  the Windows App to the front, where the Cloud PC's own list opens the chat.
- Windows lists only its own chats by default, because it cannot open a Mac chat.
- A chat marked done (✓) on one computer is hidden on the other one too, and a chat snoozed
  on one is snoozed on the other.
- Every chat shows the computer it runs on: a tag with its name and a coloured edge. Default
  colours: Cloud PC green, Mac violet, any other computer one picked from its name. A
  computer can choose its own (`"color": "#rrggbb"`); the others then use it too.
- New versions spread through this folder too (see "Update to a new version").
- A file older than 15 minutes is ignored: that computer is off or asleep.
- What the file holds: chat ids, status, times, whether this computer can read its Claude
  chats, and the **chat titles and one-line asks**.
  Set `"sync_titles": false` to share only the counts. **Never point it at a shared or team
  folder**: titles can name your clients. It is for your own computers only.

## The current client, from a time tracker

Claude Buddy does not track your work itself. When a time tracker writes
`current_client.json` in the data folder (Windows `%LOCALAPPDATA%\TimeTracker\data`, Mac
`~/Library/Application Support/TimeTracker/data`, or the path in `current_client_file`),
the list shows the client you are on, and each chat's client. The file, rewritten every few
seconds (older than 2 minutes means the tracker is not running):

```json
{
  "client": "Contoso",
  "app": "Code",
  "status": "active",
  "today_seconds": 5100,
  "updated_ms": 1793318400000,
  "chats": {"local_8e1c...": "Contoso"}
}
```

- `status`: `active`, `private` (an app in the tracker's excluded apps: write `client` and
  `app` as `null`), `away` or `paused`.
- `today_seconds`: this computer's tracked time on that client today.
- `chats`: the client of each Claude chat (its `local_...` id), from the tracker's own
  client rules, so the rules stay in one place.
- Never a window title. Only the client, the app name and the status leave the computer
  (in the shared status file); today's time and the chats map stay on it.

## The Claude time log, for a time tracker

So that a time tracker can count Claude work (and its client) without asking, Claude Buddy
writes what each chat did, from the transcripts, to:

`<the tracker's multi_pc_sync_path>/claude/<YYYY-MM-DD>_<computer>.jsonl`

Only when the tracker shares a folder (`multi_pc_sync_path` in a `config.json` in the data
folder, and the folder exists) or when `time_log_dir` is set; otherwise nothing is written. One file per computer per day, one
writer per file, lines only ever appended.

One JSON line per **stretch** of a chat's work. A stretch ends when the chat starts a new
turn, is stopped, or stays quiet 10 minutes with no tool call running. A long build or a
subagent keeps it going; a question card waiting for you ends it.

```json
{"v":1,"type":"run","id":"<cli>:<start ms>","computer":"CPC-...","chat":"local_8e1c...",
 "parent":"local_...","cli":"<transcript id>","start":"2026-10-30T14:02:11Z","end":"2026-10-30T14:31:40Z",
 "origin":"you","outcome":"ended","cwd":"C:\\...\\Clients","folders":["Contoso - Contoso Ltd"],
 "tickets":["TICKET-1042"],"tools":{"edit":3,"shell":5},"steps":42}
```

- `origin`: `you` (you typed it), `chat` (another chat started or wrote to it), `auto` (a
  background task's notice), `scheduled`, or `resumed` (you answered or approved after a pause).
- `outcome`: `ended`, `asked` (it waits on a question card), `stopped` (you stopped it) or
  `paused` (it went quiet).
- `folders`: the folder names under a `Clients\` folder its tool calls touched, plus any
  folder named in `time_log_folders`; `tickets`: the ticket numbers named, only when
  `time_log_tickets` holds your ticket system's pattern (none by default); `tools`: how many
  tool calls of each kind
  (`edit`, `read`, `shell`, `build`, `web`, `agents`, `wait`, `tool`, `think`).
- Times are UTC, from the transcript (not the poll). The day of the file is the local day the
  stretch began.

Also one line per stretch a chat was **on screen** while Claude was in front (15-second
precision, 30 seconds at least):
`{"v":1,"type":"focus","id":"...","computer":"...","chat":"local_...","start":"...","end":"..."}`.
These are **candidates, never billable on their own**: the buddy does not know whether you
are at the keyboard, and on a Cloud PC used through Windows App, Claude stays "in front"
inside the session while you work in another Mac app. A tracker should cut them to its own
active (not idle) periods, and Cloud PC lines to the periods the Mac had Windows App in front.

**Never** a chat title, an ask, a prompt, a command or a file's content. Scripts that drive
Claude (`entrypoint` `sdk-py`) are left out. How far each transcript was read is kept in
`claude_buddy_timelog.json` in the data folder: a restart, or a day with Claude Buddy closed,
picks up where it stopped. The first time, it goes back 7 days. It reads for at most 15 ms
per poll (and 4 MB), so the list never stutters and a catch-up spreads over several minutes,
and it looks only at the transcripts of chats active in the last 48 hours (or not read to the
end yet), never a folder listing. A transcript that fails three polls in a row is set aside
and noted once in `claude_buddy_update.log`. `time_log: false` turns it off.

## Settings (optional)

**The list's Settings tab** (the ⚙ next to Waiting and Projects, or "Settings…" in any
right-click menu) covers what most people change: colours, where the list sits, the reminders,
finished and working chats, Claude's questions, when a chat counts as stuck, when untouched
chats move to the Desk, the shared folder and what it shares, the phone address, and the time
log's folders and ticket pattern (with a box to try the pattern on a
ticket number; a pattern that doesn't read is never saved). Each change is written to
`claude_buddy.json` and used at once. "Open the settings file" opens the file itself. While
the tab is open, the list can take the keyboard (to type in its boxes) and stays out in "On the
edge" style; otherwise it never takes the keyboard from the window you work in.

Every setting, the rarer ones too, is in `claude_buddy.json` in the data folder (Windows
`%LOCALAPPDATA%\TimeTracker\data\`, macOS `~/Library/Application Support/TimeTracker/data/`).
After editing the file by hand, restart Claude Buddy:

```json
{
  "first_after_min": 5,
  "repeat_every_min": 20,
  "max_reminders": 4,
  "toast_max_age_h": 12,
  "list_max_age_days": 30,
  "quiet_after_days": 3,
  "idle_quiet_after_h": 2,
  "focus_limit": 6,
  "poll_s": 15,
  "include_review_ready": true,
  "include_finished": true,
  "finished_max_age_h": 24,
  "list_working": true,
  "panel": true,
  "panel_collapsed": false,
  "sync_dir": "",
  "sync_titles": true,
  "remind_remote": false,
  "list_remote": false,
  "only_with_claude": true,
  "awake_with_remote": false,
  "auto_update": true,
  "update_repo": "",
  "color": "",
  "panel_mode": "floating",
  "docked_opacity": 0.9,
  "dock_edges": {},
  "current_client_file": "",
  "time_log": true,
  "time_log_dir": "",
  "time_log_folders": "",
  "time_log_tickets": "",
  "show_questions": true,
  "stuck_after_min": 20,
  "phone_url": "",
  "phone_after_min": 10,
  "widget": false,
  "widget_titles": false,
  "widget_dir": ""
}
```

- `panel: false` hides the list (tray icon and pop-ups only).
- `panel_collapsed: true` starts it folded into one line.
- `list_max_age_days`: a chat waiting longer than this is dropped, also from the Desk's
  "Gone quiet" (a pinned chat stays on the Desk however old).
- `quiet_after_days`: a chat waiting this long, untouched, moves from the list to the Desk's
  "Gone quiet" (0: never). `idle_quiet_after_h`: the same, in hours, for a chat with
  nothing for you (default 2).
- `focus_limit`: more chat trees than this in the list and it suggests pinning the quietest
  one (0: no limit).
- `include_finished: false` hides the grey "finished, not opened yet" rows;
  `finished_max_age_h` is how long they stay.
- `list_working: false` shows a running chat only under a chat that waits on you (before
  1.17.0, the only way); by default every running chat has its "working" row.
- `sync_dir`: the shared folder of "One list across your computers" (empty means off).
  `%VARIABLES%` and `~` are expanded.
- `remind_remote` and `list_remote`: pop reminders for, and list, the other computers'
  chats. Both default to true on the Mac and false on Windows.
- `only_with_claude: false` keeps it on screen even while the Claude app is closed.
  `awake_with_remote` (default true on the Mac): also while Windows App is open.
- `auto_update: false` stops taking new versions (and passing them on through the sync folder).
- `update_repo`: a git clone of this repository (set by `-GitHub` / `--github`): new
  versions come from its newest release tag instead of the sync folder.
- `color`: this computer's tag colour, `"#rrggbb"` (empty: by its name).
- `panel_mode`: `floating` (the movable list), `edge` (tucked away behind a small tab on the
  side of the screen; `ghost`, the old see-through list, now means `edge`) or `docked`
  (Windows strip); the list's menu changes it too and remembers the choice.
  `docked_opacity`: the strip's (0.7 to 1).
- `dock_edges`: the strip's edge per screen, `{"\\\\.\\DISPLAY1": "right", "\\\\.\\DISPLAY2": "off"}`
  (`left`, `top`, `right`, `bottom`, `off`); the strip's menu sets it too. By default only
  the main screen gets one.
- If Claude Buddy is killed while docked, Windows can keep the strip's room empty; the next
  start gives it back.
- `current_client_file`: where the time tracker writes `current_client.json`, when not in the
  data folder.
- `time_log: false` stops the Claude time log; `time_log_dir` writes it somewhere else than
  the tracker's shared folder (see "The Claude time log").
- `time_log_folders`: folder names the time log also notes when a tool call goes through
  one, besides the folders under `Clients\`, separated by `;` (`"Team handbook; Admin"`).
- `time_log_tickets`: your ticket numbers' pattern, a regular expression whose whole match
  is the number (`"TICKET-\\d+"` in the JSON for `TICKET-1042`). Empty: no tickets in the log.
- `show_questions: false` shows the Claude app's one-line ask instead of Claude's question
  and its answers.
- `stuck_after_min`: a running chat with nothing new this long "looks stuck" (0: never).
- `phone_url`: where the phone message goes when you are away (a Teams workflow or an ntfy
  topic; empty: off). Keep it to yourself: anyone with it can post to you.
  `phone_after_min`: how long a chat waits, and how long every computer stays idle, first.
- `widget: true` keeps the iPhone widget's status file up to date (see "An iPhone widget");
  `widget_titles: true` adds the chat titles and questions; `widget_dir`: another folder
  than Scriptable's in iCloud Drive.

The colour theme, the list's place and its style are not in this file: the list's menus
set them, and each computer keeps its own.

Check what it sees at any time:

```powershell
python "$env:LOCALAPPDATA\TimeTracker\claude_buddy\claude_buddy_tray.py" --check
```

## Privacy

- It reads the Claude app's session files and never writes to them.
- It writes only its own small files in its data folder: settings; the list's place, style
  and colour theme, and how many chats usually wait for you (one number); chats marked done
  or snoozed (ids and times) and pinned for later (with your notes); a lock file; and a log of versions
  taken, of polls that failed (where in the code, never a title or a message) and of when it
  could not read Claude's chats (which sign, never a title).
- For the Projects tab, it reads the end of each recent chat's transcript (512 KB, then
  what is added) for the paths its tool calls name, and keeps only the names of the folders
  right under the folder the chat was started in, in memory. Chats in a git repository are
  not read: the repository is their project.
- To tell whether the Claude app moved its chat folder, it looks at which Code-tab chats
  have a transcript changed in the last 2 hours (their file names and the first lines of
  the ones with no chat file, at most every 10 minutes). It keeps none of it.
- The Claude time log (when a tracker shares a folder) holds ids, times, folder names
  under `Clients\` (and those of `time_log_folders`), ticket numbers (only with
  `time_log_tickets`) and tool kinds: never a title, an ask or a prompt.
- Chat titles and asks stay in memory. They are written only to the optional sync file, and
  a pinned chat's title next to its pin. Claude's questions and their answers are kept the
  same way as the titles (not in the sync file when `sync_titles` is off).
- The phone message (only when you set `phone_url`) goes to that address alone: chat titles
  and questions only to a Teams workflow, to any other address only how many chats wait. The
  shared file holds when each computer last had input (a time, nothing else), so the others
  know whether you are away.
- The iPhone widget's file (only with `widget`) goes through iCloud: the counts, the computer's
  name and waiting times; chat titles and questions only with `widget_titles`. Never an id
  or a folder.
- Careful during a screen share: the list and the pop-ups show your chat titles. Hide the
  list and pause reminders first (right-click the list).

## Limits

- Only chats in the Claude app's **Code** tab that run on this computer. Not Cowork, not
  Claude Code in a terminal, not claude.ai in a browser, and not chats that run in the cloud
  (started from the Claude phone app or claude.ai): they leave no file on this computer.
- It depends on the Claude app's session files, which can change with an app update. It
  tells you when that happens (see "How it works").

## Inside another app

`claude_buddy_qt.py` can also run on another Qt app's tray icon (`integrated=True`). While
that app reminds, a standalone Claude Buddy steps aside by itself, so you never get two
reminders.

## Development

This repository is the home of Claude Buddy. Windows and macOS run the same three files,
so a change is made once, here. Every push runs the tests on a Windows and a Mac machine
(GitHub Actions, "Actions" tab). Raise `VERSION` in `src/claude_buddy.py` for each change
people should install.

```text
src/claude_buddy.py        rules: reading sessions, reminders, list rows, done, sync (stdlib only)
src/claude_buddy_qt.py     Qt side: polling, pop-ups, menus, the on-screen list
src/claude_buddy_tray.py   the standalone app (tray or menu-bar icon), and --check
tests/                     unittest, Qt widgets offscreen
docs/                      the screenshots, made offscreen with made-up chats
```

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

Built by Brandon Lévis with Claude, October 2026.
