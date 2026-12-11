#!/usr/bin/env python3
"""
term-launcher: a launcher for the Linux terminal (no desktop needed).
Runs Java apps (.jar), shell commands and web links. Python 3 standard library only.

  launcher.py              open the menu
  launcher.py list         show saved apps
  launcher.py run NAME     run an app by name
  launcher.py add          add an app
  launcher.py import FILE  add apps from a file exported by the web launcher

Apps are saved in ~/.config/term-launcher/apps.json
"""
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

try:
    import readline
except ImportError:
    readline = None
try:
    import curses
except ImportError:
    curses = None

CONF_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "term-launcher")
CONF = os.path.join(CONF_DIR, "apps.json")
TYPES = ("java", "cmd", "web")


# ---------- storage ----------
def load():
    try:
        with open(CONF) as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("apps"), list):
            d.setdefault("java", "")
            return d
    except (OSError, ValueError):
        pass
    return {"java": "", "apps": []}


def save(d):
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, CONF)


# ---------- prompts (used outside the menu) ----------
def _complete(text, state):
    out = []
    for p in glob.glob(os.path.expanduser(text) + "*"):
        out.append(p + "/" if os.path.isdir(p) else p)
    out.sort()
    return out[state] if state < len(out) else None


def ask(label, default="", paths=False):
    if readline:
        readline.set_completer_delims(" \t\n")
        readline.parse_and_bind("tab: complete")
        readline.set_completer(_complete if paths else None)
        readline.set_startup_hook(lambda: readline.insert_text(default))
        suffix = ""
    else:
        suffix = " [%s]" % default if default else ""
    try:
        v = input(label + suffix + ": ").strip()
    except EOFError:
        v = default
    finally:
        if readline:
            readline.set_startup_hook()
    return v if (readline or v) else default


def form(app=None):
    app = dict(app or {})
    print("\n(Tab completes file paths. Leave optional fields empty.)")
    t = ask("Type (java / cmd / web)", app.get("type", "java")).lower()
    if t not in TYPES:
        print("Type must be java, cmd or web.")
        return None
    name = ask("Name", app.get("name", ""))
    label = {"java": "Path to the .jar file", "cmd": "Command", "web": "Web address"}[t]
    target = ask(label, app.get("target", ""), paths=(t == "java"))
    if not name or not target:
        print("Name and target are both required.")
        return None
    new = {"name": name, "type": t, "target": target, "jvm": "", "args": "", "cwd": ""}
    if t == "java":
        new["jvm"] = ask("Java options, e.g. -Xmx512m (optional)", app.get("jvm", ""))
        new["args"] = ask("Arguments for the app (optional)", app.get("args", ""))
    if t != "web":
        new["cwd"] = ask("Start in folder (optional)", app.get("cwd", ""), paths=True)
    return new


def pause():
    try:
        input("\nPress Enter to go back...")
    except EOFError:
        pass


# ---------- running apps ----------
def find_java(d):
    if d.get("java"):
        return os.path.expanduser(d["java"])
    jh = os.environ.get("JAVA_HOME")
    if jh and os.access(os.path.join(jh, "bin", "java"), os.X_OK):
        return os.path.join(jh, "bin", "java")
    return shutil.which("java")


def build(app, d):
    """Return (argv, working_dir) for a java or cmd app."""
    t = app.get("type", "cmd")
    tgt = app.get("target", "")
    cwd = os.path.expanduser(app.get("cwd", "")) or None
    if t == "java":
        j = find_java(d)
        if not j:
            raise RuntimeError("Java was not found. Install it (for example: sudo apt install default-jre-headless) "
                               "or press s in the menu to set the path to java.")
        jar = os.path.expanduser(tgt)
        cmd = [j] + shlex.split(app.get("jvm", ""))
        if jar.endswith(".jar"):
            check = jar if (os.path.isabs(jar) or not cwd) else os.path.join(cwd, jar)
            if not os.path.isfile(check):
                raise RuntimeError("Jar file not found: " + check)
            cmd += ["-jar", jar]
        else:
            cmd += [tgt]  # a main class name; put -cp in the Java options
        cmd += shlex.split(app.get("args", ""))
    else:
        cmd = shlex.split(tgt)
        if not cmd:
            raise RuntimeError("The command is empty.")
    return cmd, cwd


