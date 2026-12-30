"""Hardware detection for Zenzlai.

Author: Zenzlawi

detect() describes the machine: system, processor, memory, graphics chip and
the memory budgets the model engine can use. It only asks the operating
system; it never loads a model and never puts any work on the graphics chip.
Every probe is guarded: a failure falls back to "none" / "cpu" and adds a
plain sentence to the "notes" list. detect() never raises.

Set LOCALAI_FORCE_PROFILE to the path of a profile file (or to a name looked up in
LOCALAI_PROFILES_DIR), to pretend to be another machine (used by tests and previews).
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIB = 1024 * 1024
# Test profiles are not shipped; tests point LOCALAI_PROFILES_DIR at their own folder.
PROFILES_DIR = Path(os.environ.get("LOCALAI_PROFILES_DIR") or Path(__file__).resolve().parent / "profiles")

# ---------------------------------------------------------------------------
# Budget rules (pure functions, shared by detect() and the shipped profiles)
# ---------------------------------------------------------------------------

# Discrete graphics card: the Windows desktop, the browser and other apps keep
# some graphics memory for themselves (about 1.5 GB on the reference PC with
# a normal desktop). We keep 1 GB, or 6 % on large cards, aside.
DESKTOP_VRAM_RESERVE_MB = 1024
DESKTOP_VRAM_RESERVE_FRACTION = 0.06

# System memory left to the operating system and other apps (browser, this
# app, the voice model) when model weights spill into normal memory.
OS_RAM_RESERVE_MB = 4096
OS_RAM_RESERVE_FRACTION = 0.30

# A graphics adapter with less dedicated memory than this is treated as an
# integrated chip that borrows normal memory (Intel UHD / Iris / Arc
# integrated, small AMD APUs): we run on the processor instead.
INTEGRATED_VRAM_MAX_MB = 2048

# Apple Silicon (unified memory).
#
# Metal only lets the graphics side keep part of the unified memory resident:
# MTLDevice.recommendedMaxWorkingSetSize. Apple does not document the rule.
# What we found (checked 2026-11-27):
#   - techobsessed.net/2023/12/increasing-ram-available-to-gpu-on-apple-silicon-macs-for-running-large-language-models/
#     (quoted by search results; the page itself did not load when checked):
#     two thirds of RAM on machines with up to 36 GB, three quarters above.
#   - pixelesque.net/other/snippets/macos/changing-mac-unified-memory-gpu-limit/ :
#     "around 66-75%" of RAM, the ratio depending on the amount of memory.
#   - github.com/ggml-org/llama.cpp/issues/1730 : an M1 Ultra log shows
#     recommendedMaxWorkingSetSize = 98304 MB (75 % of 128 GB, assuming a
#     128 GB machine; the post does not say).
#   - modelpiper.com/blog/iogpu-wired-limit-mb-mac : measured 26,800,603,136
#     bytes (78 %) on a 32 GB M2 Max under macOS 26.
# The sources disagree for small machines, so we use the conservative rule:
# 2/3 of RAM up to 36 GB, 3/4 above. If the user raised the limit with
# `sudo sysctl iogpu.wired_limit_mb=N` (macOS 14+; macOS 13 used
# debug.iogpu.wired_limit, in bytes), that value is used instead.
# A value of 0 means "system default".
APPLE_SMALL_RAM_MAX_MB = 36 * 1024
APPLE_SMALL_FRACTION = 2 / 3
APPLE_LARGE_FRACTION = 3 / 4
APPLE_METAL_RESERVE_MB = 512


def nvidia_gpu_budget(vram_mb: int) -> int:
    """Graphics memory a model may use on a discrete card."""
    if vram_mb <= 0:
        return 0
    reserve = max(DESKTOP_VRAM_RESERVE_MB, int(vram_mb * DESKTOP_VRAM_RESERVE_FRACTION))
    return max(0, vram_mb - reserve)


def discrete_ram_budget(ram_mb: int) -> int:
    """Normal memory that may additionally hold model weights (slower)."""
    if ram_mb <= 0:
        return 0
    reserve = max(OS_RAM_RESERVE_MB, int(ram_mb * OS_RAM_RESERVE_FRACTION))
    return max(0, ram_mb - reserve)


def apple_metal_limit(ram_mb: int, wired_limit_mb: int | None = None) -> int:
    """Default Metal working-set limit for this much unified memory."""
    if wired_limit_mb and wired_limit_mb > 0:
        return min(int(wired_limit_mb), ram_mb)
    fraction = APPLE_SMALL_FRACTION if ram_mb <= APPLE_SMALL_RAM_MAX_MB else APPLE_LARGE_FRACTION
    return int(ram_mb * fraction)


def apple_gpu_budget(ram_mb: int, wired_limit_mb: int | None = None) -> int:
    return max(0, apple_metal_limit(ram_mb, wired_limit_mb) - APPLE_METAL_RESERVE_MB)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _run(cmd: list[str], timeout: float = 15) -> str | None:
    """Run a short read-only command and return its stdout, or None."""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace", **kwargs)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def _arch() -> str:
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        # A Python running under Rosetta reports x86_64 on an Apple chip.
        if machine in ("arm64", "aarch64") or _sysctl("hw.optional.arm64") == "1":
            return "arm64"
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def _disk(data_root: Path | None) -> dict:
    target = Path(data_root) if data_root else Path.home()
    probe = target
    try:
        probe = probe.expanduser().resolve()
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        free_mb = shutil.disk_usage(probe).free // MIB
    except OSError:
        free_mb = 0
    return {"path": str(target), "free_mb": int(free_mb)}


def _empty_profile(data_root: Path | None) -> dict:
    return {
        "os": "macos" if sys.platform == "darwin" else "windows",
        "os_version": "",
        "arch": "x64",
        "cpu": {"name": "", "physical_cores": os.cpu_count() or 1,
                "logical_cores": os.cpu_count() or 1, "performance_cores": None},
        "ram_mb": 0,
        "gpu": {"vendor": "none", "name": "", "vram_mb": 0, "unified": False},
        "backend": "cpu",
        "gpu_budget_mb": 0,
        "ram_budget_mb": 0,
        "disk": _disk(data_root),
        "forced": False,
        "notes": [],
    }


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

def _win_memory_status():
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    return status


def _win_physical_cores() -> int | None:
    """Count processor cores with GetLogicalProcessorInformationEx."""
    import ctypes
    from ctypes import wintypes

    relation_processor_core = 0
    kernel32 = ctypes.windll.kernel32
    length = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(length))
    if length.value == 0:
        return None
    buf = ctypes.create_string_buffer(length.value)
    if not kernel32.GetLogicalProcessorInformationEx(relation_processor_core, buf, ctypes.byref(length)):
        return None
    count, offset = 0, 0
    while offset < length.value:
        # Each record starts with Relationship (DWORD) and Size (DWORD).
        size = int.from_bytes(buf.raw[offset + 4:offset + 8], "little")
        if size <= 0:
            break
        count += 1
        offset += size
    return count or None


def _win_cpu_name() -> str:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()


def _find_nvidia_smi() -> str | None:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    candidates = [
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _nvidia_query(fields: str) -> list[list[str]] | None:
    smi = _find_nvidia_smi()
    if not smi:
        return None
    out = _run([smi, f"--query-gpu={fields}", "--format=csv,noheader,nounits"], timeout=10)
    if not out:
        return None
    rows = [[c.strip() for c in line.split(",")] for line in out.splitlines() if line.strip()]
    return rows or None


def _nvidia_gpu() -> dict | None:
    rows = _nvidia_query("name,memory.total")
    if not rows:
        return None
    best = None
    for row in rows:
        try:
            name, total = row[0], int(float(row[1]))
        except (IndexError, ValueError):
            continue
        if best is None or total > best["vram_mb"]:
            best = {"vendor": "nvidia", "name": name, "vram_mb": total, "unified": False}
    return best


_VENDOR_IDS = {"10de": "nvidia", "1002": "amd", "1022": "amd", "8086": "intel"}


def _vendor_from(name: str, pnp: str) -> str | None:
    m = re.search(r"VEN_([0-9A-Fa-f]{4})", pnp or "")
    if m and m.group(1).lower() in _VENDOR_IDS:
        return _VENDOR_IDS[m.group(1).lower()]
    low = (name or "").lower()
    if "nvidia" in low or "geforce" in low or "quadro" in low:
        return "nvidia"
    if "amd" in low or "radeon" in low:
        return "amd"
    if "intel" in low:
        return "intel"
    return None


def _win_registry_adapter_memory() -> dict[str, int]:
    """Dedicated memory per adapter name, from the display class registry key.

    Win32_VideoController.AdapterRAM is a 32-bit value and stops at 4 GB, so
    we read HardwareInformation.qwMemorySize (64-bit, written by current AMD,
    Intel and NVIDIA drivers) and fall back to HardwareInformation.MemorySize.
    Keys are matched to live adapters by their DriverDesc name.
    """
    import winreg
    result: dict[str, int] = {}
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as cls:
        index = 0
        while True:
            try:
                sub = winreg.EnumKey(cls, index)
            except OSError:
                break
            index += 1
            if not sub.isdigit():
                continue
            try:
                with winreg.OpenKey(cls, sub) as key:
                    desc = str(winreg.QueryValueEx(key, "DriverDesc")[0]).strip()
                    size = None
                    for value_name in ("HardwareInformation.qwMemorySize",
                                       "HardwareInformation.MemorySize"):
                        try:
                            raw = winreg.QueryValueEx(key, value_name)[0]
                        except OSError:
                            continue
                        if isinstance(raw, (bytes, bytearray)):
                            raw = int.from_bytes(raw[:8], "little")
                        if isinstance(raw, int) and raw > 0:
                            size = raw
                            break
            except OSError:
                continue
            if size:
                result[desc] = max(result.get(desc, 0), int(size // MIB))
    return result


def _win_video_controllers() -> list[dict]:
    """Live display adapters from Win32_VideoController (PowerShell CIM)."""
    script = ("Get-CimInstance Win32_VideoController | "
              "Select-Object Name,AdapterRAM,PNPDeviceID | ConvertTo-Json -Compress")
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
    if not out or not out.strip():
        return []
    data = json.loads(out)
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)]


def _win_other_gpu(notes: list[str]) -> dict | None:
    """Best AMD / Intel / NVIDIA adapter found without nvidia-smi."""
    try:
        controllers = _win_video_controllers()
    except (ValueError, OSError):
        controllers = []
    if not controllers:
        notes.append("Could not list the graphics adapters.")
        return None
    try:
        reg_mem = _win_registry_adapter_memory()
    except OSError:
        reg_mem = {}
        notes.append("Could not read the graphics memory size from the registry.")
    best = None
    for ctrl in controllers:
        name = str(ctrl.get("Name") or "").strip()
        vendor = _vendor_from(name, str(ctrl.get("PNPDeviceID") or ""))
        if vendor is None:
            continue  # basic display driver, remote desktop, virtual adapters
        vram = reg_mem.get(name)
        if not vram:
            try:
                vram = int(ctrl.get("AdapterRAM") or 0) // MIB  # capped at 4 GB
            except (TypeError, ValueError):
                vram = 0
            if vram:
                notes.append(f"Graphics memory for {name} read from a source capped at 4 GB.")
        gpu = {"vendor": vendor, "name": name, "vram_mb": int(vram or 0), "unified": False}
        if best is None or gpu["vram_mb"] > best["vram_mb"]:
            best = gpu
    return best


def _detect_windows(hw: dict) -> None:
    notes = hw["notes"]
    hw["os"] = "windows"
    hw["os_version"] = f"Windows {platform.release()} ({platform.version()})"
    hw["arch"] = _arch()
    try:
        hw["cpu"]["name"] = _win_cpu_name()
    except OSError:
        hw["cpu"]["name"] = platform.processor() or "Unknown processor"
    try:
        cores = _win_physical_cores()
        if cores:
            hw["cpu"]["physical_cores"] = cores
    except (OSError, AttributeError):
        notes.append("Could not count the processor cores.")
    try:
        hw["ram_mb"] = int(_win_memory_status().ullTotalPhys // MIB)
    except (OSError, AttributeError):
        notes.append("Could not read the memory size.")

    gpu = _nvidia_gpu()
    if gpu is None:
        gpu = _win_other_gpu(notes)
    if gpu is None:
        hw["gpu"] = {"vendor": "none", "name": "", "vram_mb": 0, "unified": False}
    else:
        hw["gpu"] = gpu
    _apply_discrete_budgets(hw)


def _apply_discrete_budgets(hw: dict) -> None:
    gpu = hw["gpu"]
    hw["ram_budget_mb"] = discrete_ram_budget(hw["ram_mb"])
    if gpu["vendor"] == "none":
        hw["backend"], hw["gpu_budget_mb"] = "cpu", 0
        hw["notes"].append("No suitable graphics card found; models will run on the processor.")
        return
    if gpu["vram_mb"] < INTEGRATED_VRAM_MAX_MB:
        gpu["unified"] = True
        hw["backend"], hw["gpu_budget_mb"] = "cpu", 0
        hw["notes"].append("Integrated graphics share normal memory; models will run on the processor.")
        return
    hw["backend"] = "cuda" if gpu["vendor"] == "nvidia" else "vulkan"
    hw["gpu_budget_mb"] = nvidia_gpu_budget(gpu["vram_mb"])


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------

def _sysctl(name: str) -> str | None:
    out = _run(["/usr/sbin/sysctl", "-n", name], timeout=5)
    if out is None:
        return None
    out = out.strip()
    return out or None


def _sysctl_int(name: str) -> int | None:
    value = _sysctl(name)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _mac_wired_limit_mb() -> int | None:
    """User-raised Metal limit, or None when the system default applies."""
    value = _sysctl_int("iogpu.wired_limit_mb")  # macOS 14 and later, MB
    if value and value > 0:
        return value
    value = _sysctl_int("debug.iogpu.wired_limit")  # macOS 13, bytes
    if value and value > 0:
        return value // MIB
    return None


def _detect_macos(hw: dict) -> None:
    notes = hw["notes"]
    hw["os"] = "macos"
    hw["os_version"] = f"macOS {platform.mac_ver()[0] or platform.release()}"
    hw["arch"] = _arch()
    brand = _sysctl("machdep.cpu.brand_string") or "Unknown processor"
    hw["cpu"]["name"] = brand
    hw["cpu"]["physical_cores"] = _sysctl_int("hw.physicalcpu") or hw["cpu"]["physical_cores"]
    hw["cpu"]["logical_cores"] = _sysctl_int("hw.logicalcpu") or hw["cpu"]["logical_cores"]
    memsize = _sysctl_int("hw.memsize")
    if memsize:
        hw["ram_mb"] = memsize // MIB
    else:
        notes.append("Could not read the memory size.")

    if hw["arch"] != "arm64":
        hw["gpu"] = {"vendor": "none", "name": "", "vram_mb": 0, "unified": False}
        hw["backend"], hw["gpu_budget_mb"] = "cpu", 0
        hw["ram_budget_mb"] = discrete_ram_budget(hw["ram_mb"])
        notes.append("This Mac has an Intel processor; only Apple Silicon Macs are supported.")
        return

    # hw.perflevel0 = performance cores on Apple Silicon (macOS 12+).
    hw["cpu"]["performance_cores"] = _sysctl_int("hw.perflevel0.physicalcpu")
    wired = _mac_wired_limit_mb()
    if wired:
        notes.append(f"The graphics memory limit was raised by hand to {wired} MB.")
    hw["gpu"] = {"vendor": "apple", "name": brand, "vram_mb": hw["ram_mb"], "unified": True}
    hw["backend"] = "metal"
    hw["gpu_budget_mb"] = apple_gpu_budget(hw["ram_mb"], wired)
    hw["ram_budget_mb"] = 0  # the graphics budget already comes out of RAM


# ---------------------------------------------------------------------------
# Forced profiles
# ---------------------------------------------------------------------------

def _profile_path(value: str) -> Path:
    if value.lower().endswith(".json") or "/" in value or "\\" in value:
        return Path(value).expanduser()
    return PROFILES_DIR / f"{value}.json"


def load_profile(value: str, data_root: Path | None = None) -> dict:
    """Load a forced hardware profile (raises on a missing or bad file)."""
    data = json.loads(_profile_path(value).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("profile is not a JSON object")
    data["forced"] = True
    data["disk"] = _disk(data_root)
    data.setdefault("notes", [])
    return data


def _forced_name() -> str | None:
    value = os.environ.get("LOCALAI_FORCE_PROFILE", "").strip()
    return value or None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def detect(data_root: Path | None = None) -> dict:
    """Describe this machine (see the hardware profile contract)."""
    forced = _forced_name()
    if forced:
        try:
            return load_profile(forced, data_root)
        except (OSError, ValueError) as exc:
            hw = _empty_profile(data_root)
            hw["notes"].append(f"Could not load the test profile {forced!r} ({exc}); using real detection.")
    else:
        hw = _empty_profile(data_root)
    try:
        if sys.platform == "darwin":
            _detect_macos(hw)
        elif sys.platform == "win32":
            _detect_windows(hw)
        else:
            hw["notes"].append("This system is not supported; using the processor only.")
    except Exception as exc:  # never let detection crash the app
        hw["notes"].append(f"Hardware detection stopped early: {exc}")
        if hw["gpu"].get("vendor") == "none":
            hw["backend"], hw["gpu_budget_mb"] = "cpu", 0
    return hw


def _pressure_from_load(percent_used: float) -> str:
    if percent_used >= 95:
        return "critical"
    if percent_used >= 85:
        return "warn"
    return "normal"


def _mac_ram_free_mb() -> int | None:
    out = _run(["/usr/bin/vm_stat"], timeout=5)
    if not out:
        return None
    page = 16384
    m = re.search(r"page size of (\d+) bytes", out)
    if m:
        page = int(m.group(1))
    pages = 0
    for label in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
        m = re.search(rf"{label}:\s+(\d+)", out)
        if m:
            pages += int(m.group(1))
    return pages * page // MIB


def live_memory() -> dict:
    """Free memory right now, and how much normal memory there is ("ram_mb", None when not read). Cheap enough to call every second."""
    forced = _forced_name()
    if forced:
        try:
            prof = load_profile(forced)
        except (OSError, ValueError):
            prof = None
        if prof:
            gpu = prof.get("gpu", {})
            vram_free = None
            if gpu.get("vendor") not in (None, "none", "apple") and not gpu.get("unified"):
                vram_free = int(gpu.get("vram_mb", 0) * 0.9)
            return {"vram_free_mb": vram_free,
                    "ram_free_mb": int(prof.get("ram_mb", 0) * 0.5),
                    "pressure": "normal", "ram_mb": int(prof.get("ram_mb", 0))}
    result = {"vram_free_mb": None, "ram_free_mb": 0, "pressure": None, "ram_mb": None}
    try:
        if sys.platform == "win32":
            status = _win_memory_status()
            result["ram_free_mb"] = int(status.ullAvailPhys // MIB)
            result["ram_mb"] = int(status.ullTotalPhys // MIB)
            result["pressure"] = _pressure_from_load(status.dwMemoryLoad)
            rows = _nvidia_query("memory.free")
            if rows:
                result["vram_free_mb"] = max(int(float(r[0])) for r in rows)
        elif sys.platform == "darwin":
            free = _mac_ram_free_mb()
            if free is not None:
                result["ram_free_mb"] = free
            level = _sysctl_int("kern.memorystatus_vm_pressure_level")
            result["pressure"] = {1: "normal", 2: "warn", 4: "critical"}.get(level)
    except Exception:
        pass
    return result


if __name__ == "__main__":
    print(json.dumps(detect(), indent=1))
