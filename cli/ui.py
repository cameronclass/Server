"""Polished OpenClaw / Clack-inspired terminal UI (pure Python 3 stdlib)."""

from __future__ import annotations

import getpass
import os
import re
import shutil
import sys
import textwrap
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

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _use_color() -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


def _visible_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def _term_width() -> int:
    try:
        return max(56, shutil.get_terminal_size((84, 24)).columns)
    except Exception:
        return 84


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
    BG_CYAN = "\033[46m\033[30m"


def paint(text: str, *codes: str) -> str:
    if not _use_color() or not codes:
        return text
    return "".join(codes) + text + C.RESET


def badge(text: str) -> str:
    if not _use_color():
        return f"[{text}]"
    return f"{C.BG_CYAN}{C.BOLD} {text} {C.RESET}"


def bar() -> str:
    return paint("│", C.GRAY)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("SERVERUP_NO_CLEAR") != "1":
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def intro(title: str, subtitle: str = "", *, clear: bool = False) -> None:
    if clear:
        clear_screen()
    else:
        print()
    print(f"{paint('┌', C.GRAY)}  {badge(title)}")
    if subtitle:
        print(f"{bar()}  {paint(subtitle, C.DIM)}")
    print(bar())


def outro(message: str) -> None:
    print(bar())
    print(f"{paint('└', C.GRAY)}  {paint(message, C.BOLD, C.GREEN)}")
    print()


def progress_trail(steps: Sequence[str], current_idx: int) -> None:
    """Render a compact step progress trail: ● SSH ── ● Type ── ○ Domain ── ○ Deploy."""
    parts: list[str] = []
    for i, label in enumerate(steps):
        if i < current_idx:
            parts.append(f"{paint('●', C.GREEN)} {paint(label, C.DIM)}")
        elif i == current_idx:
            parts.append(f"{paint('◆', C.CYAN, C.BOLD)} {paint(label, C.BOLD, C.WHITE)}")
        else:
            parts.append(f"{paint('○', C.GRAY)} {paint(label, C.GRAY)}")
    sep = paint(" ── ", C.GRAY)
    print(f"{bar()}  {sep.join(parts)}")
    print(bar())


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


def _render_box(title: str, lines: Sequence[str], border_color: str, title_color: str, stream=None) -> None:
    out = stream or sys.stdout
    max_inner = max(44, min(_term_width() - 8, 86))
    wrapped: list[str] = []
    for raw in lines:
        if raw == "":
            wrapped.append("")
            continue
        if _visible_len(raw) <= max_inner or "\x1b[" in raw:
            wrapped.append(raw)
        else:
            leading = len(raw) - len(raw.lstrip(" "))
            prefix = " " * leading
            for chunk in textwrap.wrap(raw.strip(), width=max(20, max_inner - leading), break_long_words=False, break_on_hyphens=False):
                wrapped.append(prefix + chunk)

    inner_w = max([_visible_len(title) + 2, *(_visible_len(l) for l in wrapped), 42])
    top_dash = max(1, inner_w - _visible_len(title) - 1)
    top = f"{paint('╭─ ', border_color)}{paint(title, C.BOLD, title_color)}{paint(' ' + '─' * top_dash + '╮', border_color)}"
    bot = paint("╰" + "─" * (inner_w + 2) + "╯", border_color)

    print(f"{bar()}  {top}", file=out)
    for line in wrapped:
        pad = max(0, inner_w - _visible_len(line))
        print(f"{bar()}  {paint('│', border_color)} {line}{' ' * pad} {paint('│', border_color)}", file=out)
    print(f"{bar()}  {bot}", file=out)


def note_box(title: str, lines: Sequence[str]) -> None:
    _render_box(title, lines, C.GRAY, C.CYAN, stream=sys.stdout)


def error_box(title: str, detail: str) -> None:
    raw_lines = [l.rstrip() for l in detail.strip().splitlines() if l.strip()]
    tail = raw_lines[-12:] if len(raw_lines) > 12 else (raw_lines or [title])
    _render_box(title, tail, C.RED, C.RED, stream=sys.stderr)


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
            if seq == "[C":
                return "RIGHT"
            if seq == "[D":
                return "LEFT"
            return "ESC"
        if ch == "k":
            return "UP"
        if ch == "j":
            return "DOWN"
        if ch == "h":
            return "LEFT"
        if ch == "l":
            return "RIGHT"
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and termios is not None and tty is not None


def _unpack_option(opt: tuple) -> tuple[str, str, str]:
    if len(opt) >= 3:
        return str(opt[0]), str(opt[1]), str(opt[2])
    return str(opt[0]), str(opt[1]), ""