def run_app(app, d):
    if app.get("type") == "web":
        url = app.get("target", "")
        if not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
            url = "https://" + url
        for opener in ("xdg-open", "w3m", "lynx", "links"):
            if shutil.which(opener):
                return subprocess.call([opener, url])
        print("No browser found. Address: " + url)
        return 0
    try:
        cmd, cwd = build(app, d)
        if cwd and not os.path.isdir(cwd):
            raise RuntimeError("Folder not found: " + cwd)
    except (RuntimeError, ValueError) as e:
        print("Error: %s" % e)
        return 1
    print("$ " + " ".join(shlex.quote(c) for c in cmd))
    try:
        return subprocess.call(cmd, cwd=cwd)
    except FileNotFoundError:
        print("Command not found: " + cmd[0])
        return 127
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


def run_and_wait(app, d):
    code = run_app(app, d)
    print("\n[finished, exit code %s]" % code)
    pause()


def settings(d):
    print("\nJava location. Empty = use JAVA_HOME or whatever 'java' is on your PATH.")
    print("Currently found: %s" % (find_java(d) or "nothing"))
    d["java"] = ask("Path to the java program", d.get("java", ""), paths=True)
    save(d)


# ---------- full-screen menu ----------
def put(s, y, x, text, attr, w):
    try:
        s.addnstr(y, x, text, max(0, w - x - 1), attr)
    except curses.error:
        pass


def tui(stdscr, d):
    curses.curs_set(0)
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(2, curses.COLOR_CYAN, -1)
    sel, top, filt, msg = 0, 0, "", ""

    def leave(fn):
        curses.def_prog_mode()
        curses.endwin()
        try:
            fn()
        finally:
            curses.reset_prog_mode()
            curses.curs_set(0)
            stdscr.clear()

    while True:
        view = [i for i, a in enumerate(d["apps"]) if filt.lower() in a.get("name", "").lower()]
        sel = max(0, min(sel, len(view) - 1))
        h, w = stdscr.getmaxyx()
        rows = max(1, h - 4)
        if sel < top:
            top = sel
        if sel >= top + rows:
            top = sel - rows + 1
        stdscr.erase()
        put(stdscr, 0, 0, " Launcher" + ("    filter: " + filt if filt else ""),
            curses.A_BOLD | curses.color_pair(2), w)
        if not view:
            put(stdscr, 2, 2, "No apps here yet. Press a to add one." if not filt else "No match.", 0, w)
        for r, pos in enumerate(range(top, min(len(view), top + rows))):
            a = d["apps"][view[pos]]
            num = str(pos + 1) if pos < 9 else " "
            line = " %s  %-24.24s %-4s %s" % (num, a.get("name", ""), a.get("type", ""), a.get("target", ""))
            put(stdscr, 2 + r, 0, line.ljust(w - 1), curses.color_pair(1) if pos == sel else 0, w)
        put(stdscr, h - 2, 0, msg, curses.A_BOLD, w)
        put(stdscr, h - 1, 0, " Enter run  a add  e edit  d delete  J/K move  / search  s java  q quit", curses.color_pair(2), w)
        msg = ""
        k = stdscr.getch()
        cur = d["apps"][view[sel]] if view else None

        if k == ord("q"):
            return
        elif k == 27:
            filt = ""
        elif k in (curses.KEY_UP, ord("k")):
            sel -= 1
        elif k in (curses.KEY_DOWN, ord("j")):
            sel += 1
        elif k == curses.KEY_HOME:
            sel = 0
        elif k == curses.KEY_END:
            sel = len(view) - 1
        elif k in (10, 13, curses.KEY_ENTER, ord("l")) and cur:
            leave(lambda: run_and_wait(cur, d))
        elif ord("1") <= k <= ord("9") and k - ord("1") < len(view):
            sel = k - ord("1")
            target = d["apps"][view[sel]]
            leave(lambda: run_and_wait(target, d))
        elif k == ord("a"):
            def add():
                n = form()
                if n:
                    d["apps"].append(n)
                    save(d)
            leave(add)
        elif k == ord("e") and cur:
            def edit():
                n = form(cur)
                if n:
                    cur.clear()
                    cur.update(n)
                    save(d)
            leave(edit)
        elif k == ord("d") and cur:
            put(stdscr, h - 2, 0, ("Delete '%s'? y/N" % cur.get("name", "")).ljust(w - 1), curses.A_REVERSE, w)
            if stdscr.getch() in (ord("y"), ord("Y")):
                d["apps"].remove(cur)
                save(d)
                msg = "Deleted."
        elif k in (ord("K"), ord("J")) and cur and not filt:
            i = view[sel]
            j = i - 1 if k == ord("K") else i + 1
            if 0 <= j < len(d["apps"]):
                d["apps"][i], d["apps"][j] = d["apps"][j], d["apps"][i]
                sel = j
                save(d)
        elif k == ord("/"):
            stdscr.move(h - 1, 0)
            stdscr.clrtoeol()
            put(stdscr, h - 1, 0, "search: ", 0, w)
            curses.echo()
            curses.curs_set(1)
            try:
                filt = stdscr.getstr(h - 1, 8, 40).decode("utf-8", "ignore").strip()
            finally:
                curses.noecho()
                curses.curs_set(0)
            sel = top = 0
        elif k == ord("s"):
            leave(lambda: settings(d))


