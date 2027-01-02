"""
=============================================================================
Cross-Platform PC Health Inspector
=============================================================================
Collects lightweight system health metrics (OS, CPU, RAM, Disk, Uptime,
Battery, and threshold status) using only Python standard library APIs.
Works on Windows, Linux, and macOS with zero required extra packages.
=============================================================================
"""

import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple


def _fmt_bytes(num_bytes: float) -> str:
    """Formats a byte count as a concise human-readable string."""
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(max(0.0, num_bytes))
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            if unit in ("B", "KB"):
                return f"{val:.0f} {unit}"
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def _fmt_uptime(seconds: Optional[float]) -> str:
    """Formats elapsed seconds into days/hours/minutes."""
    if seconds is None or seconds < 0:
        return "Unavailable"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _get_uptime_seconds() -> Optional[float]:
    if os.name == "nt":
        try:
            import ctypes
            get_tick = ctypes.windll.kernel32.GetTickCount64
            get_tick.restype = ctypes.c_ulonglong
            return get_tick() / 1000.0
        except Exception:
            return None

    proc_uptime = Path("/proc/uptime")
    if proc_uptime.exists():
        try:
            raw = proc_uptime.read_text(encoding="utf-8").split()[0]
            return float(raw)
        except Exception:
            pass

    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["sysctl", "-n", "kern.boottime"],
                text=True,
                timeout=2,
            )
            match = re.search(r"sec\s*=\s*(\d+)", out)
            if match:
                return max(0.0, time.time() - float(match.group(1)))
        except Exception:
            pass
    return None


def _get_memory_info() -> Optional[Dict[str, float]]:
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total = float(stat.ullTotalPhys)
                avail = float(stat.ullAvailPhys)
                used = max(0.0, total - avail)
                pct = (used / total * 100.0) if total > 0 else 0.0
                return {"total": total, "used": used, "free": avail, "percent": pct}
        except Exception:
            return None

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            values: Dict[str, float] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    key = parts[0].rstrip(":")
                    values[key] = float(parts[1]) * 1024.0
            total = values.get("MemTotal", 0.0)
            avail = values.get("MemAvailable", values.get("MemFree", 0.0))
            if total > 0:
                used = max(0.0, total - avail)
                return {
                    "total": total,
                    "used": used,
                    "free": avail,
                    "percent": used / total * 100.0,
                }
        except Exception:
            pass

    if sys.platform == "darwin":
        try:
            total = float(
                subprocess.check_output(
                    ["sysctl", "-n", "hw.memsize"], text=True, timeout=2
                ).strip()
            )
            vm_out = subprocess.check_output(["vm_stat"], text=True, timeout=2)
            page_match = re.search(r"page size of (\d+) bytes", vm_out)
            page_size = float(page_match.group(1)) if page_match else 4096.0
            free_pages = 0.0
            for label in ("Pages free", "Pages inactive", "Pages speculative"):
                m = re.search(rf"{label}:\s*(\d+)", vm_out)
                if m:
                    free_pages += float(m.group(1))
            avail = min(total, free_pages * page_size)
            used = max(0.0, total - avail)
            if total > 0:
                return {
                    "total": total,
                    "used": used,
                    "free": avail,
                    "percent": used / total * 100.0,
                }
        except Exception:
            pass
    return None


def _get_cpu_percent() -> Optional[float]:
    # Linux: fast 150ms sample of /proc/stat
    stat_path = Path("/proc/stat")
    if stat_path.exists():
        try:
            def _read_sample() -> Tuple[int, int]:
                fields = [
                    int(x) for x in stat_path.read_text(encoding="utf-8").splitlines()[0].split()[1:]
                ]
                idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
                return sum(fields), idle

            t1, i1 = _read_sample()
            time.sleep(0.15)
            t2, i2 = _read_sample()
            dt = t2 - t1
            if dt > 0:
                return max(0.0, min(100.0, (dt - (i2 - i1)) / dt * 100.0))
        except Exception:
            pass

    # Windows: ctypes GetSystemTimes 150ms sample (instant, no subprocess)
    if os.name == "nt":
        try:
            import ctypes

            class FILETIME(ctypes.Structure):
                _fields_ = [
                    ("dwLowDateTime", ctypes.c_ulong),
                    ("dwHighDateTime", ctypes.c_ulong),
                ]

            def _ft_to_int(ft: FILETIME) -> int:
                return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

            idle_t, kern_t, user_t = FILETIME(), FILETIME(), FILETIME()
            get_times = ctypes.windll.kernel32.GetSystemTimes
            if not get_times(ctypes.byref(idle_t), ctypes.byref(kern_t), ctypes.byref(user_t)):
                return None
            i1, k1, u1 = _ft_to_int(idle_t), _ft_to_int(kern_t), _ft_to_int(user_t)
            time.sleep(0.15)
            if not get_times(ctypes.byref(idle_t), ctypes.byref(kern_t), ctypes.byref(user_t)):
                return None
            i2, k2, u2 = _ft_to_int(idle_t), _ft_to_int(kern_t), _ft_to_int(user_t)
            total = (k2 - k1) + (u2 - u1)
            idle = i2 - i1
            if total > 0:
                return max(0.0, min(100.0, (total - idle) / total * 100.0))
        except Exception:
            return None
    return None


