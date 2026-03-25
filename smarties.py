#!/usr/bin/env python3
"""
smarties.py - Detect local drives and summarize SMART health status.

Requires: smartmontools (smartctl), root/sudo privileges
"""

import argparse
import re
import subprocess
import sys
from typing import Dict, List, Optional, Tuple


RESET   = "\033[0m"
BOLD    = "\033[1m"
RED     = "\033[31m"
GREEN   = "\033[32m"
YELLOW  = "\033[33m"
CYAN    = "\033[36m"
WHITE   = "\033[37m"
DIM     = "\033[2m"


class DriveInfo(object):
    def __init__(self, device):
        # type: (str) -> None
        self.device = device
        self.drive_type = "Unknown"   # HDD / SSD / NVMe / SAS
        self.model = "Unknown"
        self.serial = "N/A"
        self.capacity = "N/A"
        self.health = "UNKNOWN"
        self.temp_c = None              # type: Optional[int]
        self.power_on_hours = None      # type: Optional[int]
        self.reallocated_sectors = None # type: Optional[int]  ATA only
        self.pending_sectors = None     # type: Optional[int]  ATA only
        self.uncorrectable = None       # type: Optional[int]  ATA/SAS
        self.media_errors = None        # type: Optional[int]  NVMe only
        self.percent_used = None        # type: Optional[int]  NVMe wear
        self.grown_defects = None       # type: Optional[int]  SAS only
        self.ssd_life_remaining = None  # type: Optional[int]  Percent_Life_Remaining / SSD_Life_Left
        self.media_wearout = None       # type: Optional[int]  Media_Wearout_Indicator (normalized 0-100)
        self.error = None               # type: Optional[str]


def run(cmd: List[str]) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError as e:
        return -1, "", str(e)


def check_smartctl() -> bool:
    rc, _, _ = run(["smartctl", "--version"])
    return rc == 0


def scan_drives() -> List[Tuple[str, List[str]]]:
    """Return (display_name, smartctl_args) pairs via smartctl --scan.

    For regular drives:  ("/dev/sda",        ["/dev/sda"])
    For megaraid drives: ("/dev/bus/0 [megaraid,2]", ["/dev/bus/0", "-d", "megaraid,2"])
    """
    rc, stdout, _ = run(["smartctl", "--scan"])
    drives = []
    for line in stdout.splitlines():
        tokens = line.split("#")[0].split()  # strip inline comment
        if not tokens:
            continue
        device = tokens[0]
        # Detect "-d megaraid,N" flag emitted by --scan
        if len(tokens) >= 3 and tokens[1] == "-d" and tokens[2].startswith("megaraid,"):
            display = "{} [{}]".format(device, tokens[2])
            cmd_args = [device, "-d", tokens[2]]
        else:
            display = device
            cmd_args = [device]
        drives.append((display, cmd_args))
    return drives