# ---------- plain numbered menu (no curses / not a terminal) ----------
def plain(d):
    while True:
        print()
        if not d["apps"]:
            print("(no apps yet)")
        for i, a in enumerate(d["apps"], 1):
            print("%2d) %-24s %-4s %s" % (i, a.get("name", ""), a.get("type", ""), a.get("target", "")))
        try:
            c = input("\nnumber = run, a = add, e N = edit, d N = delete, s = java path, q = quit > ").strip()
        except EOFError:
            return
        if c == "q":
            return
        if c == "a":
            n = form()
            if n:
                d["apps"].append(n)
                save(d)
        elif c == "s":
            settings(d)
        elif c.isdigit() and 1 <= int(c) <= len(d["apps"]):
            run_and_wait(d["apps"][int(c) - 1], d)
        elif re.match(r"^[ed] \d+$", c) and 1 <= int(c[2:]) <= len(d["apps"]):
            i = int(c[2:]) - 1
            if c[0] == "d":
                d["apps"].pop(i)
                save(d)
            else:
                n = form(d["apps"][i])
                if n:
                    d["apps"][i] = n
                    save(d)


# ---------- command line ----------
def do_import(path, d):
    with open(path) as f:
        data = json.load(f)
    have = {(a.get("name"), a.get("target")) for a in d["apps"]}
    added = 0
    for a in data.get("apps", []):
        t = a.get("type") or "web"
        tgt = a.get("target") or a.get("url", "")
        if not a.get("name") or not tgt or t not in TYPES or (a["name"], tgt) in have:
            continue
        d["apps"].append({"name": a["name"], "type": t, "target": tgt, "jvm": a.get("jvm", ""),
                          "args": a.get("args", ""), "cwd": a.get("cwd", "")})
        added += 1
    save(d)
    print("Added %d app(s)." % added)


def main(argv):
    d = load()
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
    elif cmd == "list":
        for a in d["apps"]:
            print("%-24s %-4s %s" % (a.get("name", ""), a.get("type", ""), a.get("target", "")))
    elif cmd == "run" and len(argv) > 2:
        q = " ".join(argv[2:]).lower()
        hits = [a for a in d["apps"] if a.get("name", "").lower() == q] or \
               [a for a in d["apps"] if q in a.get("name", "").lower()]
        if not hits:
            print("No app matches '%s'." % q)
            return 1
        return run_app(hits[0], d)
    elif cmd == "add":
        n = form()
        if n:
            d["apps"].append(n)
            save(d)
            print("Saved.")
    elif cmd == "import" and len(argv) > 2:
        try:
            do_import(argv[2], d)
        except (OSError, ValueError, AttributeError) as e:
            print("Could not import: %s" % e)
            return 1
    elif cmd == "":
        if curses and sys.stdin.isatty() and sys.stdout.isatty():
            os.environ.setdefault("ESCDELAY", "25")
            curses.wrapper(tui, d)
        else:
            plain(d)
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv) or 0)
    except KeyboardInterrupt:
        sys.exit(130)
