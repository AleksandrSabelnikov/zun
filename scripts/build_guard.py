"""Run one ZUN build/test process group in short bursts on Apple Silicon."""
import ctypes as c
import math
import os
from pathlib import Path
import runpy
import signal
import struct
import subprocess
import sys
import time

snapshot = runpy.run_path(str(Path(__file__).with_name("power.py")))["snapshot"]
lib = c.CDLL(None)


def pressure():
    level = c.c_int()
    size = c.c_size_t(c.sizeof(level))
    if lib.sysctlbyname(b"kern.memorystatus_vm_pressure_level", c.byref(level), c.byref(size), None, 0):
        raise RuntimeError("memory pressure unavailable")
    return level.value


class Sensors:
    def __init__(self):
        self.io = c.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self.io.IOServiceMatching.restype = c.c_void_p
        svc = self.io.IOServiceGetMatchingService(0, c.c_void_p(self.io.IOServiceMatching(b"AppleSMC")))
        if not svc:
            raise RuntimeError("no AppleSMC")
        self.conn = c.c_uint()
        try:
            if self.io.IOServiceOpen(svc, c.c_uint.in_dll(lib, "mach_task_self_"), 0, c.byref(self.conn)):
                raise RuntimeError("SMC unavailable")
        finally:
            self.io.IOObjectRelease(svc)
        self.requests = []
        self.power_request = None
        try:
            self.requests = [self.request(k) for k in (b"Tp00", b"Tp04", b"Tp0m", b"Tg0a", b"F0Ac", b"F1Ac")]
            try:
                self.power_request = self.request(b"PSTR")
            except RuntimeError:
                pass  # Some machines only expose battery telemetry.
        except BaseException:
            self.close()
            raise

    def close(self):
        self.io.IOServiceClose(self.conn)

    def request(self, key):
        request = bytearray(80)
        request[:4] = key[::-1]
        info = self.read(request, 9)
        if info[32:36][::-1] != b"flt " or int.from_bytes(info[28:32], "little") != 4:
            raise RuntimeError("unsupported SMC reading")
        request[28:40] = info[28:40]
        return request

    def system_power(self, battery):
        values = [battery]
        if self.power_request is not None:
            try:
                values.append(struct.unpack_from("<f", self.read(self.power_request, 5), 48)[0])
            except RuntimeError:
                pass
        valid = [v for v in values if v is not None and math.isfinite(v) and v > 0]
        if not valid:
            raise RuntimeError("missing system power reading")
        return max(valid)

    def read(self, request, command):
        request[42] = command
        buf, length = c.create_string_buffer(80), c.c_size_t(80)
        rc = self.io.IOConnectCallStructMethod(self.conn, 2, bytes(request), 80, buf, c.byref(length))
        if rc or length.value != 80 or buf.raw[40]:
            raise RuntimeError("SMC read failed")
        return buf.raw

    def sample(self):
        values = [struct.unpack_from("<f", self.read(r, 5), 48)[0] for r in self.requests]
        if not all(0 < x < 125 for x in values[:4]) or not all(0 <= x < 10000 for x in values[4:]):
            raise RuntimeError("invalid SMC reading")
        return max(values[:4]), max(values[4:])


def battery_watts():
    data = snapshot()
    if data["memory_pressure"] != 1:
        raise RuntimeError("memory pressure or missing pressure reading")
    return data["system_watts"]


def signal_build(proc, sig):
    # Darwin can report EPERM for an exiting process group between poll and
    # killpg. Only treat it as completion if we can reap our child.
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError) as error:
        try:
            proc.wait(timeout=.05)
        except subprocess.TimeoutExpired:
            raise error
        return False
    return True