def parse_ata(info: DriveInfo, stdout: str) -> None:
    """Extract fields from ATA/SATA smartctl output."""
    for line in stdout.splitlines():
        ll = line.lower()

        if line.startswith("Device Model:") or line.startswith("Model Family:") and info.model == "Unknown":
            val = line.split(":", 1)[1].strip()
            if val and info.model == "Unknown":
                info.model = val

        if line.startswith("Device Model:"):
            info.model = line.split(":", 1)[1].strip()

        if line.startswith("Serial Number:"):
            info.serial = line.split(":", 1)[1].strip()

        if line.startswith("User Capacity:"):
            m = re.search(r"\[(.+?)\]", line)
            if m:
                info.capacity = m.group(1)

        if "solid state" in ll or "ssd" in ll or line.startswith("Rotation Rate:") and "solid" in ll:
            info.drive_type = "SSD"

        if line.startswith("Rotation Rate:"):
            val = line.split(":", 1)[1].strip().lower()
            if "solid" in val:
                info.drive_type = "SSD"
            elif re.search(r"\d+\s*rpm", val):
                info.drive_type = "HDD"

        if line.startswith("SMART overall-health self-assessment"):
            info.health = "PASSED" if "PASSED" in line else "FAILED"

        # SMART attribute table columns:
        # ID  NAME  FLAG  VALUE  WORST  THRESH  TYPE  UPDATED  WHEN_FAILED  RAW_VALUE
        # The WHEN_FAILED column ("-" when no failure) must be consumed before RAW_VALUE.
        _ATTR     = r"\s*\d+\s+{name}\s+\S+\s+\d+\s+\d+\s+\d+\s+\S+\s+\S+\s+\S+\s+{raw}"
        # Variant that captures the normalized VALUE column (col 4) instead of RAW_VALUE.
        # Useful when the raw value is a large opaque counter (e.g. Media_Wearout_Indicator).
        _ATTR_VAL = r"\s*\d+\s+{name}\s+\S+\s+(\d+)\s+\d+\s+\d+\s+\S+\s+\S+\s+\S+\s+\d+"

        m = re.match(_ATTR.format(name="Temperature_Celsius", raw=r"(\d+)"), line)
        if m:
            info.temp_c = int(m.group(1))

        if info.temp_c is None:
            m = re.match(_ATTR.format(name="Temperature_Internal", raw=r"(\d+)"), line)
            if m:
                info.temp_c = int(m.group(1))

        # Raw value may be plain digits, comma-grouped (58,332), or
        # time-formatted (2384h+30m+01.235s); capture leading digit run only.
        m = re.match(_ATTR.format(name="Power_On_Hours", raw=r"([\d,]+)"), line)
        if m:
            info.power_on_hours = int(m.group(1).replace(",", ""))

        m = re.match(_ATTR.format(name="Reallocated_Sector_Ct", raw=r"(\d+)"), line)
        if m:
            info.reallocated_sectors = int(m.group(1))

        m = re.match(_ATTR.format(name="Current_Pending_Sector", raw=r"(\d+)"), line)
        if m:
            info.pending_sectors = int(m.group(1))

        m = re.match(_ATTR.format(name="Offline_Uncorrectable", raw=r"(\d+)"), line)
        if m:
            info.uncorrectable = int(m.group(1))

        # SSD wear / life attributes
        # Percent_Life_Remaining / SSD_Life_Left: RAW_VALUE is the life-remaining % directly.
        m = (re.match(_ATTR.format(name="Percent_Life_Remaining", raw=r"(\d+)"), line) or
             re.match(_ATTR.format(name="SSD_Life_Left",           raw=r"(\d+)"), line))
        if m:
            info.ssd_life_remaining = int(m.group(1))

        # Percent_Lifetime_Remain: RAW_VALUE is an opaque internal counter (not a %);
        # the normalized VALUE column (0-100, 100 = new drive) is the useful metric.
        if info.ssd_life_remaining is None:
            m = re.match(_ATTR_VAL.format(name="Percent_Lifetime_Remain"), line)
            if m:
                info.ssd_life_remaining = int(m.group(1))

        # Media_Wearout_Indicator / Wear_Leveling_Count: RAW_VALUE is a large opaque
        # counter; the normalized VALUE column (0-100, 100 = new drive) is the useful
        # metric.  Media_Wearout_Indicator wins if both attributes appear on one drive.
        m = (re.match(_ATTR_VAL.format(name="Media_Wearout_Indicator"), line) or
             re.match(_ATTR_VAL.format(name="Wear_Leveling_Count"),     line))
        if m and info.media_wearout is None:
            info.media_wearout = int(m.group(1))

        # Airflow temp — last-resort fallback
        m = re.match(_ATTR.format(name="Airflow_Temperature_Cel", raw=r"(\d+)"), line)
        if m and info.temp_c is None:
            info.temp_c = int(m.group(1))


def parse_nvme(info: DriveInfo, stdout: str) -> None:
    """Extract fields from NVMe smartctl output."""
    info.drive_type = "NVMe"
    for line in stdout.splitlines():
        if line.startswith("Model Number:"):
            info.model = line.split(":", 1)[1].strip()
        if line.startswith("Serial Number:"):
            info.serial = line.split(":", 1)[1].strip()
        if line.startswith("Total NVM Capacity:"):
            m = re.search(r"\[(.+?)\]", line)
            if m:
                info.capacity = m.group(1)
        if line.startswith("SMART overall-health self-assessment"):
            info.health = "PASSED" if "PASSED" in line else "FAILED"
        if line.startswith("Temperature:"):
            m = re.search(r"(\d+)\s+Celsius", line)
            if m:
                info.temp_c = int(m.group(1))
        if line.startswith("Power On Hours:"):
            m = re.search(r"([\d,]+)", line)
            if m:
                info.power_on_hours = int(m.group(1).replace(",", ""))
        if line.startswith("Media and Data Integrity Errors:"):
            m = re.search(r"(\d+)", line)
            if m:
                info.media_errors = int(m.group(1))
        if line.startswith("Percentage Used:"):
            m = re.search(r"(\d+)", line)
            if m:
                info.percent_used = int(m.group(1))


