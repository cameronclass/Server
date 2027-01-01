"""Crisp, zero-emoji geometric terminal UI (pure Python 3 stdlib)."""

from __future__ import annotations

from pathlib import Path
import getpass
import os
import re
import select as _select
import shutil
import subprocess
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


class UserExit(BaseException):
    """Raised when the user presses q during a selection prompt to exit serverup."""


class GoBack(Exception):
    """Raised when the user presses Esc (or Ctrl+C in text input) to return one step back."""


_ICON_MODE = "plain" if os.environ.get("SERVERUP_ICONS", "").lower() == "plain" else "nerd"

# Universal FontAwesome 4.x Nerd Font glyphs (work across Nerd Fonts v2 & v3, zero color emojis)
# paired with crisp plain geometric fallbacks for non-Nerd terminals.
ICONS: dict[str, tuple[str, str]] = {
    "card":     ("\uf084", "◆"),
    "web":      ("\uf0ac", "◎"),
    "ai":       ("\uf135", "▸"),
    "features": ("\uf12e", "+"),
    "health":   ("\uf21e", "+"),
    "settings": ("\uf013", "*"),
    "exit":     ("\uf08b", "×"),
    "back":     ("\uf060", "←"),
    "shield":   ("\uf132", "◆"),
    "lock":     ("\uf023", "◆"),
    "port":     ("\uf0ec", "⇄"),
    "mail":     ("\uf0e0", "@"),
    "terminal": ("\uf120", ">"),
    "github":   ("\uf09b", "◆"),
    "update":   ("\uf021", "↻"),
    "lang":     ("\uf1ab", "A"),
    "network":  ("\uf0e8", "◈"),
    "docker":   ("\uf1b2", "▣"),
    "speed":    ("\uf0e4", "»"),
    "clean":    ("\uf1f8", "⌫"),
    "check":    ("\uf058", "✓"),
    "install":  ("\uf019", "↓"),
    "pair":     ("\uf029", "⊞"),
    "service":  ("\uf085", "*"),
    "sync":     ("\uf079", "↻"),
    "folder":   ("\uf07c", "▸"),
    "user":     ("\uf007", "◆"),
    "voice":    ("\uf130", "◎"),
    "code":     ("\uf121", "<>"),
    "phone":    ("\uf10b", "▯"),
    "tune":     ("\uf1de", "≡"),
    "play":     ("\uf04b", "▶"),
    "server":   ("\uf233", "◆"),
    "cpu":      ("\uf2db", "◆"),
    "ram":      ("\uf0ae", "◆"),
    "disk":     ("\uf0a0", "◆"),
    "key":      ("\uf084", "◆"),
    "cancel":   ("\uf00d", "×"),
    "plus":     ("\uf067", "+"),
    "logout":   ("\uf08b", "×"),
    "status":   ("\uf05a", "i"),
    "remove":   ("\uf1f8", "×"),
    "cloud":    ("\uf0c2", "◎"),
}


def set_icon_mode(mode: str) -> None:
    global _ICON_MODE
    _ICON_MODE = "plain" if mode == "plain" else "nerd"


def icon(name: str) -> str:
    pair = ICONS.get(name)
    if not pair:
        return ""
    return pair[1] if _ICON_MODE == "plain" else pair[0]


def ico(name: str, text: str) -> str:
    glyph = icon(name)
    if not glyph:
        return text
    spacer = "  " if _ICON_MODE == "nerd" else " "
    return f"{glyph}{spacer}{text}"


def _strip_icon(text: str) -> str:
    if text and 0xE000 <= ord(text[0]) <= 0xF8FF:
        return text[1:].lstrip()
    return text


def _paint_icon_label(text: str, text_style: tuple[str, ...], selected: bool) -> str:
    if text and 0xE000 <= ord(text[0]) <= 0xF8FF:
        ic = text[0]
        rest = text[1:]
        gap = "  " if rest.startswith("  ") else (" " if rest.startswith(" ") else "")
        rest = rest[len(gap):]
        ic_color = (C.CYAN, C.BOLD) if selected else (C.CYAN,)
        return f"{paint(ic, *ic_color)}{gap}{paint(rest, *text_style)}"
    return paint(text, *text_style)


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
        sys.stdout.write("\033[2J\033[3J\033[H")
        sys.stdout.flush()