def compile_release(sensors, command):
    if not command or Path(command[0]).name not in {
        "cargo", "rustc", "swift-frontend", "clang", "ZunMenu", "iconutil", "hdiutil"
    }:
        raise RuntimeError("expected a release build tool")
    if Path(command[0]).name == "ZunMenu" and command[1:2] != ["--export-icons"]:
        raise RuntimeError("only icon export is allowed")
    proc = None
    paused = False
    deadline = time.monotonic() + 1800
    peak = 0
    try:
        while proc is None or proc.poll() is None:
            temp, rpm = sensors.sample()
            peak = max(peak, temp)
            if pressure() != 1 or temp >= 90:
                raise RuntimeError("memory pressure or 90 C release cutoff")
            if proc is None and temp < 70:
                print(f"building {Path(command[0]).name}: {temp:.1f} C, {rpm:.0f} rpm", flush=True)
                proc = subprocess.Popen(["taskpolicy", "-b", "nice", "-n", "15", *command],
                                        start_new_session=True)
            elif proc is not None and not paused and temp >= 80:
                if not signal_build(proc, signal.SIGSTOP):
                    break
                paused = True
                deadline = time.monotonic() + 1800
            elif paused and temp < 70:
                if not signal_build(proc, signal.SIGCONT):
                    break
                paused = False
            if (proc is None or paused) and time.monotonic() >= deadline:
                raise RuntimeError("release cooldown timeout")
            time.sleep(.05 if proc is not None else .5)
        return proc.returncode
    finally:
        if proc is not None and proc.poll() is None:
            signal_build(proc, signal.SIGKILL)
            proc.wait()
        print(f"release peak: {peak:.1f} C", flush=True)