def parse_sas(info: DriveInfo, stdout: str) -> None:
    """Extract fields from SAS/SCSI smartctl output."""
    info.drive_type = "SAS"
    vendor = ""
    product = ""
    found_error_table = False
    total_uncorrected = 0

    for line in stdout.splitlines():
        if line.startswith("Vendor:"):
            vendor = line.split(":", 1)[1].strip()

        if line.startswith("Product:"):
            product = line.split(":", 1)[1].strip()

        if line.startswith("Serial number:"):
            info.serial = line.split(":", 1)[1].strip()

        if line.startswith("User Capacity:"):
            m = re.search(r"\[(.+?)\]", line)
            if m:
                info.capacity = m.group(1)

        if line.startswith("Rotation Rate:"):
            val = line.split(":", 1)[1].strip().lower()
            if "solid" in val:
                info.drive_type = "SAS SSD"
            # else stays "SAS" (rotational)

        if line.startswith("SMART Health Status:"):
            status = line.split(":", 1)[1].strip().upper()
            info.health = "PASSED" if status == "OK" else "FAILED"

        if line.startswith("Current Drive Temperature:"):
            m = re.search(r"(\d+)\s*C", line)
            if m:
                info.temp_c = int(m.group(1))

        if line.startswith("Accumulated power on time, hours:minutes"):
            m = re.search(r"(\d+):\d+", line)
            if m:
                info.power_on_hours = int(m.group(1))

        if line.startswith("Elements in grown defect list:"):
            m = re.search(r"(\d+)", line)
            if m:
                info.grown_defects = int(m.group(1))

        # Dell/OEM NVMe drives attached via SAS HBA report endurance this way.
        if line.startswith("Percentage used endurance indicator:"):
            m = re.search(r"(\d+)", line)
            if m:
                info.percent_used = int(m.group(1))

        # Error counter table: last column is total uncorrected errors
        # e.g. "read:   0   1616   0   1616   28453418   1055548.159   3"
        m = re.match(
            r"\s*(?:read|write|verify):\s+\d+\s+\d+\s+\d+\s+\d+\s+\d+\s+[\d.]+\s+(\d+)",
            line,
        )
        if m:
            found_error_table = True
            total_uncorrected += int(m.group(1))

    if vendor and product:
        info.model = "{} {}".format(vendor, product)
    elif product:
        info.model = product

    # Dell/OEM NVMe drives surfaced through a SAS HBA identify themselves with
    # "Vendor: NVMe".  Rotation rate is already "Solid State Device" so
    # drive_type was set to "SAS SSD"; correct it to "NVMe".
    if vendor.upper() == "NVME":
        info.drive_type = "NVMe"

    if found_error_table:
        info.uncorrectable = total_uncorrected


def query_drive(display_name: str, cmd_args: List[str]) -> Optional[DriveInfo]:
    info = DriveInfo(device=display_name)

    rc, stdout, stderr = run(["smartctl", "-i", "-H", "-A"] + cmd_args)

    if rc == -1:
        info.error = "smartctl not found"
        return info

    # Silently skip devices that smartctl cannot open (e.g. a raw HBA path
    # that requires "-d megaraid,N" but was listed without it, or a phantom
    # /dev/bus/0 entry whose slot is already claimed by a megaraid entry).
    # The failure line looks like:
    #   "Smartctl open device: /dev/sda failed: DELL or MegaRaid controller ..."
    if "Smartctl open device:" in stdout and " failed:" in stdout:
        return None

    # Permission denied or no SMART support
    if rc & 1:  # bit 0: command line parse error
        info.error = stderr.strip().splitlines()[0] if stderr.strip() else "Error"
        return info

    # Detect protocol — NVMe, SAS/SCSI, or ATA
    # "Model Number:" and "NVMe Version:" only appear in true NVMe output.
    # Avoid matching "Vendor: NVMe" which Dell/OEM SAS-attached NVMe drives emit.
    is_nvme = "Model Number:" in stdout or "NVMe Version:" in stdout
    # SAS uses "SMART Health Status:" while ATA uses "SMART overall-health"
    is_sas = "SMART Health Status:" in stdout

    if is_nvme:
        parse_nvme(info, stdout)
    elif is_sas:
        parse_sas(info, stdout)
    else:
        parse_ata(info, stdout)

    return info


def health_color(health: str) -> str:
    if health == "PASSED":
        return f"{GREEN}{health}{RESET}"
    if health == "FAILED":
        return f"{RED}{BOLD}{health}{RESET}"
    return f"{YELLOW}{health}{RESET}"