def _get_disks_info() -> List[Dict[str, Any]]:
    disks: List[Dict[str, Any]] = []
    targets: List[str] = []
    if os.name == "nt":
        try:
            import ctypes
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for idx in range(26):
                if bitmask & (1 << idx):
                    drive = f"{chr(65 + idx)}:\\"
                    if ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:  # DRIVE_FIXED
                        targets.append(drive)
        except Exception:
            targets = [os.environ.get("SystemDrive", "C:") + "\\"]
    else:
        targets = ["/"]

    for target in targets:
        try:
            usage = shutil.disk_usage(target)
            if usage.total <= 0:
                continue
            pct = usage.used / usage.total * 100.0
            disks.append({
                "mount": target,
                "total": float(usage.total),
                "used": float(usage.used),
                "free": float(usage.free),
                "percent": pct,
            })
        except OSError:
            continue
    return disks


def _get_battery_info() -> Optional[Dict[str, Any]]:
    if os.name == "nt":
        try:
            import ctypes

            class SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            status = SYSTEM_POWER_STATUS()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                return None
            # 128 = no system battery, 255 = unknown
            if status.BatteryFlag & 128 or status.BatteryLifePercent == 255:
                return None
            charging = status.ACLineStatus == 1
            return {
                "percent": int(status.BatteryLifePercent),
                "status": "Charging / Plugged in" if charging else "Discharging",
                "charging": charging,
            }
        except Exception:
            return None

    power_dir = Path("/sys/class/power_supply")
    if power_dir.exists():
        try:
            for bat in sorted(power_dir.glob("BAT*")):
                cap_file = bat / "capacity"
                status_file = bat / "status"
                if cap_file.exists():
                    pct = int(cap_file.read_text(encoding="utf-8").strip())
                    raw_status = (
                        status_file.read_text(encoding="utf-8").strip()
                        if status_file.exists()
                        else "Unknown"
                    )
                    charging = raw_status.lower() in ("charging", "full", "not charging")
                    return {"percent": pct, "status": raw_status, "charging": charging}
        except Exception:
            pass
    return None


def collect_pc_health() -> Dict[str, Any]:
    """Collects a snapshot of PC health metrics and computes status/warnings."""
    os_label = f"{platform.system()} {platform.release()} ({platform.machine()})".strip()
    hostname = socket.gethostname()
    cpu_cores = os.cpu_count() or 1
    cpu_percent = _get_cpu_percent()
    load_avg: Optional[Tuple[float, float, float]] = None
    if hasattr(os, "getloadavg"):
        try:
            load_avg = os.getloadavg()
        except OSError:
            pass

    memory = _get_memory_info()
    disks = _get_disks_info()
    uptime_seconds = _get_uptime_seconds()
    battery = _get_battery_info()

    warnings: List[str] = []
    severity = "OK"

    def _flag(level: str, msg: str) -> None:
        nonlocal severity
        warnings.append(msg)
        if level == "HIGH":
            severity = "HIGH"
        elif level == "WARN" and severity != "HIGH":
            severity = "WARN"

    if cpu_percent is not None:
        if cpu_percent >= 90.0:
            _flag("HIGH", f"CPU usage is very high ({cpu_percent:.0f}%).")
        elif cpu_percent >= 80.0:
            _flag("WARN", f"CPU usage is elevated ({cpu_percent:.0f}%).")

    if memory is not None:
        mem_pct = memory["percent"]
        if mem_pct >= 90.0:
            _flag("HIGH", f"RAM usage is very high ({mem_pct:.0f}%).")
        elif mem_pct >= 80.0:
            _flag("WARN", f"RAM usage is elevated ({mem_pct:.0f}%).")

    for disk in disks:
        d_pct = disk["percent"]
        mount = disk["mount"]
        if d_pct >= 90.0:
            _flag("HIGH", f"Disk {mount} is almost full ({d_pct:.0f}% used).")
        elif d_pct >= 85.0:
            _flag("WARN", f"Disk {mount} is running low on space ({d_pct:.0f}% used).")

    if battery is not None and not battery["charging"] and battery["percent"] <= 15:
        _flag("WARN", f"Battery is low ({battery['percent']}%).")

    return {
        "status": severity,
        "hostname": hostname,
        "os": os_label,
        "python": platform.python_version(),
        "uptime_seconds": uptime_seconds,
        "cpu_cores": cpu_cores,
        "cpu_percent": cpu_percent,
        "load_avg": load_avg,
        "memory": memory,
        "disks": disks,
        "battery": battery,
        "warnings": warnings,
    }


