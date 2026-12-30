"""Zero-dependency Server Passport telemetry, clean SSH MOTD & optional VPS benchmarks."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

_SYSINFO_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _SYSINFO_REPO_ROOT not in sys.path:
    sys.path.insert(0, _SYSINFO_REPO_ROOT)


BENCHMARKS: dict[str, tuple[str, str]] = {
    "quick": ("bench.sh", "https://bench.sh"),
    "full": ("YABS", "https://yabs.sh"),
}


def _read_os_name(os_release: Path = Path("/etc/os-release")) -> str:
    if not os_release.is_file():
        return platform.system() or "Linux"
    kv: dict[str, str] = {}
    for raw in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip().strip('"').strip("'")
    pretty = kv.get("PRETTY_NAME", "").strip()
    if pretty:
        return pretty
    name = f"{kv.get('ID', 'Linux').title()} {kv.get('VERSION_ID', '')}".strip()
    return name or "Linux"


def _read_cpu_info(cpuinfo: Path = Path("/proc/cpuinfo")) -> tuple[str, int]:
    model = ""
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            low = line.lower()
            if low.startswith(("model name", "hardware", "processor")) and ":" in line:
                candidate = line.split(":", 1)[1].strip()
                if candidate and not candidate.isdigit():
                    model = re.sub(r"\s+", " ", candidate)
                    if low.startswith("model name"):
                        break
    cores = os.cpu_count() or 1
    if not model:
        model = platform.processor() or platform.machine() or "unknown"
    if len(model) > 42:
        model = model[:39].rstrip() + "..."
    return model, cores


def _read_mem_kb(meminfo: Path = Path("/proc/meminfo")) -> tuple[int, int, int]:
    total = avail = swap = 0
    if not meminfo.is_file():
        return 0, 0, 0
    for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        val = int(parts[1])
        if line.startswith("MemTotal:"):
            total = val
        elif line.startswith("MemAvailable:"):
            avail = val
        elif line.startswith("SwapTotal:"):
            swap = val
    return total // 1024, avail // 1024, swap // 1024


def _read_disk_gb(root_path: str = "/") -> tuple[float, float, int]:
    try:
        st = os.statvfs(root_path)
        if st.f_blocks <= 0:
            return 0.0, 0.0, 0
        total_b = st.f_blocks * st.f_frsize
        free_b = st.f_bavail * st.f_frsize
        used_pct = int(((st.f_blocks - st.f_bfree) * 100) / st.f_blocks)
        gb = 1024 ** 3
        return round(total_b / gb, 1), round(free_b / gb, 1), max(0, min(100, used_pct))
    except OSError:
        return 0.0, 0.0, 0


def _detect_virt() -> str:
    if not shutil.which("systemd-detect-virt"):
        return "unknown"
    try:
        res = subprocess.run(["systemd-detect-virt"], capture_output=True, text=True, timeout=2, check=False)
        out = res.stdout.strip().lower()
        if res.returncode == 0 and out and out != "none":
            return out
        if out == "none":
            return "bare-metal"
    except Exception:
        pass
    return "unknown"


def _probe_local_ip(family: str) -> str:
    if not shutil.which("ip"):
        return ""
    target = "1.1.1.1" if family == "4" else "2606:4700:4700::1111"
    try:
        res = subprocess.run(
            ["ip", f"-{family}", "route", "get", target],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if res.returncode != 0:
            return ""
        m = re.search(r"\bsrc\s+(\S+)", res.stdout)
        return m.group(1) if m else ""
    except Exception:
        return ""


def collect_server_passport(
    *,
    os_release: Path = Path("/etc/os-release"),
    cpuinfo: Path = Path("/proc/cpuinfo"),
    meminfo: Path = Path("/proc/meminfo"),
    root_path: str = "/",
) -> dict[str, object]:
    """Collect instant local hardware & network metrics without external HTTP calls."""
    cpu_model, cpu_cores = _read_cpu_info(cpuinfo)
    ram_total_mb, ram_avail_mb, swap_total_mb = _read_mem_kb(meminfo)
    disk_total_gb, disk_free_gb, disk_used_pct = _read_disk_gb(root_path)
    ipv4 = _probe_local_ip("4")
    ipv6 = _probe_local_ip("6")
    return {
        "os": _read_os_name(os_release),
        "kernel": platform.release() or "unknown",
        "arch": platform.machine() or "unknown",
        "virt": _detect_virt(),
        "cpu_model": cpu_model,
        "cpu_cores": cpu_cores,
        "ram_total_mb": ram_total_mb,
        "ram_avail_mb": ram_avail_mb,
        "swap_total_mb": swap_total_mb,
        "disk_total_gb": disk_total_gb,
        "disk_free_gb": disk_free_gb,
        "disk_used_pct": disk_used_pct,
        "ipv4": ipv4,
        "ipv6": bool(ipv6),
    }


def _fmt_mb(mb: int, lang: str) -> str:
    unit_gb = "ГБ" if lang == "ru" else "GB"
    unit_mb = "МБ" if lang == "ru" else "MB"
    if mb >= 1024:
        return f"{mb / 1024:.1f} {unit_gb}"
    return f"{mb} {unit_mb}"


def format_passport_lines(info: dict[str, object], lang: str = "en", *, include_hint: bool = True) -> list[str]:
    """Return compact, zero-emoji geometric passport rows."""
    ru = lang == "ru"
    os_str = str(info.get("os") or "unknown")
    kernel = str(info.get("kernel") or "unknown").split("-")[0]
    arch = str(info.get("arch") or "unknown")
    virt = str(info.get("virt") or "unknown")
    meta = f"{arch} · {virt}" if virt != "unknown" else arch

    cores = int(info.get("cpu_cores") or 1)
    cpu_model = str(info.get("cpu_model") or "unknown")

    ram_tot = int(info.get("ram_total_mb") or 0)
    ram_av = int(info.get("ram_avail_mb") or 0)
    swap_tot = int(info.get("swap_total_mb") or 0)
    if ram_tot > 0:
        free_lbl = "свободно" if ru else "free"
        swap_str = _fmt_mb(swap_tot, lang) if swap_tot > 0 else ("нет" if ru else "none")
        ram_row = f"{_fmt_mb(ram_tot, lang)} ({free_lbl} {_fmt_mb(ram_av, lang)}) · Swap {swap_str}"
    else:
        ram_row = "unknown"

    d_tot = float(info.get("disk_total_gb") or 0.0)
    d_free = float(info.get("disk_free_gb") or 0.0)
    d_pct = int(info.get("disk_used_pct") or 0)
    gb_u = "ГБ" if ru else "GB"
    if d_tot > 0:
        disk_row = (
            f"{d_tot:g} {gb_u} (свободно {d_free:g} {gb_u} · занято {d_pct}%)"
            if ru else
            f"{d_tot:g} {gb_u} ({d_free:g} {gb_u} free · {d_pct}% used)"
        )
    else:
        disk_row = "unknown"

    ipv4 = str(info.get("ipv4") or "")
    has_v6 = bool(info.get("ipv6"))
    yes_w, no_w = ("да", "нет") if ru else ("yes", "no")
    net_row = f"IPv4 {ipv4 or no_w} · IPv6 {yes_w if has_v6 else no_w}"

    lbl_os = "Система" if ru else "System "
    lbl_cpu = "CPU    "
    lbl_ram = "Память " if ru else "RAM    "
    lbl_dsk = "Диск   " if ru else "Disk   "
    lbl_net = "Сеть   " if ru else "Network"

    lines = [
        f"◆ {lbl_os}  {os_str} · {kernel} ({meta})",
        f"◆ {lbl_cpu}  {cores} vCPU · {cpu_model}",
        f"◆ {lbl_ram}  {ram_row}",
        f"◆ {lbl_dsk}  {disk_row}",
        f"◆ {lbl_net}  {net_row}",
    ]
    if include_hint and 0 < ram_tot < 3000:
        lines.append("")
        lines.append(
            "▲ Мало памяти: для сайтов лучше Caddy или Чистый Docker, для защиты — Fail2Ban."
            if ru else
            "▲ Compact RAM: Caddy or Clean Docker and native Fail2Ban are recommended."
        )
    return lines


def run_benchmark(mode: str) -> int:
    """Download and run verified HTTPS VPS benchmark script with live TTY output."""
    if mode not in BENCHMARKS:
        raise ValueError(f"Unsupported benchmark mode: {mode}")
    _, url = BENCHMARKS[mode]
    with tempfile.NamedTemporaryFile(prefix="serverup-bench-", suffix=".sh", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        dl = subprocess.run(
            ["curl", "-fsSL", "--proto", "=https", "--tlsv1.2", "--connect-timeout", "10", "--max-time", "30", url, "-o", str(tmp_path)],
            check=False, capture_output=True, text=True,
        )
        if dl.returncode != 0:
            return dl.returncode
        res = subprocess.run(["bash", str(tmp_path)], check=False)
        return res.returncode
    finally:
        tmp_path.unlink(missing_ok=True)


def render_motd_text(lang: str = "en") -> str:
    """Return a clean, zero-emoji SSH welcome banner for /etc/update-motd.d/99-serverup."""
    info = collect_server_passport()
    rows = format_passport_lines(info, lang=lang, include_hint=False)
    host = platform.node() or "vps"
    header = f"serverup · {host}"
    width = max(len(header) + 4, *(len(r) for r in rows), 46)
    top = "╭─ " + header + " " + "─" * max(1, width - len(header) - 2) + "╮"
    bot = "╰" + "─" * (width + 2) + "╯"
    body = [f"│ {r}{' ' * max(0, width - len(r))} │" for r in rows]
    return "\n".join(["", top, *body, bot, ""]) + "\n"


def _cli_main(argv: list[str]) -> int:
    if "--motd" in argv:
        lang = "ru" if "--ru" in argv else "en"
        try:
            from cli.state import load_user_config
            cfg_lang = load_user_config().get("lang")
            if cfg_lang in ("en", "ru") and "--en" not in argv and "--ru" not in argv:
                lang = str(cfg_lang)
        except Exception:
            pass
        sys.stdout.write(render_motd_text(lang))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(_cli_main(sys.argv[1:]))
