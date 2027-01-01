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

    from cli import ui
    ic_os = ui.icon("server")
    ic_cpu = ui.icon("cpu")
    ic_ram = ui.icon("ram")
    ic_dsk = ui.icon("disk")
    ic_net = ui.icon("web")
    lines = [
        f"{ic_os}  {lbl_os}  {os_str} · {kernel} ({meta})",
        f"{ic_cpu}  {lbl_cpu}  {cores} vCPU · {cpu_model}",
        f"{ic_ram}  {lbl_ram}  {ram_row}",
        f"{ic_dsk}  {lbl_dsk}  {disk_row}",
        f"{ic_net}  {lbl_net}  {net_row}",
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


def _read_load_and_uptime() -> tuple[str, int]:
    load_1m = ""
    try:
        parts = Path("/proc/loadavg").read_text(encoding="utf-8", errors="ignore").split()
        if parts:
            load_1m = parts[0]
    except OSError:
        pass
    uptime_sec = 0
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8", errors="ignore").split()
        if raw:
            uptime_sec = int(float(raw[0]))
    except (OSError, ValueError):
        pass
    return load_1m, uptime_sec


def _fmt_uptime(sec: int, lang: str = "en") -> str:
    ru = lang == "ru"
    if sec <= 0:
        return "—"
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts: list[str] = []
    if days:
        parts.append(f"{days} {'д' if ru else 'd'}")
    if hours:
        parts.append(f"{hours} {'ч' if ru else 'h'}")
    if not days and (mins or not parts):
        parts.append(f"{mins} {'м' if ru else 'm'}")
    return " ".join(parts)


def _short_cpu(model: str) -> str:
    s = re.sub(r"\((R|TM|r|tm)\)", "", model)
    s = re.sub(r"\s+CPU\s+@.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:38] + "…" if len(s) > 39 else s


def format_dashboard_passport(
    info: dict[str, object],
    lang: str = "en",
    *,
    user: str = "",
    security_summary: str = "",
    active_summary: str = "",
    reboot_required: bool = False,
) -> tuple[str, list[str]]:
    """Return (box_title, aligned_lines) for the main serverup dashboard and SSH MOTD."""
    ru = lang == "ru"
    os_str = str(info.get("os") or "Linux")
    arch = str(info.get("arch") or "")
    virt = str(info.get("virt") or "")
    meta_parts = [p for p in (arch, virt) if p and p != "unknown"]
    os_meta = f" ({', '.join(meta_parts)})" if meta_parts else ""

    cores = int(info.get("cpu_cores") or 1)
    cpu_model = _short_cpu(str(info.get("cpu_model") or "unknown"))
    load_1m, uptime_sec = _read_load_and_uptime()
    load_str = f" · {'нагрузка' if ru else 'load'} {load_1m}" if load_1m else ""

    ram_tot = int(info.get("ram_total_mb") or 0)
    ram_av = int(info.get("ram_avail_mb") or 0)
    ram_used = max(0, ram_tot - ram_av)
    ram_pct = int(round(ram_used * 100 / ram_tot)) if ram_tot > 0 else 0
    swap_tot = int(info.get("swap_total_mb") or 0)
    if ram_tot > 0:
        gb = "ГБ" if ru else "GB"
        ram_row = f"{ram_used / 1024:.1f} / {ram_tot / 1024:.1f} {gb} ({ram_pct}%)"
        if swap_tot > 0:
            ram_row += f" · Swap {swap_tot / 1024:.1f} {gb}"
    else:
        ram_row = "—"

    d_tot = float(info.get("disk_total_gb") or 0.0)
    d_free = float(info.get("disk_free_gb") or 0.0)
    d_used = max(0.0, d_tot - d_free)
    d_pct = int(info.get("disk_used_pct") or 0)
    gb_u = "ГБ" if ru else "GB"
    if d_tot > 0:
        disk_row = f"{d_used:.1f} / {d_tot:g} {gb_u} ({d_pct}%) · {'свободно' if ru else 'free'} {d_free:g} {gb_u}"
    else:
        disk_row = "—"

    ipv4 = str(info.get("ipv4") or "")
    host = platform.node() or "vps"
    title_host = ipv4 or host
    title = f"{'Сервер' if ru else 'Server'} · {title_host}"

    actor = user or os.environ.get("SUDO_USER") or os.environ.get("USER") or ""
    sys_val = f"{actor} · {os_str}{os_meta}" if actor else f"{os_str}{os_meta}"

    up_str = _fmt_uptime(uptime_sec, lang)
    net_parts = []
    if ipv4:
        net_parts.append(f"IPv4 {ipv4}")
    if info.get("ipv6"):
        net_parts.append("IPv6")
    if up_str != "—":
        net_parts.append(f"{'аптайм' if ru else 'uptime'} {up_str}")

    from cli import ui
    ic_os = ui.icon("server")
    ic_cpu = ui.icon("cpu")
    ic_ram = ui.icon("ram")
    ic_dsk = ui.icon("disk")
    ic_net = ui.icon("web")
    ic_sec = ui.icon("shield")
    ic_act = ui.icon("features")

    if ru:
        rows = [
            f"{ic_os}  Система     {sys_val}",
            f"{ic_cpu}  Процессор   {cores} vCPU · {cpu_model}{load_str}",
            f"{ic_ram}  Память      {ram_row}",
            f"{ic_dsk}  Диск        {disk_row}",
            f"{ic_net}  Сеть        {' · '.join(net_parts) if net_parts else host}",
        ]
        if security_summary:
            rows.append(f"{ic_sec}  Защита      {security_summary}")
        if active_summary:
            rows.append(f"{ic_act}  Активно     {active_summary}")
        if reboot_required:
            rows.extend(["", "▲ Нужна перезагрузка для нового ядра: sudo reboot"])
    else:
        rows = [
            f"{ic_os}  System      {sys_val}",
            f"{ic_cpu}  CPU         {cores} vCPU · {cpu_model}{load_str}",
            f"{ic_ram}  RAM         {ram_row}",
            f"{ic_dsk}  Disk        {disk_row}",
            f"{ic_net}  Network     {' · '.join(net_parts) if net_parts else host}",
        ]
        if security_summary:
            rows.append(f"{ic_sec}  Security    {security_summary}")
        if active_summary:
            rows.append(f"{ic_act}  Active      {active_summary}")
        if reboot_required:
            rows.extend(["", "▲ Reboot required for updated kernel: sudo reboot"])
    return title, rows


def render_motd_text(lang: str = "en") -> str:
    """Return a clean, pixel-aligned, zero-emoji SSH welcome banner for /etc/update-motd.d/99-serverup."""
    info = collect_server_passport()
    user = ""
    sec_str = ""
    active_str = ""
    try:
        from cli.state import REPO_ROOT, get_security_settings, get_server_user, resolve_data_dir
        d_dir = resolve_data_dir(REPO_ROOT)
        user = get_server_user(d_dir)
        sec = get_security_settings(d_dir)
        ips = "CrowdSec" if sec.get("ips_engine") == "crowdsec" else "Fail2Ban"
        port = int(sec.get("ssh_port") or 22)
        mode = sec.get("ssh_auth_mode") or "key"
        mode_lbl = ({"key": "SSH-ключ", "password": "пароль", "tailscale": "Tailscale"}.get(str(mode), str(mode))
                    if lang == "ru" else {"key": "SSH key", "password": "password", "tailscale": "Tailscale"}.get(str(mode), str(mode)))
        sec_str = f"{mode_lbl} ({'порт' if lang == 'ru' else 'port'} {port}) · {ips}"
    except Exception:
        pass
    header, rows = format_dashboard_passport(
        info,
        lang=lang,
        user=user,
        security_summary=sec_str,
        active_summary=active_str,
        reboot_required=Path("/var/run/reboot-required").is_file(),
    )
    width = max(len(header) + 3, *(len(r) for r in rows), 46)
    top = "╭─ " + header + " " + "─" * max(1, width - len(header) - 1) + "╮"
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
