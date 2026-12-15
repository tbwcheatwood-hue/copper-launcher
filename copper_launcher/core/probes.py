"""Port, process, HTTP and hardware probes. Safe to call from worker threads."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

import requests

from ..config.catalog import default_sequence
from ..config.constants import HTTP_TIMEOUT_SEC

HTTP = requests.Session()
HTTP.trust_env = False


@dataclass(frozen=True)
class Probe:
    running: bool
    port_open: bool
    open_port: int | None
    http_ok: bool
    summary: str


def listening_ports() -> set[int]:
    """TCP/UDP listen ports from `ss`. Empty when ss is unavailable."""
    ports: set[int] = set()
    ss_bin = shutil.which("ss")
    if not ss_bin:
        return ports
    try:
        result = subprocess.run(
            [ss_bin, "-H", "-tuln"], capture_output=True, text=True, timeout=2
        )
    except (OSError, subprocess.TimeoutExpired):
        return ports
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local = parts[4]
        port_text = local.rsplit(":", 1)[-1]
        if port_text.isdigit():
            ports.add(int(port_text))
    return ports


def port_connects(port: int) -> bool:
    targets: list[tuple[int, tuple]] = [(socket.AF_INET, ("127.0.0.1", port))]
    if socket.has_ipv6:
        targets.append((socket.AF_INET6, ("::1", port, 0, 0)))
    for family, address in targets:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.25)
                if sock.connect_ex(address) == 0:
                    return True
        except OSError:
            continue
    return False


def http_ok(port: int, path: str) -> bool:
    url = f"http://127.0.0.1:{port}{path}"
    try:
        response = HTTP.get(url, timeout=HTTP_TIMEOUT_SEC)
    except requests.RequestException:
        return False
    return bool(response.ok)


def process_matches(app: dict) -> bool:
    import psutil

    basenames = set(app["basenames"])
    contains = [token for token in app["cmd_contains"] if token]
    excludes = [token for token in app["cmd_excludes"] if token]
    own_pid = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            info = proc.info
            pid = info.get("pid") or proc.pid
            if pid == own_pid:
                continue
            name = info.get("name") or ""
            exe = info.get("exe") or ""
            cmdline = info.get("cmdline") or []
        except (psutil.Error, OSError):
            continue
        blob = " ".join([name, exe, *[part for part in cmdline if part]])
        if "copper_launcher.py" in blob:
            continue
        if any(token in blob for token in excludes):
            continue
        base = Path(exe or name).name
        if base in basenames or name in basenames:
            return True
        if any(token in blob for token in contains):
            return True
    return False


def inspect_app(app: dict, ports: set[int] | None = None) -> Probe:
    if ports is None:
        ports = listening_ports()
    open_port = None
    candidates = []
    if app.get("port"):
        candidates.append(app["port"])
    candidates.extend(app.get("alt_ports") or [])
    for candidate in candidates:
        if port_connects(candidate) or candidate in ports:
            open_port = candidate
            break
    running = process_matches(app)
    http = False
    if app["verify"] == "http" and app.get("http_path"):
        for candidate in candidates:
            if http_ok(candidate, app["http_path"]):
                http = True
                open_port = candidate
                break
    elif open_port and app.get("http_path"):
        http = http_ok(open_port, app["http_path"])

    bits = ["process running" if running else "no matching process"]
    if app.get("port"):
        if open_port:
            bits.append(f"port {open_port} open")
        else:
            bits.append(f"port {app['port']} closed")
    if app.get("http_path") and (app["verify"] == "http" or http):
        bits.append(f"HTTP {app['http_path']} {'ok' if http else 'not ready'}")
    return Probe(running, open_port is not None, open_port, http, "; ".join(bits))


def detail_line(app: dict, probe: Probe) -> str:
    bits = []
    if probe.open_port:
        bits.append(f"port {probe.open_port}")
    elif app.get("port"):
        bits.append(f"port {app['port']}")
    bits.append(app["process_label"])
    return " · ".join(bits)


def is_verified(app: dict, probe: Probe) -> bool:
    if app["verify"] == "http":
        return probe.http_ok
    if app["verify"] == "process":
        return probe.running
    return probe.running or probe.port_open or probe.http_ok


def gpu_status() -> tuple[str, str]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result and result.returncode == 0 and result.stdout.strip():
        line = result.stdout.strip().splitlines()[0]
        name, _, util = line.rpartition(",")
        util = util.strip() or "0"
        label = f"GPU {util}%" if util.replace(".", "", 1).isdigit() else f"GPU {util}"
        return label, name.strip() or "NVIDIA GPU"
    cards = []
    drm = Path("/sys/class/drm")
    if drm.is_dir():
        cards = sorted(
            path.name for path in drm.glob("card[0-9]*") if path.is_dir() or path.exists()
        )
        cards = [name for name in cards if name.startswith("card") and "-" not in name]
    if cards:
        return "GPU present", "DRM " + ", ".join(cards)
    return "GPU n/a", "No GPU status available"


def _hwmon_fans() -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    root = Path("/sys/class/hwmon")
    if not root.is_dir():
        return found
    for hw in sorted(root.glob("hwmon*")):
        try:
            chip = (hw / "name").read_text(encoding="utf-8").strip()
        except OSError:
            chip = hw.name
        for fan in sorted(hw.glob("fan*_input")):
            try:
                rpm = int(fan.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            label_file = hw / fan.name.replace("_input", "_label")
            try:
                label = label_file.read_text(encoding="utf-8").strip()
            except OSError:
                label = fan.name.replace("_input", "")
            found.append((chip, label or "fan", rpm))
    return found


def _nvidia_fan() -> tuple[int, str] | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=fan.speed,name", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    speed, _, name = result.stdout.strip().splitlines()[0].partition(",")
    speed = speed.strip()
    if not speed or "N/A" in speed.upper():
        return None
    try:
        percent = int(float(speed))
    except ValueError:
        return None
    return percent, name.strip() or "NVIDIA GPU"


def fan_status() -> tuple[str, str, bool]:
    """CPU fan RPM when the kernel exposes one, otherwise the GPU fan speed."""
    fans = _hwmon_fans()

    def cpuish(item: tuple[str, str, int]) -> bool:
        blob = f"{item[0]} {item[1]}".lower()
        return any(word in blob for word in ("cpu", "processor", "k10", "tctl", "pump"))

    cpu_fans = [item for item in fans if cpuish(item)]
    chosen = cpu_fans[0] if cpu_fans else (max(fans, key=lambda item: item[2]) if fans else None)
    if chosen:
        chip, label, rpm = chosen
        tip = f"{label} · {chip} · {rpm} rpm"
        if len(fans) > 1:
            tip += " · " + ", ".join(f"{lab} {spd} rpm" for _chip, lab, spd in fans)
        return f"Fan {rpm} rpm", tip, rpm > 0
    nvidia = _nvidia_fan()
    if nvidia:
        percent, name = nvidia
        return (
            f"Fan {percent}%",
            f"{name} fan. No CPU fan sensor is exposed under /sys/class/hwmon.",
            percent > 0,
        )
    return "Fan n/a", "No fan sensor under /sys/class/hwmon or nvidia-smi.", False


def telemetry_snapshot(
    ports: set[int] | None = None, apps: list[dict] | None = None
) -> dict:
    import psutil

    if ports is None:
        ports = listening_ports()
    if apps is None:
        apps = default_sequence()
    cpu = psutil.cpu_percent(interval=0.1)
    memory = psutil.virtual_memory()
    gpu_label, gpu_tip = gpu_status()
    fan_label, fan_tip, fan_hot = fan_status()
    pills = []
    for app in apps:
        if not app.get("port"):
            continue
        hot_port = None
        if port_connects(app["port"]) or app["port"] in ports:
            hot_port = app["port"]
        else:
            for alt in app.get("alt_ports") or []:
                if port_connects(alt) or alt in ports:
                    hot_port = alt
                    break
        if hot_port:
            pills.append(
                {
                    "key": app["key"],
                    "label": f"{app['short']} {hot_port}",
                    "hot": True,
                    "tip": "Accepting local connections",
                }
            )
        else:
            pills.append(
                {
                    "key": app["key"],
                    "label": f"{app['short']} {app['port']}",
                    "hot": False,
                    "tip": "Nothing listening on this port",
                }
            )
    return {
        "cpu": f"CPU {cpu:.0f}%",
        "cpu_tip": f"{psutil.cpu_count() or 0} logical CPUs",
        "ram": f"RAM {memory.percent:.0f}%",
        "ram_tip": f"{memory.used / 1024**3:.1f} / {memory.total / 1024**3:.1f} GB",
        "fan": fan_label,
        "fan_tip": fan_tip,
        "fan_hot": fan_hot,
        "gpu": gpu_label,
        "gpu_tip": gpu_tip,
        "ports": pills,
    }


def service_state(unit: str) -> str:
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return "unknown"
    try:
        result = subprocess.run(
            [systemctl, "is-active", unit],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return (result.stdout or result.stderr or "unknown").strip().splitlines()[0]


def command_exists(argv: list[str]) -> bool:
    program = argv[0]
    if os.sep in program:
        path = Path(program)
        return path.is_file() and os.access(path, os.X_OK)
    return shutil.which(program) is not None


def normalize_argv(argv: list[str]) -> list[str]:
    program = argv[0]
    if os.sep not in program:
        found = shutil.which(program)
        if found:
            return [found, *argv[1:]]
    return list(argv)
