"""Local headless client settings. Run within an SSH or Linux terminal."""

import curses

# The services first, in the order of the graphical client's sidebar. A client
# is shown those it has.
OPTIONS = (
    (
        "folders",
        "Folders",
        "Connect shared folders and share folders of this PC. What was connected is remembered.",
    ),
    (
        "commands",
        "Allow agent commands",
        "Anyone on the shared cloud desktop can run commands as your Linux user.",
    ),
    ("timeout", "Command time limit", "Use 0 for no limit, or 1 to 86400 seconds."),
    (
        "terminal",
        "Remote terminal",
        "Authorized dashboard users can control a shell as your Linux user.",
    ),
    (
        "terminal_sudo",
        "Allow sudo in terminal",
        "Use this account's Linux privilege policy in the terminal. Agent commands stay restricted. Local setting only.",
    ),
    (
        "desktop",
        "Remote desktop",
        "Share this Linux desktop with authorized dashboard users.",
    ),
    (
        "tunnels",
        "Port tunnels",
        "Let other computers reach the ports you publish here. Choose them with allmachine tunnels or in the client.",
    ),
    (
        "metrics",
        "Report resource usage",
        "Include CPU, memory, disk and operating system details. The machine shows as online either way.",
    ),
    (
        "autostart",
        "Automatic startup",
        "Start the user service at boot and keep it running after you log out.",
    ),
    (
        "remote_config",
        "Remote configuration",
        "Admins can enable any service later, including a shell and arbitrary commands.",
    ),
    (
        "remote_updates",
        "Remote updates",
        "Admins can install client updates from your configured server.",
    ),
    ("save", "Save changes", "Apply these settings to this machine."),
    ("cancel", "Cancel", "Keep the existing settings."),
)


def menu(screen, machine, values):
    options = tuple(item for item in OPTIONS if item[0] in values or item[0] in ("save", "cancel"))
    curses.curs_set(0)
    screen.keypad(True)
    pos = 0
    values = dict(values)
    while True:
        height, width = screen.getmaxyx()
        screen.erase()

        def line(y, x, s, style=0, height=height, width=width):
            if 0 <= y < height and 0 <= x < width - 1:
                screen.addnstr(y, x, s, max(0, width - x - 1), style)

        if height < 10 or width < 36:
            line(0, 0, "Enlarge terminal or press Esc.")
            if screen.getch() == 27:
                return None
            continue
        line(
            0,
            1,
            "ALLMACHINE   /   " + (machine.get("name") or machine["machine"]),
            curses.A_BOLD,
        )
        line(1, 1, machine["server"])
        rows = height - 7
        first = max(0, min(pos - rows + 1, len(options) - rows))
        for index, (key, name, _) in enumerate(options[first : first + rows], first):
            value = values.get(key)
            state = (
                (str(value) + " s" if value else "No limit")
                if key == "timeout"
                else ("[x]" if value else "[ ]")
                if key in values
                else ""
            )
            line(
                3 + index - first,
                1,
                (" > " if pos == index else "   ")
                + name.ljust(min(25, width - 14))
                + " "
                + state,
                curses.A_REVERSE if index == pos else 0,
            )
        key, name, tip = options[pos]
        import textwrap

        for i, s in enumerate(textwrap.wrap(tip, width - 3)[:2]):
            line(height - 4 + i, 1, s)
        line(
            height - 1,
            1,
            "Up/Down  Space/Enter edit  S save  Esc cancel",
            curses.A_BOLD,
        )
        k = screen.getch()
        if k in (27, ord("q")):
            return None
        if k in (curses.KEY_UP, ord("k")):
            pos = (pos - 1) % len(options)
        elif k in (curses.KEY_DOWN, ord("j"), 9):
            pos = (pos + 1) % len(options)
        elif k in (ord("s"), ord("S")):
            return values
        elif k in (10, 13, 32, curses.KEY_ENTER, curses.KEY_LEFT, curses.KEY_RIGHT):
            if key == "cancel":
                return None
            if key == "save":
                return values
            if key == "timeout":
                digits = ""
                while True:
                    line(
                        height - 2, 1, ("Seconds (0-86400): " + digits).ljust(width - 2)
                    )
                    n = screen.getch()
                    if n == 27:
                        break
                    if n in (10, 13, curses.KEY_ENTER):
                        if digits and int(digits) <= 86400:
                            values[key] = int(digits)
                            break
                        curses.beep()
                    elif n in (curses.KEY_BACKSPACE, 127, 8):
                        digits = digits[:-1]
                    elif 48 <= n <= 57 and len(digits) < 5:
                        digits += chr(n)
                continue
            values[key] = not values[key]


def edit(machine, values):
    return curses.wrapper(menu, machine, values)
