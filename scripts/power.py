"""One read-only macOS snapshot. Only expose selected numeric fields."""
import json
import plistlib
import subprocess
import sys


def system_watts(entries):
    for entry in entries:
        value = entry.get("PowerTelemetryData", {}).get("SystemLoad")
        if type(value) is int and 0 < value < 1000000:
            return value / 1000
    return None


def snapshot():
    try:
        raw = subprocess.check_output(
            ["/usr/sbin/ioreg", "-arc", "AppleSmartBattery"], timeout=3, stderr=subprocess.DEVNULL)
        watts = system_watts(plistlib.loads(raw))
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException, AttributeError, TypeError):
        watts = None
    try:
        pressure = int(subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
            timeout=3, stderr=subprocess.DEVNULL))
    except (OSError, subprocess.SubprocessError, ValueError):
        pressure = None
    return {"system_watts": watts, "memory_pressure": pressure}


if __name__ == "__main__":
    result = snapshot()
    print(json.dumps(result, indent=2))
    sys.exit(1 if None in result.values() else 0)