def intro(title: str, subtitle: str = "", *, clear: bool = False) -> None:
    if clear:
        clear_screen()
    print()
    print(f"{paint('┌', C.GRAY)}  {badge(title)}")
    if subtitle:
        for line in subtitle.splitlines():
            print(f"{bar()}  {paint(line, C.DIM)}")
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
    print(f"{bar()}  {paint('▲', C.YELLOW, C.BOLD)} {paint(message, C.YELLOW)}")


def err(message: str) -> None:
    print(f"{bar()}  {paint('✕', C.RED, C.BOLD)} {paint(message, C.RED)}", file=sys.stderr)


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
            for chunk in textwrap.wrap(
                raw.strip(),
                width=max(20, max_inner - leading),
                break_long_words=False,
                break_on_hyphens=False,
            ):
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
    print(bar(), file=out)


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
        first = os.read(fd, 1)
        if not first:
            return "ENTER"
        if first == b"\x03":
            raise KeyboardInterrupt
        if first in (b"\r", b"\n"):
            return "ENTER"
        if first == b" ":
            return "SPACE"
        if first == b"\x1b":
            if not _select.select([fd], [], [], 0.05)[0]:
                return "ESC"
            seq = b""
            for _ in range(2):
                if _select.select([fd], [], [], 0.03)[0]:
                    seq += os.read(fd, 1)
                else:
                    break
            return {
                b"[A": "UP", b"OA": "UP",
                b"[B": "DOWN", b"OB": "DOWN",
                b"[C": "RIGHT", b"OC": "RIGHT",
                b"[D": "LEFT", b"OD": "LEFT",
            }.get(seq, "ESC")
        buf = first
        b0 = first[0]
        extra = 3 if b0 >= 0xF0 else (2 if b0 >= 0xE0 else (1 if b0 >= 0xC0 else 0))
        for _ in range(extra):
            if _select.select([fd], [], [], 0.05)[0]:
                buf += os.read(fd, 1)
        ch = buf.decode("utf-8", errors="ignore")
        if ch in ("q", "Q", "й", "Й"):
            return "QUIT"
        return {"k": "UP", "j": "DOWN", "h": "LEFT", "l": "RIGHT"}.get(ch, ch)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and termios is not None and tty is not None


def _unpack_option(opt: tuple) -> tuple[str, str, str]:
    if len(opt) >= 3:
        return str(opt[0]), str(opt[1]), str(opt[2])
    return str(opt[0]), str(opt[1]), ""


def _write_block(out_lines: list[str], prev_lines: int) -> int:
    if prev_lines > 0:
        sys.stdout.write(f"\033[{prev_lines}A")
    for line in out_lines:
        sys.stdout.write(f"\r\033[2K{line}\n")
    for _ in range(max(0, prev_lines - len(out_lines))):
        sys.stdout.write("\r\033[2K\n")
    if prev_lines > len(out_lines):
        sys.stdout.write(f"\033[{prev_lines - len(out_lines)}A")
    sys.stdout.flush()
    return len(out_lines)


