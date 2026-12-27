"""Minimalist OpenClaw / Clack-inspired terminal UI (zero external dependencies)."""

from __future__ import annotations

import getpass
import os
import sys
import threading
import time
from typing import Callable, Sequence

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows fallback
    termios = None
    tty = None

from cli.i18n import t


def _use_color() -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[36m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    GRAY = "\033[90m"
    WHITE = "\033[97m"


def paint(text: str, *codes: str) -> str:
    if not _use_color() or not codes:
        return text
    return "".join(codes) + text + C.RESET


def bar() -> str:
    return paint("│", C.GRAY)


def intro(title: str, subtitle: str = "") -> None:
    print()
    print(f"{paint('┌', C.GRAY)}  {paint(title, C.BOLD, C.CYAN)}")
    if subtitle:
        print(f"{bar()}  {paint(subtitle, C.DIM)}")
    print(bar())


def outro(message: str) -> None:
    print(bar())
    print(f"{paint('└', C.GRAY)}  {paint(message, C.BOLD, C.GREEN)}")
    print()


def step_header(title: str) -> None:
    print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")


def info(message: str) -> None:
    print(f"{bar()}  {message}")


def dim(message: str) -> None:
    print(f"{bar()}  {paint(message, C.DIM)}")


def ok(message: str) -> None:
    print(f"{bar()}  {paint('✓', C.GREEN, C.BOLD)} {message}")


def warn(message: str) -> None:
    print(f"{bar()}  {paint('!', C.YELLOW, C.BOLD)} {paint(message, C.YELLOW)}")


def err(message: str) -> None:
    print(f"{bar()}  {paint('✗', C.RED, C.BOLD)} {paint(message, C.RED)}", file=sys.stderr)


def note_box(title: str, lines: Sequence[str]) -> None:
    clean = list(lines)
    width = max([len(title) + 4, *(len(line) for line in clean), 48])
    top = f"╭─ {title} " + "─" * max(1, width - len(title) - 3) + "╮"
    bot = "╰" + "─" * (len(top) - 2) + "╯"
    print(f"{bar()}  {paint(top, C.GRAY)}")
    for line in clean:
        pad = max(0, len(top) - 4 - len(line))
        print(f"{bar()}  {paint('│', C.GRAY)} {line}{' ' * pad} {paint('│', C.GRAY)}")
    print(f"{bar()}  {paint(bot, C.GRAY)}")


def _read_key() -> str:
    if termios is None or tty is None or not sys.stdin.isatty():
        return "ENTER"
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == " ":
            return "SPACE"
        if ch in ("q", "Q"):
            return "QUIT"
        if ch == "\x1b":
            seq = sys.stdin.read(2)
            if seq == "[A":
                return "UP"
            if seq == "[B":
                return "DOWN"
            return "ESC"
        if ch == "k":
            return "UP"
        if ch == "j":
            return "DOWN"
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and termios is not None and tty is not None


def select(
    title: str,
    options: Sequence[tuple[str, str]],
    default: int = 0,
    allow_cancel: bool = False,
) -> str | None:
    """Interactive arrow-key menu. options = [(value, label), ...]."""
    if not options:
        return None
    idx = max(0, min(default, len(options) - 1))

    if not _interactive_tty():
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")
        for i, (_, label) in enumerate(options, 1):
            mark = "*" if i - 1 == idx else " "
            print(f"{bar()}  {mark} {i}) {label}")
        while True:
            raw = input(f"{bar()}  [{idx + 1}]: ").strip()
            if not raw:
                return options[idx][0]
            if allow_cancel and raw.lower() in ("q", "0"):
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return options[int(raw) - 1][0]
            warn(t("invalid_choice"))

    total_lines = len(options) + 2  # header + options + hint

    def render(first: bool = False) -> None:
        if not first:
            sys.stdout.write(f"\033[{total_lines}A")
        sys.stdout.write(f"\r\033[2K{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}\n")
        for i, (_, label) in enumerate(options):
            if i == idx:
                line = f"{bar()}  {paint('❯', C.CYAN, C.BOLD)} {paint(label, C.BOLD, C.WHITE)}"
            else:
                line = f"{bar()}    {paint(label, C.DIM)}"
            sys.stdout.write(f"\r\033[2K{line}\n")
        sys.stdout.write(f"\r\033[2K{bar()}  {paint(t('nav_hint'), C.GRAY)}\n")
        sys.stdout.flush()

    sys.stdout.write("\033[?25l")
    try:
        render(first=True)
        while True:
            key = _read_key()
            if key == "UP":
                idx = (idx - 1) % len(options)
                render()
            elif key == "DOWN":
                idx = (idx + 1) % len(options)
                render()
            elif key == "ENTER":
                sys.stdout.write(f"\033[{total_lines}A")
                for _ in range(total_lines):
                    sys.stdout.write("\r\033[2K\n")
                sys.stdout.write(f"\033[{total_lines}A")
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(options[idx][1], C.DIM)}\n")
                sys.stdout.flush()
                return options[idx][0]
            elif key in ("QUIT", "ESC") and allow_cancel:
                sys.stdout.write(f"\033[{total_lines}A")
                for _ in range(total_lines):
                    sys.stdout.write("\r\033[2K\n")
                sys.stdout.write(f"\033[{total_lines}A")
                sys.stdout.flush()
                return None
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def multiselect(
    title: str,
    options: Sequence[tuple[str, str]],
    selected: Sequence[str] = (),
) -> list[str]:
    """Interactive checkbox list (Space to toggle, Enter to confirm)."""
    chosen = set(selected)
    idx = 0

    if not _interactive_tty():
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")
        for i, (val, label) in enumerate(options, 1):
            mark = "x" if val in chosen else " "
            print(f"{bar()}  [{mark}] {i}) {label}")
        default_nums = ",".join(str(i) for i, (v, _) in enumerate(options, 1) if v in chosen)
        raw = input(f"{bar()}  Numbers comma-separated [{default_nums}]: ").strip()
        if not raw:
            return [v for v, _ in options if v in chosen]
        if raw.lower() == "none":
            return []
        picked = set()
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= len(options):
                picked.add(options[int(part) - 1][0])
        return [v for v, _ in options if v in picked]

    total_lines = len(options) + 2

    def render(first: bool = False) -> None:
        if not first:
            sys.stdout.write(f"\033[{total_lines}A")
        sys.stdout.write(f"\r\033[2K{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}\n")
        for i, (val, label) in enumerate(options):
            dot = paint("●", C.GREEN) if val in chosen else paint("○", C.GRAY)
            if i == idx:
                line = f"{bar()}  {paint('❯', C.CYAN)} {dot} {paint(label, C.BOLD, C.WHITE)}"
            else:
                line = f"{bar()}    {dot} {paint(label, C.DIM)}"
            sys.stdout.write(f"\r\033[2K{line}\n")
        sys.stdout.write(f"\r\033[2K{bar()}  {paint(t('multi_hint'), C.GRAY)}\n")
        sys.stdout.flush()

    sys.stdout.write("\033[?25l")
    try:
        render(first=True)
        while True:
            key = _read_key()
            if key == "UP":
                idx = (idx - 1) % len(options)
                render()
            elif key == "DOWN":
                idx = (idx + 1) % len(options)
                render()
            elif key == "SPACE":
                val = options[idx][0]
                if val in chosen:
                    chosen.remove(val)
                else:
                    chosen.add(val)
                render()
            elif key == "ENTER":
                ordered = [v for v, _ in options if v in chosen]
                summary = ", ".join(ordered) if ordered else "—"
                sys.stdout.write(f"\033[{total_lines}A")
                for _ in range(total_lines):
                    sys.stdout.write("\r\033[2K\n")
                sys.stdout.write(f"\033[{total_lines}A")
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(summary, C.DIM)}\n")
                sys.stdout.flush()
                return ordered
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def confirm(title: str, default: bool = True) -> bool:
    opts = [("yes", t("yes")), ("no", t("no"))]
    res = select(title, opts, default=0 if default else 1)
    return res == "yes"