def select(
    title: str,
    options: Sequence[tuple],
    default: int = 0,
    allow_cancel: bool = False,
) -> str | None:
    """Interactive arrow-key menu. options = [(value, label)] or [(value, label, hint)]."""
    if not options:
        return None
    items = [_unpack_option(o) for o in options]
    idx = max(0, min(default, len(items) - 1))

    if not _interactive_tty():
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")
        for i, (_, label, hint) in enumerate(items, 1):
            mark = "*" if i - 1 == idx else " "
            suffix = f" — {hint}" if hint else ""
            print(f"{bar()}  {mark} {i}) {label}{suffix}")
        while True:
            raw = input(f"{bar()}  [{idx + 1}]: ").strip()
            if not raw:
                return items[idx][0]
            if allow_cancel and raw.lower() in ("q", "0"):
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(items):
                return items[int(raw) - 1][0]
            warn(t("invalid_choice"))

    rendered_lines = 0

    def render(first: bool = False) -> None:
        nonlocal rendered_lines
        if not first and rendered_lines > 0:
            sys.stdout.write(f"\033[{rendered_lines}A")
        out_lines = [f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}"]
        for i, (_, label, hint) in enumerate(items):
            num = paint(f"{i + 1}.", C.GRAY) if len(items) <= 9 else ""
            prefix = f"{num} " if num else ""
            if i == idx:
                out_lines.append(f"{bar()}  {paint('❯', C.CYAN, C.BOLD)} {prefix}{paint(label, C.BOLD, C.WHITE)}")
                if hint:
                    out_lines.append(f"{bar()}      {paint(hint, C.DIM)}")
            else:
                out_lines.append(f"{bar()}    {prefix}{paint(label, C.DIM)}")
                if hint:
                    out_lines.append(f"{bar()}      {paint(hint, C.GRAY)}")
        out_lines.append(f"{bar()}  {paint(t('nav_hint'), C.GRAY)}")

        prev = rendered_lines
        rendered_lines = len(out_lines)
        for line in out_lines:
            sys.stdout.write(f"\r\033[2K{line}\n")
        for _ in range(max(0, prev - rendered_lines)):
            sys.stdout.write("\r\033[2K\n")
        if prev > rendered_lines:
            sys.stdout.write(f"\033[{prev - rendered_lines}A")
        sys.stdout.flush()

    def clear_rendered() -> None:
        if rendered_lines > 0:
            sys.stdout.write(f"\033[{rendered_lines}A")
            for _ in range(rendered_lines):
                sys.stdout.write("\r\033[2K\n")
            sys.stdout.write(f"\033[{rendered_lines}A")

    sys.stdout.write("\033[?25l")
    try:
        render(first=True)
        while True:
            key = _read_key()
            if key == "UP":
                idx = (idx - 1) % len(items)
                render()
            elif key == "DOWN":
                idx = (idx + 1) % len(items)
                render()
            elif key.isdigit() and 1 <= int(key) <= min(9, len(items)):
                idx = int(key) - 1
                render()
            elif key == "ENTER":
                clear_rendered()
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(items[idx][1], C.DIM)}\n")
                sys.stdout.flush()
                return items[idx][0]
            elif key in ("QUIT", "ESC") and allow_cancel:
                clear_rendered()
                sys.stdout.flush()
                return None
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def multiselect(
    title: str,
    options: Sequence[tuple],
    selected: Sequence[str] = (),
) -> list[str]:
    """Interactive checkbox list (Space to toggle, Enter to confirm)."""
    items = [_unpack_option(o) for o in options]
    chosen = set(selected)
    idx = 0

    if not _interactive_tty():
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")
        for i, (val, label, _) in enumerate(items, 1):
            mark = "x" if val in chosen else " "
            print(f"{bar()}  [{mark}] {i}) {label}")
        default_nums = ",".join(str(i) for i, (v, _, _) in enumerate(items, 1) if v in chosen)
        raw = input(f"{bar()}  Numbers comma-separated [{default_nums}]: ").strip()
        if not raw:
            return [v for v, _, _ in items if v in chosen]
        if raw.lower() == "none":
            return []
        picked = set()
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= len(items):
                picked.add(items[int(part) - 1][0])
        return [v for v, _, _ in items if v in picked]

    total_lines = len(items) + 2

    def render(first: bool = False) -> None:
        if not first:
            sys.stdout.write(f"\033[{total_lines}A")
        sys.stdout.write(f"\r\033[2K{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}\n")
        for i, (val, label, hint) in enumerate(items):
            dot = paint("●", C.GREEN) if val in chosen else paint("○", C.GRAY)
            extra = f"  {paint(hint, C.GRAY)}" if hint else ""
            if i == idx:
                line = f"{bar()}  {paint('❯', C.CYAN)} {dot} {paint(label, C.BOLD, C.WHITE)}{extra}"
            else:
                line = f"{bar()}    {dot} {paint(label, C.DIM)}{extra}"
            sys.stdout.write(f"\r\033[2K{line}\n")
        sys.stdout.write(f"\r\033[2K{bar()}  {paint(t('multi_hint'), C.GRAY)}\n")
        sys.stdout.flush()

    sys.stdout.write("\033[?25l")
    try:
        render(first=True)
        while True:
            key = _read_key()
            if key == "UP":
                idx = (idx - 1) % len(items)
                render()
            elif key == "DOWN":
                idx = (idx + 1) % len(items)
                render()
            elif key == "SPACE":
                val = items[idx][0]
                if val in chosen:
                    chosen.remove(val)
                else:
                    chosen.add(val)
                render()
            elif key == "ENTER":
                ordered = [v for v, _, _ in items if v in chosen]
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
    """Compact inline Yes / No toggle (←/→ or y/n + Enter)."""
    val = default
    if not _interactive_tty():
        hint = "Y/n" if default else "y/N"
        raw = input(f"{paint('◇', C.CYAN)}  {title} [{hint}]: ").strip().lower()
        if not raw:
            return default
        return raw in ("y", "yes", "д", "да", "1")

    def render(first: bool = False) -> None:
        if not first:
            sys.stdout.write("\033[2A")
        yes_lbl = paint(f"● {t('yes')}", C.GREEN, C.BOLD) if val else paint(f"○ {t('yes')}", C.DIM)
        no_lbl = paint(f"● {t('no')}", C.CYAN, C.BOLD) if not val else paint(f"○ {t('no')}", C.DIM)
        sys.stdout.write(f"\r\033[2K{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}\n")
        sys.stdout.write(f"\r\033[2K{bar()}  {yes_lbl}   {paint('/', C.GRAY)}   {no_lbl}\n")
        sys.stdout.flush()

    sys.stdout.write("\033[?25l")
    try:
        render(first=True)
        while True:
            key = _read_key()
            if key in ("LEFT", "RIGHT", "UP", "DOWN", "SPACE"):
                val = not val
                render()
            elif key in ("y", "Y", "д", "Д"):
                val = True
                render()
            elif key in ("n", "N", "н", "Н"):
                val = False
                render()
            elif key == "ENTER":
                sys.stdout.write("\033[2A\r\033[2K\n\r\033[2K\n\033[2A")
                chosen_text = t("yes") if val else t("no")
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(chosen_text, C.DIM)}\n")
                sys.stdout.flush()
                return val
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def prompt_text(
    title: str,
    default: str = "",
    secret: bool = False,
    validator: Callable[[str], str | None] | None = None,
) -> str:
    while True:
        suffix = f" ({default})" if default and not secret else ""
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}{paint(suffix, C.DIM)}")
        if secret:
            val = getpass.getpass(f"{bar()}  › ").strip()
        else:
            val = input(f"{bar()}  › ").strip()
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
    """Single-line spinner with elapsed timer that settles cleanly into ✓ or ✗."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label: str) -> None:
        self.label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tty = sys.stdout.isatty()
        self._t0 = 0.0

    def __enter__(self) -> "Spinner":
        self._t0 = time.monotonic()
        if self._tty:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        else:
            info(f"... {self.label}")
        return self

    def _spin(self) -> None:
        i = 0
        while not self._stop.is_set():
            elapsed = time.monotonic() - self._t0
            frame = paint(self.FRAMES[i % len(self.FRAMES)], C.CYAN)
            timer = paint(f"({elapsed:.0f}s)", C.GRAY) if elapsed >= 2.0 else ""
            sys.stdout.write(f"\r\033[2K{bar()}  {frame} {self.label} {timer}")
            sys.stdout.flush()
            i += 1
            self._stop.wait(0.08)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        elapsed = time.monotonic() - self._t0
        if self._tty:
            sys.stdout.write("\r\033[2K")
        dur = paint(f" ({elapsed:.1f}s)", C.GRAY) if elapsed >= 1.0 else ""
        if exc_type is None:
            ok(f"{self.label}{dur}")
        else:
            err(f"{self.label}{dur}")