def temp_color(temp: Optional[int]) -> str:
    if temp is None:
        return f"{DIM}N/A{RESET}"
    if temp >= 60:
        return f"{RED}{temp}°C{RESET}"
    if temp >= 45:
        return f"{YELLOW}{temp}°C{RESET}"
    return f"{GREEN}{temp}°C{RESET}"


def hours_fmt(hours: Optional[int]) -> str:
    if hours is None:
        return "N/A"
    days = hours // 24
    if days >= 365:
        return f"{days // 365}y {(days % 365) // 30}mo"
    if days >= 30:
        return f"{days // 30}mo {days % 30}d"
    return f"{days}d {hours % 24}h"


def life_pct(info: DriveInfo) -> Optional[int]:
    """Return a unified life remaining percentage (100 = new, 0 = fully worn) or None.

    Source priority:
      1. percent_used       (NVMe)  — wear %; invert to life: 100 - value.
      2. ssd_life_remaining (ATA)   — already life remaining; use directly.
      3. media_wearout      (ATA)   — normalized 0-100 where 100 = new;
                                      use directly as life remaining.
    """
    if info.percent_used is not None:
        return 100 - info.percent_used
    if info.ssd_life_remaining is not None:
        return info.ssd_life_remaining
    if info.media_wearout is not None:
        return info.media_wearout
    return None


def life_color(pct: Optional[int]) -> str:
    if pct is None:
        return f"{DIM}N/A{RESET}"
    if pct <= 10:
        return f"{RED}{pct}%{RESET}"
    if pct <= 30:
        return f"{YELLOW}{pct}%{RESET}"
    return f"{DIM}{pct}%{RESET}"


def type_color(drive_type: str) -> str:
    colors = {"HDD": CYAN, "SSD": WHITE, "NVMe": BOLD, "SAS": CYAN, "SAS SSD": WHITE}
    c = colors.get(drive_type, "")
    return f"{c}{drive_type}{RESET}"


def format_row(info: DriveInfo, col_widths: dict) -> str:
    dev   = f"{BOLD}{info.device:<{col_widths['device']}}{RESET}"
    dtype = type_color(info.drive_type) + " " * (col_widths['type'] - len(info.drive_type))
    model  = f"{info.model:<{col_widths['model']}}"
    serial = f"{info.serial:<{col_widths['serial']}}"
    cap   = f"{info.capacity:<{col_widths['capacity']}}"
    health = health_color(info.health)
    # Pad health accounting for escape codes (health word is at most 7 chars)
    health_pad = col_widths['health'] - len(info.health)
    health = health + " " * health_pad

    temp  = temp_color(info.temp_c)
    temp_raw = f"{info.temp_c}°C" if info.temp_c is not None else "N/A"
    temp_pad = col_widths['temp'] - len(temp_raw)
    temp = temp + " " * temp_pad

    lp = life_pct(info)
    life = life_color(lp)
    life_raw = f"{lp}%" if lp is not None else "N/A"
    life_pad = col_widths['life'] - len(life_raw)
    life = life + " " * life_pad

    poh   = f"{hours_fmt(info.power_on_hours):<{col_widths['poh']}}"

    # Extra fields column
    extras = []
    if info.reallocated_sectors is not None:
        color = RED if info.reallocated_sectors > 0 else DIM
        extras.append(f"Realloc:{color}{info.reallocated_sectors}{RESET}")
    if info.pending_sectors is not None:
        color = RED if info.pending_sectors > 0 else DIM
        extras.append(f"Pending:{color}{info.pending_sectors}{RESET}")
    if info.uncorrectable is not None:
        color = RED if info.uncorrectable > 0 else DIM
        extras.append(f"Uncorr:{color}{info.uncorrectable}{RESET}")
    if info.media_errors is not None:
        color = RED if info.media_errors > 0 else DIM
        extras.append(f"MediaErr:{color}{info.media_errors}{RESET}")
    if info.grown_defects is not None:
        color = RED if info.grown_defects > 0 else DIM
        extras.append(f"Grown:{color}{info.grown_defects}{RESET}")

    extra_str = "  ".join(extras) if extras else f"{DIM}-{RESET}"

    if info.error:
        return f"{dev}  {dtype}  {DIM}{info.error}{RESET}"

    return f"{dev}  {dtype}  {model}  {serial}  {cap}  {health}  {temp}  {life}  {poh}  {extra_str}"