def _clear_block(lines: int) -> None:
    if lines > 0:
        sys.stdout.write(f"\033[{lines}A")
        for _ in range(lines):
            sys.stdout.write("\r\033[2K\n")
        sys.stdout.write(f"\033[{lines}A")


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
            if raw.lower() in ("q", "й"):
                raise UserExit()
            if raw == "0":
                if allow_cancel:
                    return None
                raise GoBack()
            if raw.isdigit() and 1 <= int(raw) <= len(items):
                return items[int(raw) - 1][0]
            warn(t("invalid_choice"))

    rendered = 0

    has_hints = any(h for _, _, h in items)

    def _paint_label(text: str, selected: bool) -> str:
        text_style = (C.BOLD, C.WHITE) if selected else (C.DIM,)
        prefix_out = ""
        rest = text
        if rest.startswith("● "):
            prefix_out += f"{paint('●', C.GREEN)} "
            rest = rest[2:]
        elif rest.startswith("○ "):
            prefix_out += f"{paint('○', C.GRAY)} "
            rest = rest[2:]
        if rest and 0xE000 <= ord(rest[0]) <= 0xF8FF:
            ic = rest[0]
            rest = rest[1:]
            gap = "  " if rest.startswith("  ") else (" " if rest.startswith(" ") else "")
            rest = rest[len(gap):]
            ic_color = (C.CYAN, C.BOLD) if selected else (C.CYAN,)
            prefix_out += f"{paint(ic, *ic_color)}{gap}"
        return f"{prefix_out}{paint(rest, *text_style)}"

    def render() -> None:
        nonlocal rendered
        out = [f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}", bar()]
        for i, (_, label, hint) in enumerate(items):
            prefix = f"{paint(f'{i + 1}.', C.GRAY)} " if len(items) <= 9 else ""
            if i == idx:
                out.append(f"{bar()}  {paint('❯', C.CYAN, C.BOLD)} {prefix}{_paint_label(label, True)}")
                if hint:
                    out.append(f"{bar()}      {paint(hint, C.DIM)}")
            else:
                out.append(f"{bar()}    {prefix}{_paint_label(label, False)}")
                if hint:
                    out.append(f"{bar()}      {paint(hint, C.GRAY)}")
            if has_hints and i < len(items) - 1:
                out.append(bar())
        out.append(bar())
        out.append(f"{bar()}  {paint(t('nav_hint'), C.GRAY)}")
        rendered = _write_block(out, rendered)

    sys.stdout.write("\033[?25l")
    try:
        render()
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
                _clear_block(rendered)
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(items[idx][1], C.DIM)}\n")
                sys.stdout.write(f"{bar()}\n")
                sys.stdout.flush()
                return items[idx][0]
            elif key == "QUIT":
                _clear_block(rendered)
                sys.stdout.flush()
                raise UserExit()
            elif key == "ESC":
                _clear_block(rendered)
                sys.stdout.flush()
                if allow_cancel:
                    return None
                raise GoBack()
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def multiselect(
    title: str,
    options: Sequence[tuple],
    selected: Sequence[str] = (),
) -> list[str]:
    """Interactive checkbox list with optional 2-line dim hints (Space to toggle, Enter to confirm)."""
    items = [_unpack_option(o) for o in options]
    chosen = set(selected)
    idx = 0

    if not _interactive_tty():
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}")
        for i, (val, label, hint) in enumerate(items, 1):
            mark = "x" if val in chosen else " "
            suffix = f" — {hint}" if hint else ""
            print(f"{bar()}  [{mark}] {i}) {label}{suffix}")
        default_nums = ",".join(str(i) for i, (v, _, _) in enumerate(items, 1) if v in chosen)
        raw = input(f"{bar()}  Numbers comma-separated [{default_nums}]: ").strip()
        if not raw:
            return [v for v, _, _ in items if v in chosen]
        if raw.lower() in ("q", "й"):
            raise UserExit()
        if raw.lower() == "none":
            return []
        picked = {items[int(p.strip()) - 1][0] for p in raw.split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= len(items)}
        return [v for v, _, _ in items if v in picked]

    rendered = 0

    has_hints = any(h for _, _, h in items)
    inline_hints = has_hints and all(len(h) <= 36 for _, _, h in items)
    col_w = max((len(lbl) for _, lbl, _ in items), default=12) + 2

    def render() -> None:
        nonlocal rendered
        out = [f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}", bar()]
        for i, (val, label, hint) in enumerate(items):
            dot = paint("●", C.GREEN) if val in chosen else paint("○", C.GRAY)
            if inline_hints:
                pad = " " * max(2, col_w - _visible_len(label))
                hint_str = f"{pad}{paint(hint, C.DIM if i == idx else C.GRAY)}" if hint else ""
                if i == idx:
                    out.append(f"{bar()}  {paint('❯', C.CYAN, C.BOLD)} {dot} {_paint_icon_label(label, (C.BOLD, C.WHITE), True)}{hint_str}")
                else:
                    out.append(f"{bar()}    {dot} {_paint_icon_label(label, (C.DIM,), False)}{hint_str}")
            else:
                if i == idx:
                    out.append(f"{bar()}  {paint('❯', C.CYAN, C.BOLD)} {dot} {_paint_icon_label(label, (C.BOLD, C.WHITE), True)}")
                    if hint:
                        out.append(f"{bar()}        {paint(hint, C.DIM)}")
                else:
                    out.append(f"{bar()}    {dot} {_paint_icon_label(label, (C.DIM,), False)}")
                    if hint:
                        out.append(f"{bar()}        {paint(hint, C.GRAY)}")
                if has_hints and i < len(items) - 1:
                    out.append(bar())
        out.append(bar())
        out.append(f"{bar()}  {paint(t('multi_hint'), C.GRAY)}")
        rendered = _write_block(out, rendered)

    sys.stdout.write("\033[?25l")
    try:
        render()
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
                chosen.remove(val) if val in chosen else chosen.add(val)
                render()
            elif key == "QUIT":
                _clear_block(rendered)
                sys.stdout.flush()
                raise UserExit()
            elif key == "ESC":
                _clear_block(rendered)
                sys.stdout.flush()
                raise GoBack()
            elif key == "ENTER":
                ordered = [v for v, _, _ in items if v in chosen]
                labels = [_strip_icon(lbl) for v, lbl, _ in items if v in chosen]
                summary = ", ".join(labels) if labels else "—"
                _clear_block(rendered)
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(summary, C.DIM)}\n")
                sys.stdout.write(f"{bar()}\n")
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
        if raw in ("q", "й"):
            raise UserExit()
        return default if not raw else raw in ("y", "yes", "д", "да", "1")

    rendered = 0

    def render() -> None:
        nonlocal rendered
        yes_lbl = paint(f"● {t('yes')}", C.GREEN, C.BOLD) if val else paint(f"○ {t('yes')}", C.DIM)
        no_lbl = paint(f"● {t('no')}", C.CYAN, C.BOLD) if not val else paint(f"○ {t('no')}", C.DIM)
        out = [
            f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}",
            bar(),
            f"{bar()}  {yes_lbl}   {paint('/', C.GRAY)}   {no_lbl}",
            bar(),
            f"{bar()}  {paint(t('confirm_hint'), C.GRAY)}",
        ]
        rendered = _write_block(out, rendered)

    sys.stdout.write("\033[?25l")
    try:
        render()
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
            elif key == "QUIT":
                _clear_block(rendered)
                sys.stdout.flush()
                raise UserExit()
            elif key == "ESC":
                _clear_block(rendered)
                sys.stdout.flush()
                raise GoBack()
            elif key == "ENTER":
                _clear_block(rendered)
                chosen_text = t("yes") if val else t("no")
                sys.stdout.write(f"{paint('◆', C.GREEN)}  {paint(title, C.BOLD)}\n")
                sys.stdout.write(f"{bar()}  {paint(chosen_text, C.DIM)}\n")
                sys.stdout.write(f"{bar()}\n")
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
    cancel_hint = f" · {t('prompt_cancel_hint')}" if _interactive_tty() else ""
    while True:
        suffix = f" ({default})" if default and not secret else ""
        print(f"{paint('◇', C.CYAN)}  {paint(title, C.BOLD)}{paint(suffix, C.DIM)}{paint(cancel_hint, C.GRAY)}")
        print(bar())
        try:
            val = (getpass.getpass(f"{bar()}  › ") if secret else input(f"{bar()}  › ")).strip()
        except (KeyboardInterrupt, EOFError):
            print()
            raise GoBack()
        if not val and default:
            val = default
        if validator is not None:
            error_msg = validator(val)
            if error_msg:
                warn(error_msg)
                print(bar())
                continue
        print(bar())
        return val