def format_pc_health_report(data: Dict[str, Any]) -> str:
    """Formats collected PC health data as a clean monochrome text report."""
    lines: List[str] = [
        "PC Health Report",
        "-" * 44,
        f"Status   : {data.get('status', 'OK')}",
        f"Host     : {data.get('hostname', 'unknown')}",
        f"OS       : {data.get('os', 'unknown')}",
        f"Python   : {data.get('python', 'unknown')}",
        f"Uptime   : {_fmt_uptime(data.get('uptime_seconds'))}",
    ]

    cpu_cores = data.get("cpu_cores")
    cpu_pct = data.get("cpu_percent")
    cpu_parts: List[str] = []
    if cpu_pct is not None:
        cpu_parts.append(f"{cpu_pct:.1f}% used")
    if cpu_cores is not None:
        cpu_parts.append(f"{cpu_cores} logical cores")
    load_avg = data.get("load_avg")
    if load_avg:
        cpu_parts.append(f"load {load_avg[0]:.2f}, {load_avg[1]:.2f}, {load_avg[2]:.2f}")
    lines.append(f"CPU      : {', '.join(cpu_parts) if cpu_parts else 'Unavailable'}")

    mem = data.get("memory")
    if mem:
        lines.append(
            f"RAM      : {_fmt_bytes(mem['used'])} / {_fmt_bytes(mem['total'])} "
            f"({mem['percent']:.1f}% used, {_fmt_bytes(mem['free'])} free)"
        )
    else:
        lines.append("RAM      : Unavailable")

    disks = data.get("disks") or []
    if disks:
        for idx, disk in enumerate(disks):
            label = "Disk     :" if idx == 0 else "          "
            lines.append(
                f"{label} {disk['mount']} {_fmt_bytes(disk['used'])} / {_fmt_bytes(disk['total'])} "
                f"({disk['percent']:.1f}% used, {_fmt_bytes(disk['free'])} free)"
            )
    else:
        lines.append("Disk     : Unavailable")

    bat = data.get("battery")
    if bat:
        lines.append(f"Battery  : {bat['percent']}% ({bat['status']})")

    warnings = data.get("warnings") or []
    if warnings:
        lines.append("-" * 44)
        lines.append("Warnings :")
        for w in warnings:
            lines.append(f"  - {w}")

    return "\n".join(lines)


def get_pc_health_report() -> str:
    """Collects current system metrics and returns the formatted report."""
    return format_pc_health_report(collect_pc_health())