def print_header(col_widths: dict) -> None:
    sep = f"{DIM}"
    dev   = f"{'DEVICE':<{col_widths['device']}}"
    dtype = f"{'TYPE':<{col_widths['type']}}"
    model  = f"{'MODEL':<{col_widths['model']}}"
    serial = f"{'SERIAL':<{col_widths['serial']}}"
    cap    = f"{'CAPACITY':<{col_widths['capacity']}}"
    health = f"{'HEALTH':<{col_widths['health']}}"
    temp   = f"{'TEMP':<{col_widths['temp']}}"
    life   = f"{'LIFE':<{col_widths['life']}}"
    poh    = f"{'POWER-ON':<{col_widths['poh']}}"
    extra  = "ATTRIBUTES"
    print(f"{BOLD}{dev}  {dtype}  {model}  {serial}  {cap}  {health}  {temp}  {life}  {poh}  {extra}{RESET}")
    total = (col_widths['device'] + col_widths['type'] + col_widths['model'] +
             col_widths['serial'] + col_widths['capacity'] + col_widths['health'] +
             col_widths['temp'] + col_widths['life'] + col_widths['poh'] +
             len("ATTRIBUTES") + 18)
    print(f"{DIM}{'-' * total}{RESET}")


def compute_widths(drives: List[DriveInfo]) -> Dict[str, int]:
    return {
        "device":   max(6,  max(len(d.device)   for d in drives)),
        "type":     max(4,  max(len(d.drive_type) for d in drives)),
        "model":    max(5,  max(len(d.model)     for d in drives)),
        "serial":   max(6,  max(len(d.serial)    for d in drives)),
        "capacity": max(8,  max(len(d.capacity)  for d in drives)),
        "health":   max(6,  max(len(d.health)    for d in drives)),
        "temp":     max(4,  max(len(f"{d.temp_c}°C") if d.temp_c else 3 for d in drives)),
        "life":     max(4,  max(len(f"{life_pct(d)}%") if life_pct(d) is not None else 3 for d in drives)),
        "poh":      max(8,  max(len(hours_fmt(d.power_on_hours)) for d in drives)),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detect local drives and summarize SMART health status."
    )
    parser.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Suppress all output except drive data rows (no header, footer, or status messages).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    quiet = args.quiet

    if not check_smartctl():
        print(f"{RED}Error:{RESET} 'smartctl' not found. Install smartmontools:", file=sys.stderr)
        print("  Debian/Ubuntu: sudo apt install smartmontools", file=sys.stderr)
        print("  RHEL/Fedora:   sudo dnf install smartmontools", file=sys.stderr)
        sys.exit(1)

    if not quiet:
        print(f"{DIM}Scanning for drives...{RESET}", flush=True)
    devices = scan_drives()

    if not devices:
        if not quiet:
            print(f"{YELLOW}No drives found.{RESET} Try running with sudo.")
        sys.exit(0)

    if not quiet:
        print(f"{DIM}Found {len(devices)} device(s). Querying SMART data...{RESET}\n", flush=True)

    raw_drives = [d for d in (query_drive(name, args) for name, args in devices) if d is not None]

    # Deduplicate by serial number: keep the first occurrence of each serial,
    # skip subsequent entries with the same serial (e.g. /dev/sda and
    # /dev/bus/0 -d megaraid,N pointing at the same physical drive).
    seen_serials = set()  # type: set
    drives = []
    for d in raw_drives:
        key = d.serial if d.serial and d.serial != "N/A" else None
        if key is not None and key in seen_serials:
            continue
        if key is not None:
            seen_serials.add(key)
        drives.append(d)

    widths = compute_widths(drives)
    if not quiet:
        print_header(widths)
    for info in drives:
        print(format_row(info, widths))

    if quiet:
        return

    print()

    # Summary footer
    failed = [d for d in drives if d.health == "FAILED"]
    unknown = [d for d in drives if d.health == "UNKNOWN" and not d.error]
    errors  = [d for d in drives if d.error]

    if failed:
        print(f"{RED}{BOLD}WARNING: {len(failed)} drive(s) report SMART FAILURE:{RESET}")
        for d in failed:
            print(f"  {RED}{d.device} — {d.model}{RESET}")
    if unknown:
        print(f"{YELLOW}Note: {len(unknown)} drive(s) returned UNKNOWN health status.{RESET}")
    if errors:
        print(f"{YELLOW}Note: {len(errors)} device(s) could not be queried (try running with sudo).{RESET}")
    if not failed and not unknown and not errors:
        print(f"{GREEN}All {len(drives)} drive(s) report SMART health: PASSED{RESET}")


if __name__ == "__main__":
    main()