def prompt_text(
    title: str,
    default: str = "",
    secret: bool = False,
    validator: Callable[[str], str | None] | None = None,
) -> str:
    while True:
        suffix = f" [{default}]" if default and not secret else ""
        label = f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}{paint(suffix, C.DIM)}"
        print(label)
        if secret:
            val = getpass.getpass(f"{bar()}  > ").strip()
        else:
            val = input(f"{bar()}  > ").strip()
        if not val and default:
            val = default
        if validator is not None:
            error_msg = validator(val)
            if error_msg:
                warn(error_msg)
                continue
        return val


def pause() -> None:
    print(bar())
    try:
        input(f"{bar()}  {paint(t('press_enter'), C.DIM)}")
    except EOFError:
        pass


class Spinner:
    """Clean single-line spinner that settles into ✓ or ✗."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label: str) -> None:
        self.label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tty = sys.stdout.isatty()

    def __enter__(self) -> "Spinner":
        if self._tty:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        else:
            info(f"... {self.label}")
        return self

    def _spin(self) -> None:
        i = 0
        while not self._stop.is_set():
            frame = paint(self.FRAMES[i % len(self.FRAMES)], C.CYAN)
            sys.stdout.write(f"\r\033[2K{bar()}  {frame} {self.label}")
            sys.stdout.flush()
            i += 1
            self._stop.wait(0.08)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._tty:
            sys.stdout.write("\r\033[2K")
        if exc_type is None:
            ok(self.label)
        else:
            err(self.label)
