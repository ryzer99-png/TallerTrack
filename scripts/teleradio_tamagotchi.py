#!/usr/bin/env python3
"""
Teleradio Tamagotchi — Monitor TUI ligero para consola TTY (tty1) en Debian 13.
Supervisa conectividad de red, cola CUPS (lpstat) e impresión directa USB (/dev/usb/lp*)
sin entorno gráfico, sin dependencias externas y con renderizado ANSI sin parpadeos.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import glob
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import termios
import threading
import time
import tty
from typing import Callable, Optional


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SGR_RESET = "\x1b[0m"
SGR_BOLD = "\x1b[1m"
SGR_DIM = "\x1b[2m"

FG_RED = "\x1b[31m"
FG_GREEN = "\x1b[32m"
FG_YELLOW = "\x1b[33m"
FG_BLUE = "\x1b[34m"
FG_MAGENTA = "\x1b[35m"
FG_CYAN = "\x1b[36m"
FG_WHITE = "\x1b[37m"
FG_BRIGHT_BLACK = "\x1b[90m"
FG_BRIGHT_RED = "\x1b[91m"
FG_BRIGHT_GREEN = "\x1b[92m"
FG_BRIGHT_YELLOW = "\x1b[93m"
FG_BRIGHT_CYAN = "\x1b[96m"
FG_BRIGHT_WHITE = "\x1b[97m"

STATE_IDLE = "IDLE"
STATE_NO_PRINTER = "NO_PRINTER"
STATE_PRINTING = "PRINTING"
STATE_OFFLINE = "OFFLINE"
STATE_OFFLINE_PRINTING = "OFFLINE_PRINTING"
STATE_ERROR_STUCK = "ERROR_STUCK"


@dataclass
class NetworkStatus:
    online: bool = False
    latency_ms: Optional[int] = None
    local_ip: str = "Sin IP"
    interface: str = "-"
    wifi_signal_pct: Optional[int] = None
    wifi_dbm: Optional[int] = None
    offline_since: Optional[float] = None
    last_check: float = 0.0


@dataclass
class PrintStatus:
    cups_available: bool = True
    cups_printers: list[str] = field(default_factory=list)
    cups_jobs: list[dict] = field(default_factory=list)
    cups_error: str = ""
    usb_devices: list[str] = field(default_factory=list)
    usb_busy: bool = False
    usb_active_burst: bool = False
    stuck: bool = False
    stuck_reason: str = ""
    stuck_seconds: int = 0
    session_count: int = 0
    last_print_at: Optional[str] = None
    events: list[str] = field(default_factory=list)


def strip_ansi(text: str) -> str:
    """Elimina secuencias de escape ANSI para medir ancho visible real."""
    return ANSI_RE.sub("", text)


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


def truncate_ansi(text: str, max_width: int) -> str:
    """Recorta texto respetando códigos SGR sin superar max_width columnas visibles."""
    if max_width <= 0:
        return ""
    out: list[str] = []
    vis = 0
    i = 0
    n = len(text)
    has_ansi = False

    while i < n:
        if text[i] == "\x1b":
            m = ANSI_RE.match(text, i)
            if m:
                out.append(m.group(0))
                has_ansi = True
                i = m.end()
                continue
        if vis >= max_width:
            break
        out.append(text[i])
        vis += 1
        i += 1

    if has_ansi:
        out.append(SGR_RESET)
    return "".join(out)


def pad_ansi(text: str, width: int) -> str:
    """Ajusta una línea con códigos ANSI exactamente al ancho requerido."""
    clipped = truncate_ansi(text, width)
    gap = width - visible_len(clipped)
    if gap > 0:
        return clipped + (" " * gap)
    return clipped


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def parse_lpstat_o(stdout: str) -> list[dict]:
    """Parsea la salida de `lpstat -o` en una lista de trabajos activos."""
    jobs: list[dict] = []
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        job_id = parts[0]
        printer = job_id.rsplit("-", 1)[0] if "-" in job_id else job_id
        user = parts[1] if len(parts) > 1 else "?"
        size = parts[2] if len(parts) > 2 else "?"
        jobs.append({
            "id": job_id,
            "printer": printer,
            "user": user,
            "size": size,
            "raw": line,
        })
    return jobs


def parse_lpstat_p(stdout: str) -> tuple[list[str], str]:
    """
    Parsea la salida de `lpstat -p` (con LC_ALL=C).
    Retorna (lista_impresoras, primer_error_si_hay).
    """
    printers: list[str] = []
    error_msg = ""
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower().startswith("printer "):
            parts = line.split()
            name = parts[1] if len(parts) > 1 else "cups"
            printers.append(name)
            lower = line.lower()
            if "disabled" in lower or "error" in lower or "stopped" in lower:
                if not error_msg:
                    error_msg = f"Impresora {name} pausada o con error"
        elif line.lower().startswith("lpstat:") and not error_msg:
            if "no destinations" not in line.lower():
                error_msg = line
    return printers, error_msg


def parse_proc_wireless(content: str, preferred_iface: str = "") -> tuple[Optional[int], Optional[int]]:
    """
    Parsea /proc/net/wireless y retorna (señal_porcentaje, nivel_dbm).
    Si preferred_iface coincide, prioriza esa interfaz.
    """
    candidates: list[tuple[str, int, Optional[int]]] = []
    for raw in (content or "").splitlines()[2:]:
        if ":" not in raw:
            continue
        iface_part, metrics_part = raw.split(":", 1)
        iface = iface_part.strip()
        cols = metrics_part.split()
        if len(cols) < 3:
            continue
        try:
            link_raw = float(cols[1].rstrip("."))
            level_raw = float(cols[2].rstrip("."))
        except ValueError:
            continue

        pct = max(0, min(100, int(round((link_raw / 70.0) * 100)))) if link_raw <= 70.0 else max(0, min(100, int(round(link_raw))))
        dbm = int(round(level_raw)) if level_raw < 0 else (int(round(level_raw - 256)) if level_raw > 110 else None)
        candidates.append((iface, pct, dbm))

    if not candidates:
        return None, None
    for iface, pct, dbm in candidates:
        if preferred_iface and iface == preferred_iface:
            return pct, dbm
    return candidates[0][1], candidates[0][2]


def compute_tamagotchi_state(net: NetworkStatus, prn: PrintStatus) -> str:
    """Determina el estado visual prioritario del Tamagotchi."""
    is_printing = bool(prn.cups_jobs or prn.usb_busy or prn.usb_active_burst)
    if prn.stuck or prn.cups_error:
        return STATE_ERROR_STUCK
    if not net.online and is_printing:
        return STATE_OFFLINE_PRINTING
    if not net.online:
        return STATE_OFFLINE
    if is_printing:
        return STATE_PRINTING
    if not prn.usb_devices and not prn.cups_printers:
        return STATE_NO_PRINTER
    return STATE_IDLE


def _run_cmd(cmd: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", "command not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as exc:
        return 1, "", str(exc)


def _probe_tcp(targets: tuple[tuple[str, int], ...] = (("1.1.1.1", 53), ("8.8.8.8", 53), ("1.1.1.1", 443)), timeout: float = 1.0) -> tuple[bool, Optional[int]]:
    for host, port in targets:
        start = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                rtt = max(1, int(round((time.monotonic() - start) * 1000)))
                return True, rtt
        except OSError:
            continue
    return False, None


def _detect_local_ip_and_iface() -> tuple[str, str]:
    ip_addr = "Sin IP"
    iface = "-"

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("1.1.1.1", 80))
            ip_addr = s.getsockname()[0]
    except OSError:
        pass

    rc, out, _ = _run_cmd(["ip", "-4", "route", "get", "1.1.1.1"], timeout=1.0)
    if rc == 0 and out:
        m_dev = re.search(r"\bdev\s+(\S+)", out)
        if m_dev:
            iface = m_dev.group(1)
        m_src = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", out)
        if m_src and ip_addr == "Sin IP":
            ip_addr = m_src.group(1)

    if ip_addr == "Sin IP" or iface == "-":
        rc2, out2, _ = _run_cmd(["ip", "-4", "-o", "addr", "show", "scope", "global"], timeout=1.0)
        if rc2 == 0 and out2:
            for line in out2.splitlines():
                m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line.strip())
                if m:
                    if iface == "-":
                        iface = m.group(1)
                    if ip_addr == "Sin IP":
                        ip_addr = m.group(2)
                    break

    return ip_addr, iface


def _find_usb_printer_devices() -> list[str]:
    return sorted(glob.glob("/dev/usb/lp*"))


def _is_any_usb_lp_open(devices: list[str]) -> bool:
    if not devices:
        return False
    targets = set(devices)
    for proc_dir in glob.iglob("/proc/[0-9]*"):
        fd_dir = os.path.join(proc_dir, "fd")
        try:
            entries = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in entries:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if link in targets:
                return True
    return False


class NetworkMonitor:
    """Sondeo de red no bloqueante en hilo demonio."""

    def __init__(self, interval: float = 3.0) -> None:
        self.interval = max(1.0, float(interval))
        self._lock = threading.Lock()
        self._status = NetworkStatus()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="network-monitor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def trigger_now(self) -> None:
        self._wake.set()

    def snapshot(self) -> NetworkStatus:
        with self._lock:
            return NetworkStatus(**self._status.__dict__)

    def probe_once(self) -> None:
        now = time.monotonic()
        online, latency_ms = _probe_tcp(timeout=1.0)
        local_ip, iface = _detect_local_ip_and_iface()

        wifi_pct: Optional[int] = None
        wifi_dbm: Optional[int] = None
        try:
            with open("/proc/net/wireless", "r", encoding="utf-8") as f:
                wifi_pct, wifi_dbm = parse_proc_wireless(f.read(), preferred_iface=iface)
        except OSError:
            pass

        with self._lock:
            prev_offline = self._status.offline_since
            offline_since = None if online else (prev_offline if prev_offline is not None else now)
            self._status = NetworkStatus(
                online=online,
                latency_ms=latency_ms,
                local_ip=local_ip,
                interface=iface,
                wifi_signal_pct=wifi_pct,
                wifi_dbm=wifi_dbm,
                offline_since=offline_since,
                last_check=now,
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            self.probe_once()
            self._wake.wait(self.interval)
            self._wake.clear()


class PrintMonitor:
    """Monitor de cola CUPS (lpstat) y dispositivos USB (/dev/usb/lp*) en hilo demonio."""

    def __init__(
        self,
        interval: float = 0.6,
        stuck_timeout: int = 90,
        usb_burst: float = 3.0,
        cmd_runner: Callable[[list[str], float], tuple[int, str, str]] = _run_cmd,
        usb_finder: Callable[[], list[str]] = _find_usb_printer_devices,
        usb_busy_checker: Callable[[list[str]], bool] = _is_any_usb_lp_open,
        stat_fn: Callable[[str], os.stat_result] = os.stat,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval = max(0.2, float(interval))
        self.stuck_timeout = max(5, int(stuck_timeout))
        self.usb_burst = max(0.5, float(usb_burst))
        self._cmd_runner = cmd_runner
        self._usb_finder = usb_finder
        self._usb_busy_checker = usb_busy_checker
        self._stat_fn = stat_fn
        self._clock = clock

        self._lock = threading.Lock()
        self._status = PrintStatus()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="print-monitor", daemon=True)

        self._job_first_seen: dict[str, float] = {}
        self._usb_mtimes: dict[str, int] = {}
        self._usb_burst_until: float = 0.0
        self._usb_busy_since: Optional[float] = None
        self._events: deque[str] = deque(maxlen=6)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def trigger_now(self) -> None:
        self._wake.set()

    def reset_counter(self) -> None:
        with self._lock:
            self._status.session_count = 0
            self._append_event_locked("Contador de sesion reiniciado")

    def snapshot(self) -> PrintStatus:
        with self._lock:
            return PrintStatus(
                cups_available=self._status.cups_available,
                cups_printers=list(self._status.cups_printers),
                cups_jobs=list(self._status.cups_jobs),
                cups_error=self._status.cups_error,
                usb_devices=list(self._status.usb_devices),
                usb_busy=self._status.usb_busy,
                usb_active_burst=self._status.usb_active_burst,
                stuck=self._status.stuck,
                stuck_reason=self._status.stuck_reason,
                stuck_seconds=self._status.stuck_seconds,
                session_count=self._status.session_count,
                last_print_at=self._status.last_print_at,
                events=list(self._events),
            )

    def _append_event_locked(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._events.appendleft(f"{stamp} {msg}")

    def probe_once(self) -> None:
        now = self._clock()

        # 1. Consultar CUPS (lpstat -o / -p)
        rc_o, out_o, _ = self._cmd_runner(["lpstat", "-o"], 2.0)
        cups_available = rc_o != 127
        cups_jobs = parse_lpstat_o(out_o) if rc_o == 0 else []

        cups_printers: list[str] = []
        cups_error = ""
        if cups_available:
            rc_p, out_p, _ = self._cmd_runner(["lpstat", "-p"], 2.0)
            if rc_p == 0:
                cups_printers, cups_error = parse_lpstat_p(out_p)

        # 2. Consultar puertos USB directos (/dev/usb/lp*)
        usb_devices = self._usb_finder()
        usb_busy = self._usb_busy_checker(usb_devices)

        current_mtimes: dict[str, int] = {}
        for dev in usb_devices:
            try:
                current_mtimes[dev] = self._stat_fn(dev).st_mtime_ns
            except OSError:
                continue

        with self._lock:
            current_job_ids = {j["id"] for j in cups_jobs}
            finished_ids = [jid for jid in self._job_first_seen if jid not in current_job_ids]
            for jid in finished_ids:
                self._job_first_seen.pop(jid, None)
                if not cups_error:
                    self._status.session_count += 1
                    self._status.last_print_at = datetime.now().strftime("%H:%M:%S")
                    self._append_event_locked(f"CUPS completo {jid}")

            for j in cups_jobs:
                if j["id"] not in self._job_first_seen:
                    self._job_first_seen[j["id"]] = now
                    self._append_event_locked(f"Cola CUPS: {j['id']}")

            # Detectar escrituras directas en /dev/usb/lp*
            for dev, mtime in current_mtimes.items():
                prev_mtime = self._usb_mtimes.get(dev)
                if prev_mtime is not None and mtime > prev_mtime and not current_job_ids:
                    self._usb_burst_until = max(self._usb_burst_until, now + self.usb_burst)
                    self._status.session_count += 1
                    self._status.last_print_at = datetime.now().strftime("%H:%M:%S")
                    self._append_event_locked(f"Envio directo {os.path.basename(dev)}")
            self._usb_mtimes = current_mtimes

            if usb_busy:
                if self._usb_busy_since is None:
                    self._usb_busy_since = now
                    if not current_job_ids:
                        self._append_event_locked("Puerto USB activo")
            else:
                self._usb_busy_since = None

            usb_active_burst = now < self._usb_burst_until

            # Evaluar atasco / cola detenida
            stuck = False
            stuck_reason = ""
            stuck_seconds = 0

            if cups_jobs:
                oldest = max(now - ts for ts in self._job_first_seen.values())
                if oldest >= self.stuck_timeout:
                    stuck = True
                    stuck_seconds = int(oldest)
                    stuck_reason = f"Trabajo CUPS retenido ({format_duration(oldest)})"

            if not stuck and self._usb_busy_since is not None:
                busy_elapsed = now - self._usb_busy_since
                if busy_elapsed >= self.stuck_timeout:
                    stuck = True
                    stuck_seconds = int(busy_elapsed)
                    stuck_reason = f"Puerto USB ocupado demasiado tiempo ({format_duration(busy_elapsed)})"

            if not stuck and cups_error:
                stuck = True
                stuck_reason = cups_error

            self._status.cups_available = cups_available
            self._status.cups_printers = cups_printers
            self._status.cups_jobs = cups_jobs
            self._status.cups_error = cups_error
            self._status.usb_devices = usb_devices
            self._status.usb_busy = usb_busy
            self._status.usb_active_burst = usb_active_burst
            self._status.stuck = stuck
            self._status.stuck_reason = stuck_reason
            self._status.stuck_seconds = stuck_seconds

    def _run(self) -> None:
        while not self._stop.is_set():
            self.probe_once()
            self._wake.wait(self.interval)
            self._wake.clear()


def _box_chars(use_ascii: bool) -> dict[str, str]:
    if use_ascii:
        return {"tl": "+", "tr": "+", "bl": "+", "br": "+", "h": "-", "v": "|", "ml": "+", "mr": "+"}
    return {"tl": "┌", "tr": "┐", "bl": "└", "br": "┘", "h": "─", "v": "│", "ml": "├", "mr": "┤"}


def _build_art(state: str, tick: int) -> tuple[str, list[str], str, str]:
    """Retorna (color, lineas_ascii_arte, titulo_estado, mensaje_estado)."""
    if state == STATE_IDLE:
        blink = (tick % 16) in (13, 14)
        eyes = "( - )    ( - )" if blink else ("( ^ )    ( ^ )" if (tick // 8) % 2 == 0 else "( o )    ( o )")
        mouth = "     \\______/     " if not blink else "       ____       "
        spark = "*" if tick % 4 == 0 else "+"
        zz = "zZ" if blink else "  "
        art = [
            f"     .------------------------.   {spark} ",
            "    /   .------------------.   \\    ",
            "   |   |                    |   |   ",
            f"   |   |   {eyes}   |   |   ",
            f"   |   |        ww       {zz} |   |   ",
            f"   |   | {mouth} |   |   ",
            "   |   |                    |   |   ",
            "    \\   '------------------'   /    ",
            "     '-----[   O K   ]--------'     ",
            "        (o)     (o)     (o)         ",
        ]
        return FG_BRIGHT_GREEN, art, "REPOSO · ONLINE", "Listo y esperando nueva orden en Teleradio"

    if state == STATE_NO_PRINTER:
        eyes = "( ? )    ( ? )" if tick % 4 in (2, 3) else "( o )    ( O )"
        qmark = "? !" if tick % 2 == 0 else "! ?"
        art = [
            f"     .------------------------.  {qmark}",
            "    /   .------------------.   \\    ",
            "   |   |                    |   |   ",
            f"   |   |   {eyes}   |   |   ",
            "   |   |         __         |   |   ",
            "   |   |    SIN IMPRESORA   |   |   ",
            "   |   |                    |   |   ",
            "    \\   '------------------'   /    ",
            "     '-----[  NO USB  ]-------'     ",
            "        (o)     (o)     (o)         ",
        ]
        return FG_BRIGHT_YELLOW, art, "SIN IMPRESORA", "No se detecta impresora USB ni cola CUPS"

    if state == STATE_PRINTING:
        eyes = ["( ^ )    ( ^ )", "( * )    ( * )", "( ^ )    ( ^ )", "( o )    ( o )"][tick % 4]
        step = tick % 4
        bar = ["[###.........]", "[######......]", "[#########...]", "[############]"][step]
        ticket = [
            ["     |  TELERADIO  |      ", "     |   #ORDEN    |      ", "     |  =========  |      "],
            ["     |   #ORDEN    |      ", "     |  QR READY!  |      ", "     |  TELERADIO  |      "],
            ["     |  QR READY!  |      ", "     |   LISTO!!   |      ", "     |   #ORDEN    |      "],
            ["     |   LISTO!!   |      ", "     |  =========  |      ", "     |  QR READY!  |      "],
        ][step]
        spark = "*" if tick % 2 == 0 else "+"
        art = [
            f"     .------------------------.  {spark} {spark}",
            "    /   .------------------.   \\    ",
            f"   |   |   {eyes}   |   |   ",
            "   |   |        oooo        |   |   ",
            f"   |   |   {bar}   |   |   ",
            "   |   '--------------------'   |   ",
            f"    \\{ticket[0]}/    ",
            f"     '{ticket[1]}'     ",
            f"      {ticket[2]}      ",
            "          '-------------'           ",
        ]
        return FG_BRIGHT_CYAN, art, "IMPRIMIENDO ETIQUETA", "Enviando datos a impresora de taller..."

    if state == STATE_OFFLINE_PRINTING:
        eyes = "( X )    ( o )" if tick % 2 == 0 else "( x )    ( O )"
        tag = "[LOCAL][USB>>]" if tick % 2 == 0 else "[USB>>][LOCAL]"
        art = [
            "  !! .------------------------. !!  ",
            "    /   .------------------.   \\    ",
            f"   |   |   {eyes}   |   |   ",
            "   |   |        ~~~~        |   |   ",
            f"   |   |   {tag}   |   |   ",
            "   |   '--------------------'   |   ",
            "    \\     | SIN INTERNET|      /    ",
            "     '----| IMPR. LOCAL |-----'     ",
            "          |  =========  |           ",
            "          '-------------'           ",
        ]
        return FG_BRIGHT_YELLOW, art, "SIN INTERNET · IMPRIMIENDO EN LOCAL", "Red caida, pero imprimiendo localmente"

    if state == STATE_OFFLINE:
        eyes = ["( X )    ( x )", "( x )    ( X )", "( x )    ( ~ )", "( X )    ( x )"][tick % 4]
        warn = "!!" if tick % 2 == 0 else ".."
        art = [
            f"  {warn} .------------------------. {warn}  ",
            "    /   .------------------.   \\    ",
            "   |   |                    |   |   ",
            f"   |   |   {eyes}   |   |   ",
            "   |   |         ~~         |   |   ",
            "   |   |    SIN INTERNET    |   |   ",
            "   |   |                    |   |   ",
            "    \\   '------------------'   /    ",
            "     '-----[ OFFLINE  ]-------'     ",
            "        (o)     (o)     (o)         ",
        ]
        return FG_BRIGHT_RED, art, "SIN INTERNET (OFFLINE)", "Sin salida a internet · Revisa Wi-Fi o cable"

    # STATE_ERROR_STUCK
    eyes = ["( ; )    ( ; )", "( > )    ( < )", "( T )    ( T )", "( ; )    ( ; )"][tick % 4]
    bang = "[!]" if tick % 2 == 0 else " ! "
    art = [
        f" {bang} .------------------------. {bang} ",
        "    /   .------------------.   \\    ",
        "   |   |                    |   |   ",
        f"   |   |   {eyes}   |   |   ",
        "   |   |        /^^\\        |   |   ",
        "   |   |   COLA ATASCADA!   |   |   ",
        "   |   |                    |   |   ",
        "    \\   '------------------'   /    ",
        "     '-----[  ALERTA  ]-------'     ",
        "        (o)     (o)     (o)         ",
    ]
    return FG_BRIGHT_RED, art, "ALERTA DE IMPRESORA", "Trabajo detenido o impresora sin responder"


def render_frame(
    net: NetworkStatus,
    prn: PrintStatus,
    cols: int,
    rows: int,
    tick: int,
    *,
    use_ascii: bool = False,
    kiosk: bool = False,
    demo_mode: bool = False,
    uptime_sec: float = 0.0,
) -> str:
    """Construye un frame completo sin parpadeos adaptado al tamaño actual de la TTY."""
    cols = max(44, int(cols))
    rows = max(16, int(rows))
    inner = cols - 2
    box = _box_chars(use_ascii)
    state = compute_tamagotchi_state(net, prn)
    color, art_lines, title, subtitle = _build_art(state, tick)

    lines: list[str] = []

    def add_border(left: str, fill: str, right: str, c: str = FG_BRIGHT_BLACK) -> None:
        lines.append(f"{c}{left}{fill * inner}{right}{SGR_RESET}")

    def add_row(content: str, border_color: str = FG_BRIGHT_BLACK) -> None:
        padded = pad_ansi(content, inner)
        lines.append(f"{border_color}{box['v']}{SGR_RESET}{padded}{border_color}{box['v']}{SGR_RESET}")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode_tag = " [DEMO]" if demo_mode else (" [KIOSK]" if kiosk else "")
    header_left = f" {SGR_BOLD}{FG_BRIGHT_WHITE}TELERADIO{SGR_RESET} {FG_CYAN}PRINT-GOTCHI{SGR_RESET}{FG_YELLOW}{mode_tag}{SGR_RESET}"
    header_right = f"{FG_BRIGHT_BLACK}{now_str}  up {format_duration(uptime_sec)}{SGR_RESET} "
    gap = max(1, inner - visible_len(header_left) - visible_len(header_right))

    add_border(box["tl"], box["h"], box["tr"], color)
    add_row(header_left + (" " * gap) + header_right, color)
    add_border(box["ml"], box["h"], box["mr"], color)

    # Banner de estado principal
    badge = f" {SGR_BOLD}{color}[ {title} ]{SGR_RESET}  {FG_WHITE}{subtitle}{SGR_RESET}"
    add_row(badge, color)
    add_row("", color)

    # Área central con el Tamagotchi centrado como bloque uniforme
    if rows >= 28:
        add_row("", color)
    sprite_width = max((len(a) for a in art_lines), default=0)
    block_left_pad = max(1, (inner - sprite_width) // 2)
    for art in art_lines:
        add_row((" " * block_left_pad) + f"{SGR_BOLD}{color}{art}{SGR_RESET}", color)

    if state == STATE_ERROR_STUCK and prn.stuck_reason:
        msg = f"Motivo: {prn.stuck_reason}"
        left_pad = max(1, (inner - len(msg)) // 2)
        add_row((" " * left_pad) + f"{SGR_BOLD}{FG_BRIGHT_YELLOW}{msg}{SGR_RESET}", color)

    if rows >= 28:
        add_row("", color)
    add_row("", color)
    add_border(box["ml"], box["h"], box["mr"], FG_BRIGHT_BLACK)

    # Panel de Red
    if net.online:
        net_badge = f"{SGR_BOLD}{FG_BRIGHT_GREEN}ONLINE{SGR_RESET}"
        lat_str = f"{net.latency_ms}ms" if net.latency_ms is not None else "OK"
    else:
        net_badge = f"{SGR_BOLD}{FG_BRIGHT_RED}OFFLINE{SGR_RESET}"
        down_for = format_duration(time.monotonic() - net.offline_since) if net.offline_since else "0s"
        lat_str = f"caida {down_for}"

    wifi_str = ""
    if net.wifi_signal_pct is not None:
        dbm_txt = f" ({net.wifi_dbm}dBm)" if net.wifi_dbm is not None else ""
        wifi_str = f" | WiFi: {net.wifi_signal_pct}%{dbm_txt}"

    add_row(f" {SGR_BOLD}RED      :{SGR_RESET} {net_badge} ({lat_str}) | IP: {FG_BRIGHT_WHITE}{net.local_ip}{SGR_RESET} [{net.interface}]{wifi_str}")

    # Panel de Impresión (CUPS + USB)
    usb_txt = ", ".join(os.path.basename(d) for d in prn.usb_devices) if prn.usb_devices else "ninguno"
    if prn.usb_busy or prn.usb_active_burst:
        usb_state = f"{SGR_BOLD}{FG_BRIGHT_CYAN}ACTIVO{SGR_RESET}"
    elif prn.usb_devices:
        usb_state = f"{FG_GREEN}listo{SGR_RESET}"
    else:
        usb_state = f"{FG_BRIGHT_BLACK}desconectado{SGR_RESET}"

    cups_cnt = len(prn.cups_jobs)
    if not prn.cups_available:
        cups_txt = f"{FG_BRIGHT_BLACK}sin lpstat{SGR_RESET}"
    elif prn.cups_error:
        cups_txt = f"{SGR_BOLD}{FG_BRIGHT_RED}ERROR{SGR_RESET}"
    elif cups_cnt > 0:
        cups_txt = f"{SGR_BOLD}{FG_BRIGHT_CYAN}{cups_cnt} en cola{SGR_RESET}"
    else:
        cups_txt = f"{FG_GREEN}0 en cola{SGR_RESET}"

    add_row(f" {SGR_BOLD}IMPRESORA:{SGR_RESET} CUPS: {cups_txt}  |  USB ({usb_txt}): {usb_state}")

    last_txt = prn.last_print_at or "--:--:--"
    add_row(
        f" {SGR_BOLD}SESION   :{SGR_RESET} {SGR_BOLD}{FG_BRIGHT_WHITE}{prn.session_count}{SGR_RESET} impresion(es)"
        f"  |  Ultima: {FG_CYAN}{last_txt}{SGR_RESET}"
    )

    # Cola activa o eventos recientes si hay espacio vertical
    remaining_for_events = max(0, rows - len(lines) - 3)
    if remaining_for_events >= 2:
        add_border(box["ml"], box["h"], box["mr"], FG_BRIGHT_BLACK)
        if prn.cups_jobs:
            preview = ", ".join(j["id"] for j in prn.cups_jobs[:3])
            add_row(f" {FG_BRIGHT_YELLOW}Trabajos CUPS:{SGR_RESET} {preview}")
            remaining_for_events -= 1
        shown = 0
        for ev in prn.events:
            if shown >= remaining_for_events:
                break
            add_row(f" {FG_BRIGHT_BLACK}>{SGR_RESET} {ev}")
            shown += 1
        if shown == 0 and not prn.cups_jobs:
            add_row(f" {FG_BRIGHT_BLACK}> Sin eventos recientes en la sesion{SGR_RESET}")

    add_border(box["ml"], box["h"], box["mr"], FG_BRIGHT_BLACK)
    if kiosk:
        footer = f" {FG_BRIGHT_BLACK}[r]{SGR_RESET} Refrescar   {FG_BRIGHT_BLACK}[c]{SGR_RESET} Reiniciar contador   {FG_BRIGHT_BLACK}[Ctrl+Alt+F2]{SGR_RESET} Consola admin"
    else:
        footer = f" {FG_BRIGHT_BLACK}[r]{SGR_RESET} Refrescar   {FG_BRIGHT_BLACK}[c]{SGR_RESET} Reiniciar contador   {FG_BRIGHT_BLACK}[q]{SGR_RESET} Salir"
    add_row(footer)
    add_border(box["bl"], box["h"], box["br"], FG_BRIGHT_BLACK)

    # Asegurar que no exceda rows ni deje líneas viejas en pantalla
    clamped = lines[:rows]
    body = "\r\n".join(line + "\x1b[K" for line in clamped)
    return "\x1b[H" + body + "\x1b[J"


def _demo_snapshot(step: int) -> tuple[NetworkStatus, PrintStatus]:
    now = time.monotonic()
    scenarios = [
        (
            NetworkStatus(online=True, latency_ms=18, local_ip="192.168.1.45", interface="wlan0", wifi_signal_pct=84, wifi_dbm=-54),
            PrintStatus(cups_available=True, usb_devices=["/dev/usb/lp0"], session_count=12, last_print_at="19:40:12", events=["19:40:12 Envio directo lp0"]),
        ),
        (
            NetworkStatus(online=True, latency_ms=21, local_ip="192.168.1.45", interface="wlan0", wifi_signal_pct=82, wifi_dbm=-55),
            PrintStatus(cups_available=True, cups_jobs=[{"id": "Honeywell-4419", "printer": "Honeywell"}], usb_devices=["/dev/usb/lp0"], usb_busy=True, session_count=12, last_print_at="19:40:12", events=["19:42:05 Cola CUPS: Honeywell-4419"]),
        ),
        (
            NetworkStatus(online=False, local_ip="192.168.1.45", interface="wlan0", wifi_signal_pct=20, wifi_dbm=-85, offline_since=now - 14),
            PrintStatus(cups_available=True, usb_devices=["/dev/usb/lp0"], session_count=13, last_print_at="19:42:08"),
        ),
        (
            NetworkStatus(online=False, local_ip="192.168.1.45", interface="wlan0", offline_since=now - 22),
            PrintStatus(cups_available=True, usb_devices=["/dev/usb/lp0"], usb_busy=True, usb_active_burst=True, session_count=14, last_print_at="19:42:30", events=["19:42:30 Envio directo lp0"]),
        ),
        (
            NetworkStatus(online=True, latency_ms=19, local_ip="192.168.1.45", interface="wlan0"),
            PrintStatus(cups_available=True, cups_jobs=[{"id": "Honeywell-4420", "printer": "Honeywell"}], usb_devices=["/dev/usb/lp0"], stuck=True, stuck_reason="Trabajo CUPS retenido (1m 35s)", stuck_seconds=95, session_count=14),
        ),
        (
            NetworkStatus(online=True, latency_ms=22, local_ip="192.168.1.45", interface="wlan0", wifi_signal_pct=78, wifi_dbm=-58),
            PrintStatus(cups_available=False, usb_devices=[], session_count=14),
        ),
    ]
    return scenarios[step % len(scenarios)]


def run_tui(args: argparse.Namespace) -> int:
    start_ts = time.monotonic()
    net_mon = NetworkMonitor(interval=args.net_interval)
    prn_mon = PrintMonitor(
        interval=args.print_interval,
        stuck_timeout=args.stuck_timeout,
        usb_burst=args.usb_burst,
    )

    if args.once:
        if args.demo:
            net, prn = _demo_snapshot(0)
        else:
            net_mon.probe_once()
            prn_mon.probe_once()
            net = net_mon.snapshot()
            prn = prn_mon.snapshot()
        cols, rows = shutil.get_terminal_size((80, 24))
        frame = render_frame(
            net,
            prn,
            cols,
            rows,
            tick=0,
            use_ascii=args.ascii,
            kiosk=args.kiosk,
            demo_mode=args.demo,
            uptime_sec=0,
        )
        # En --once imprimir limpio sin cursor home destructivo si no es TTY
        if sys.stdout.isatty():
            sys.stdout.buffer.write(b"\x1b[2J" + frame.encode("utf-8", errors="replace") + b"\r\n")
        else:
            sys.stdout.buffer.write(frame.replace("\x1b[H", "").replace("\x1b[J", "\n").encode("utf-8", errors="replace"))
        sys.stdout.buffer.flush()
        return 0

    stop_event = threading.Event()
    force_clear = threading.Event()

    def _on_signal(_signum: int, _frame: object) -> None:
        stop_event.set()

    def _on_winch(_signum: int, _frame: object) -> None:
        force_clear.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    if hasattr(signal, "SIGWINCH"):
        signal.signal(signal.SIGWINCH, _on_winch)

    if not args.demo:
        net_mon.start()
        prn_mon.start()

    is_tty = sys.stdin.isatty() and sys.stdout.isatty()
    old_termios = None
    last_frame = ""
    tick = 0

    try:
        if is_tty:
            old_termios = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        sys.stdout.buffer.write(b"\x1b[?25l\x1b[2J\x1b[H")
        sys.stdout.buffer.flush()

        while not stop_event.is_set():
            if force_clear.is_set():
                force_clear.clear()
                last_frame = ""
                sys.stdout.buffer.write(b"\x1b[2J\x1b[H")

            if args.demo:
                net, prn = _demo_snapshot(tick // 16)
            else:
                net = net_mon.snapshot()
                prn = prn_mon.snapshot()

            cols, rows = shutil.get_terminal_size((80, 24))
            frame = render_frame(
                net,
                prn,
                cols,
                rows,
                tick=tick,
                use_ascii=args.ascii,
                kiosk=args.kiosk,
                demo_mode=args.demo,
                uptime_sec=time.monotonic() - start_ts,
            )

            if frame != last_frame:
                sys.stdout.buffer.write(frame.encode("utf-8", errors="replace"))
                sys.stdout.buffer.flush()
                last_frame = frame

            tick += 1

            # Espera ~0.25s leyendo teclado sin bloquear
            if is_tty:
                readable, _, _ = select.select([sys.stdin], [], [], 0.25)
                if readable:
                    ch = sys.stdin.read(1).lower()
                    if ch == "q" and not args.kiosk:
                        break
                    if ch == "r" and not args.demo:
                        net_mon.trigger_now()
                        prn_mon.trigger_now()
                    if ch == "c":
                        prn_mon.reset_counter()
            else:
                stop_event.wait(0.25)
    finally:
        net_mon.stop()
        prn_mon.stop()
        if old_termios is not None:
            try:
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_termios)
            except termios.error:
                pass
        sys.stdout.buffer.write(b"\x1b[0m\x1b[?25h\r\n")
        sys.stdout.buffer.flush()

    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor Tamagotchi TUI en tiempo real para servidor de impresion Teleradio (Debian TTY)"
    )
    parser.add_argument("--net-interval", type=float, default=3.0, help="Segundos entre chequeos de red (default: 3.0)")
    parser.add_argument("--print-interval", type=float, default=0.6, help="Segundos entre chequeos de impresora (default: 0.6)")
    parser.add_argument("--stuck-timeout", type=int, default=90, help="Segundos antes de alertar cola atascada (default: 90)")
    parser.add_argument("--usb-burst", type=float, default=3.0, help="Segundos de animacion tras envio USB directo (default: 3.0)")
    parser.add_argument("--ascii", action="store_true", help="Usar bordes ASCII puros (+, -, |)")
    parser.add_argument("--kiosk", action="store_true", help="Modo kiosco: ignora la tecla 'q' para no salir en tty1")
    parser.add_argument("--demo", action="store_true", help="Ciclar todos los estados visuales para probar en pantalla")
    parser.add_argument("--once", action="store_true", help="Renderizar un solo frame y salir")
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(run_tui(parse_args()))