def pause() -> None:
    print(bar())
    try:
        input(f"{bar()}  {paint(t('press_enter'), C.DIM)}")
    except EOFError:
        pass


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _trim_detail(text: str, max_len: int = 0) -> str:
    clean = " ".join(_strip_ansi(text).split())
    limit = max_len or max(32, _term_width() - 12)
    return (clean[: limit - 1] + "…") if len(clean) > limit else clean


def _parse_progress_pct(line: str, current_pct: int | None) -> int | None:
    m_step = re.search(r"\[(\d+)/(\d+)\]", line)
    if m_step:
        cur, tot = int(m_step.group(1)), int(m_step.group(2))
        if 0 < cur <= tot:
            return min(95, max(10, int((cur - 1) * 90 / tot) + 10))
    m_pct = re.search(r"\b(\d{1,3})%", line)
    if m_pct:
        val = int(m_pct.group(1))
        if 0 <= val <= 100 and (val > 0 or current_pct is None):
            return val
    stripped = line.lstrip()
    if stripped.startswith(("[+] ", "Get:", "Unpacking ", "Setting up ", "Pulling ", "Downloading", "Extracting", "added ")):
        base = 10 if current_pct is None else current_pct
        return min(95, base + 4)
    if "Pull complete" in stripped or "Already exists" in stripped or "Download complete" in stripped:
        base = 15 if current_pct is None else current_pct
        return min(95, base + 6)
    return current_pct