def run(sensors, command):
    if command[:1] == ["--release-build"]:
        return compile_release(sensors, command[1:])
    fan_limit = 0
    if command[:1] == ["--menu-fans"]:
        command = command[1:]
        if (command[:4] != ["--gentle", "--cool", "taskpolicy", "-b"]
                or len(command) < 5
                or Path(command[4]).name not in {"swift-frontend", "clang", "ZunMenu", "iconutil"}):
            raise RuntimeError("fan allowance is only for the menu build")
        fan_limit = 2600
    gentle = command[:1] == ["--gentle"]
    if gentle:
        command = command[1:]
    if command[:1] == ["--cool"]:
        command = command[1:]
        # No process is started until both the machine and telemetry settle.
        stable = 0
        # A manual menu build may have to wait out another application's work.
        # Share one wait budget across its steps, rather than restarting it for
        # each compiler, linker and icon export.
        deadline = time.monotonic() + (900 if gentle else 60)
        if fan_limit and "ZUN_MENU_DEADLINE" in os.environ:
            deadline = float(os.environ["ZUN_MENU_DEADLINE"])
        required = 20 if gentle else 1
        temp, rpm = sensors.sample()
        while time.monotonic() < deadline:
            temp, rpm = sensors.sample()
            if pressure() != 1:
                raise RuntimeError("memory pressure")
            cool = temp < (46 if gentle else 52) and rpm <= fan_limit
            if cool:
                battery = battery_watts()
                try:
                    cool = sensors.system_power(battery) <= (15 if gentle else 25)
                except RuntimeError:
                    # No child exists yet. Require a fresh stable interval
                    # after a telemetry gap instead of starting blind.
                    cool = False
            stable = stable + 1 if cool else 0
            if stable >= required:
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"start cooldown timeout: {temp:.1f} C, {rpm:.0f} rpm, {stable} consecutive cool samples")
    battery = battery_watts()
    power = sensors.system_power(battery)
    temp, rpm = sensors.sample()
    print(f"start: {temp:.1f} C, {rpm:.0f} rpm, system {power:.1f} W", flush=True)
    if temp >= (46 if gentle else 55) or rpm > fan_limit or power > (15 if gentle else 30) or pressure() != 1:
        raise RuntimeError("not cool or idle enough to start")
    if not command:
        return 0
    peak = [temp, rpm, power]
    pause_temp, pause_watts = (51, 22) if gentle else (58, 35)
    resume_temp, resume_watts = (46, 15) if gentle else (53, 30)
    def paused_power():
        nonlocal battery
        # The process group must stay stopped until a live reading returns.
        attempts = 100 if gentle else 10
        for attempt in range(attempts):
            try:
                return sensors.system_power(battery)
            except RuntimeError:
                if gentle or attempt == attempts - 1 or pressure() != 1:
                    raise
                temp, rpm = sensors.sample()
                peak[0] = max(peak[0], temp)
                peak[1] = max(peak[1], rpm)
                if temp >= 65 or rpm > fan_limit:
                    raise RuntimeError("thermal or fan limit during telemetry gap")
                time.sleep(.15)
                battery = battery_watts()

    def needs_freeze(temp, rpm, power):
        nonlocal battery
        if pressure() != 1 or (not fan_limit and rpm > 0):
            raise RuntimeError("fan or memory limit")
        if temp < 65 and power < 45 and rpm <= fan_limit:
            return False
        if not gentle:
            raise RuntimeError("thermal or power limit")
        # Called only while the whole build group is SIGSTOP'ed. Keep it
        # stopped across external load spikes; never restart the job here.
        print(f"frozen: {temp:.1f} C, {rpm:.0f} rpm, {power:.1f} W", flush=True)
        end = deadline if fan_limit else time.monotonic() + 900
        stable_since = None
        while time.monotonic() < end:
            time.sleep(.5)
            if pressure() != 1:
                raise RuntimeError("memory pressure while frozen")
            battery = battery_watts()
            watts = sensors.system_power(battery)
            current, fans = sensors.sample()
            peak[:] = [max(a, b) for a, b in zip(peak, (current, fans, watts))]
            if (not fan_limit and fans > 0) or pressure() != 1:
                raise RuntimeError("fan or memory limit while frozen")
            if current >= 46 or watts > 15 or fans > fan_limit:
                stable_since = None
                continue
            now = time.monotonic()
            if stable_since is None:
                stable_since = now
            elif now - stable_since >= 20:
                print("stable cooldown complete; rechecking before resume", flush=True)
                return True
        raise RuntimeError("frozen build timeout")

    next_power = time.monotonic() + 2
    cooling_since = None
    proc = subprocess.Popen(command, start_new_session=True)
    try:
        while proc.poll() is None:
            # Stop before sampling: a slow ioreg call must not extend a work burst.
            if not signal_build(proc, signal.SIGSTOP):
                break
            now = time.monotonic()
            if now >= next_power:
                battery = battery_watts()
                next_power = now + 2
            power = paused_power()
            temp, rpm = sensors.sample()
            peak = [max(a, b) for a, b in zip(peak, (temp, rpm, power))]
            if needs_freeze(temp, rpm, power):
                cooling_since = None
                continue
            if temp >= pause_temp or power >= pause_watts:
                cooling_since = cooling_since or now
            if cooling_since is not None:
                if now - cooling_since > (240 if gentle else 45):
                    raise RuntimeError("cooldown timeout")
                if temp > resume_temp or power > resume_watts:
                    time.sleep(.2)
                    continue
                cooling_since = None
            # Keep each work burst short. Sample more frequently on a cold,
            # idle Mac instead of losing the entire idle window to sleeps.
            if gentle and temp < 42 and power < 12 and rpm == 0:
                time.sleep(.015)
            else:
                time.sleep(.12 if gentle or temp >= 50 else .06)
            if pressure() != 1:
                raise RuntimeError("memory pressure")
            # A different application can heat the CPU during the rest interval.
            # Recheck before resuming the entire compiler process group.
            power = paused_power()
            temp, rpm = sensors.sample()
            if pressure() != 1:
                raise RuntimeError("memory pressure")
            peak = [max(a, b) for a, b in zip(peak, (temp, rpm, power))]
            if needs_freeze(temp, rpm, power):
                cooling_since = None
                continue
            if temp >= pause_temp or power >= pause_watts:
                cooling_since = time.monotonic()
                continue
            if not signal_build(proc, signal.SIGCONT):
                break
            time.sleep(.003 if gentle or temp >= 50 else .008)
        return proc.returncode
    finally:
        if proc.returncode is None:
            signal_build(proc, signal.SIGKILL)
            proc.wait()
        print("peak: %.1f C, %.0f rpm, system %.1f W" % tuple(peak), flush=True)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(1))
    sensors = Sensors()
    try:
        sys.exit(run(sensors, sys.argv[1:]))
    except RuntimeError as error:
        sys.exit(f"ZUN build guard: {error}")
    finally:
        sensors.close()