def _get_top_processes(limit: int = 8) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Collects running processes using built-in OS tools and returns
    (top_by_ram, top_by_cpu). Safe and dependency-free across OSes.
    """
    procs: List[Dict[str, Any]] = []
    if os.name == "nt":
        ps_cmd = (
            "Get-Process | Select-Object Id,ProcessName,WorkingSet64,CPU "
            "| ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=6,
            ).strip()
            if out:
                raw_items = json.loads(out)
                if isinstance(raw_items, dict):
                    raw_items = [raw_items]
                for item in raw_items:
                    name = str(item.get("ProcessName") or "unknown")
                    pid = int(item.get("Id") or 0)
                    mem_b = float(item.get("WorkingSet64") or 0.0)
                    cpu_val = item.get("CPU")
                    cpu_num = float(cpu_val) if cpu_val is not None else 0.0
                    procs.append({
                        "pid": pid,
                        "name": name,
                        "ram_bytes": mem_b,
                        "cpu_value": cpu_num,
                        "cpu_is_percent": False,
                    })
        except Exception:
            return [], []
    else:
        cmd = (
            ["ps", "-axo", "pid,comm,pcpu,rss"]
            if sys.platform == "darwin"
            else ["ps", "-eo", "pid,comm,pcpu,rss", "--no-headers"]
        )
        try:
            out = subprocess.check_output(
                cmd, text=True, stderr=subprocess.DEVNULL, timeout=5
            )
            lines = out.splitlines()
            if sys.platform == "darwin" and lines:
                lines = lines[1:]
            for line in lines:
                parts = line.split(None, 3)
                if len(parts) < 4:
                    continue
                try:
                    pid = int(parts[0])
                    name = os.path.basename(parts[1])
                    cpu_pct = float(parts[2])
                    rss_bytes = float(parts[3]) * 1024.0
                except ValueError:
                    continue
                procs.append({
                    "pid": pid,
                    "name": name,
                    "ram_bytes": rss_bytes,
                    "cpu_value": cpu_pct,
                    "cpu_is_percent": True,
                })
        except Exception:
            return [], []

    top_ram = sorted(procs, key=lambda p: p["ram_bytes"], reverse=True)[:limit]
    top_cpu = sorted(procs, key=lambda p: p["cpu_value"], reverse=True)[:limit]
    return top_ram, top_cpu


def _fmt_cpu_metric(proc: Dict[str, Any]) -> str:
    val = float(proc.get("cpu_value") or 0.0)
    if proc.get("cpu_is_percent"):
        return f"{val:.1f}%"
    if val >= 3600.0:
        return f"{val / 3600.0:.1f}h"
    if val >= 60.0:
        return f"{val / 60.0:.1f}m"
    return f"{val:.1f}s"


def analyze_resource_usage(limit: int = 8) -> Dict[str, Any]:
    """Collects system snapshot, top RAM/CPU processes, and usage insights."""
    health = collect_pc_health()
    top_ram, top_cpu = _get_top_processes(limit=limit)
    insights: List[str] = []

    mem = health.get("memory")
    total_ram = float(mem["total"]) if mem and mem.get("total", 0) > 0 else 0.0
    if top_ram and total_ram > 0:
        lead = top_ram[0]
        lead_pct = lead["ram_bytes"] / total_ram * 100.0
        insights.append(
            f"Top RAM process: {lead['name']} (PID {lead['pid']}) using "
            f"{_fmt_bytes(lead['ram_bytes'])} ({lead_pct:.1f}% of RAM)."
        )

    for w in health.get("warnings") or []:
        insights.append(w)

    if not insights:
        insights.append("Resource usage looks balanced.")

    return {
        "health": health,
        "top_ram": top_ram,
        "top_cpu": top_cpu,
        "insights": insights,
    }


def format_resource_usage_report(data: Dict[str, Any]) -> str:
    """Formats the Resource Usage Analyzer output as clean monochrome text."""
    health = data.get("health") or {}
    mem = health.get("memory")
    cpu_pct = health.get("cpu_percent")
    cpu_str = f"{cpu_pct:.1f}%" if cpu_pct is not None else "n/a"
    ram_str = (
        f"{_fmt_bytes(mem['used'])} / {_fmt_bytes(mem['total'])} ({mem['percent']:.1f}%)"
        if mem
        else "n/a"
    )
    total_ram = float(mem["total"]) if mem and mem.get("total", 0) > 0 else 0.0

    lines: List[str] = [
        "Resource Usage Analyzer",
        "-" * 56,
        f"Status   : {health.get('status', 'OK')}   |   CPU: {cpu_str}   |   RAM: {ram_str}",
        "",
        "Top Memory Consumers",
        f"{'PID':>7}  {'Process':<26} {'RAM':>10} {'% RAM':>8}",
        "-" * 56,
    ]

    top_ram = data.get("top_ram") or []
    if top_ram:
        for proc in top_ram:
            pct_str = f"{proc['ram_bytes'] / total_ram * 100.0:.1f}%" if total_ram > 0 else "n/a"
            name = str(proc["name"])[:26]
            lines.append(
                f"{proc['pid']:>7}  {name:<26} {_fmt_bytes(proc['ram_bytes']):>10} {pct_str:>8}"
            )
    else:
        lines.append("  Process data unavailable.")

    top_cpu = data.get("top_cpu") or []
    cpu_col = "CPU %" if (top_cpu and top_cpu[0].get("cpu_is_percent")) else "CPU Time"
    lines.extend([
        "",
        "Top CPU Consumers",
        f"{'PID':>7}  {'Process':<26} {cpu_col:>10} {'RAM':>10}",
        "-" * 56,
    ])
    if top_cpu:
        for proc in top_cpu:
            name = str(proc["name"])[:26]
            lines.append(
                f"{proc['pid']:>7}  {name:<26} {_fmt_cpu_metric(proc):>10} {_fmt_bytes(proc['ram_bytes']):>10}"
            )
    else:
        lines.append("  Process data unavailable.")

    insights = data.get("insights") or []
    if insights:
        lines.extend(["", "Insights:"])
        for note in insights:
            lines.append(f"  - {note}")

    return "\n".join(lines)


def get_resource_usage_report(limit: int = 8) -> str:
    """Runs Resource Usage Analyzer and returns the formatted report."""
    return format_resource_usage_report(analyze_resource_usage(limit=limit))