class Spinner:
    """Single-line spinner with optional 0-100% bar & live dim detail line that settles into ✓ or ✕."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label: str) -> None:
        self.label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tty = sys.stdout.isatty()
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._detail = ""
        self._pct: int | None = None
        self._lines = 0

    def update(self, detail: str = "", pct: int | None = None) -> None:
        with self._lock:
            if detail:
                self._detail = _trim_detail(detail)
            if pct is not None:
                self._pct = max(0, min(100, int(pct)))

    def __enter__(self) -> "Spinner":
        self._t0 = time.monotonic()
        if self._tty:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        else:
            info(f"... {self.label}")
        return self

    def _render_frame(self, frame_ch: str) -> None:
        with self._lock:
            detail, pct = self._detail, self._pct
        elapsed = time.monotonic() - self._t0
        bar_str = ""
        if pct is not None:
            filled = int(round(pct / 10))
            bar_str = "  " + paint("[" + "█" * filled + "░" * (10 - filled) + f"] {pct}%", C.CYAN)
        timer = paint(f" ({elapsed:.0f}s)", C.GRAY) if elapsed >= 1.5 else ""
        out = [f"{bar()}  {paint(frame_ch, C.CYAN)} {self.label}{bar_str}{timer}"]
        if detail:
            out.append(f"{bar()}    {paint('└ ' + detail, C.DIM)}")
        self._lines = _write_block(out, self._lines)

    def _spin(self) -> None:
        i = 0
        while not self._stop.is_set():
            self._render_frame(self.FRAMES[i % len(self.FRAMES)])
            i += 1
            self._stop.wait(0.1)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        elapsed = time.monotonic() - self._t0
        if self._tty and self._lines > 0:
            _clear_block(self._lines)
            sys.stdout.flush()
        dur = paint(f" ({elapsed:.1f}s)", C.GRAY) if elapsed >= 1.0 else ""
        if exc_type is None:
            ok(f"{self.label}{dur}")
        else:
            err(f"{self.label}{dur}")


def _save_error_log(label: str, cmd: list[str], lines_buf: list[str], env: dict[str, str] | None = None) -> Path | None:
    base_dir = (env or {}).get("SERVERUP_DATA_DIR") or os.environ.get("SERVERUP_DATA_DIR") or ""
    candidates = [Path(base_dir) / "logs"] if base_dir else []
    candidates.append(Path("/tmp"))
    for log_dir in candidates:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "serverup-last-error.log"
            if log_path.is_symlink():
                continue
            body = f"# {label}\n# cmd: {' '.join(cmd)}\n\n" + "".join(lines_buf)
            fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
            return log_path
        except OSError:
            continue
    return None


def run_progress(
    label: str,
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    idle_timeout: int = 300,
    total_timeout: int = 900,
) -> subprocess.CompletedProcess:
    """Run a command with stdin closed, live 0-100% progress, hang watchdog, and error log persistence."""
    lines_buf: list[str] = []
    pct: int | None = None
    started = time.monotonic()
    last_out = started
    timed_out_msg = ""

    with Spinner(label) as sp:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        try:
            while True:
                ready = _select.select([fd], [], [], 1.0)[0]
                now = time.monotonic()
                if ready:
                    raw = proc.stdout.readline()
                    if not raw:
                        break
                    lines_buf.append(raw)
                    last_out = now
                    stripped = raw.strip()
                    if stripped:
                        pct = _parse_progress_pct(stripped, pct)
                        sp.update(detail=stripped, pct=pct)
                else:
                    if proc.poll() is not None:
                        rest = proc.stdout.read()
                        if rest:
                            lines_buf.append(rest)
                        break
                    idle_s = now - last_out
                    total_s = now - started
                    if idle_s >= 45:
                        sp.update(detail=t("prog_still_working"), pct=pct)
                    if idle_timeout > 0 and idle_s >= idle_timeout:
                        timed_out_msg = t("prog_idle_timeout", mins=max(1, idle_timeout // 60))
                        break
                    if total_timeout > 0 and total_s >= total_timeout:
                        timed_out_msg = t("prog_total_timeout", mins=max(1, total_timeout // 60))
                        break
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise

        if timed_out_msg:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            rc = 124
        else:
            rc = proc.wait()

        if rc == 0:
            sp.update(pct=100)
        elif check:
            log_path = _save_error_log(label, cmd, lines_buf, env)
            tail_lines = [l.rstrip() for l in lines_buf[-12:] if l.strip()]
            if timed_out_msg:
                tail_lines.insert(0, timed_out_msg)
            if not tail_lines:
                tail_lines = [f"Exit code {rc}: {' '.join(cmd[:3])}"]
            if log_path:
                tail_lines.append(t("prog_error_log", path=log_path))
            raise RuntimeError("\n".join(tail_lines))
    return subprocess.CompletedProcess(cmd, rc, "".join(lines_buf), "")
