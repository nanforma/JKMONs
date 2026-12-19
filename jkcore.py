#!/usr/bin/env python3
"""
jkcore - protocol, parser and BLE worker for JK BMS (JK02_32S, hardware 11.x).

Offsets follow syssi/esphome-jk-bms (components/jk_bms_ble/jk_bms_ble.cpp).
Read-only: only the "device info" and "cell info" requests are ever sent.
"""
import asyncio
import logging
import math
import struct
import threading
import time
import types


log = logging.getLogger("jkmon")

# --------------------------------------------------------------------------
# Protocol
# --------------------------------------------------------------------------
SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"

HEADER = b"\x55\xAA\xEB\x90"  # start of every response frame
FRAME_LEN = 300  # CRC is the last (300th) byte, even if the BMS pads to 320
MAX_BUF = 384 + 16

CMD_CELL_INFO = 0x96
CMD_DEVICE_INFO = 0x97

FRAME_SETTINGS = 0x01
FRAME_CELL_INFO = 0x02
FRAME_DEVICE_INFO = 0x03

# JK02_32S: cell block is 16 bytes longer, resistance block another 16
OFF1 = 16
OFF2 = 32

# Names of error/alarm bits of the 32-bit bitmask (JK02_32S, bytes 166-169). Bits 4 and 19 were confirmed
# against the JK phone app on the author's board; the other names come from the esphome-jk-bms protocol notes
# (docs/protocol-design-ble.md) and were not seen on a real fault. Bits 3 and 29-31 are unused.
# The English text is translated in the GUI (see i18n.py).
ERROR_NAMES: dict = {
    0: "Wire resistance",
    1: "MOSFET overtemperature",
    2: "Cell count does not match the settings",
    4: "Cell overvoltage protection (OVP)",  # confirmed in the JK app ("Cell OVP"); the notes call it "fully charged"
    5: "Battery pack overvoltage",
    6: "Charge overcurrent",
    7: "Charge short circuit",
    8: "Charge overtemperature",
    9: "Charge undertemperature",
    10: "Coprocessor communication error",
    11: "Cell undervoltage",
    12: "Battery pack undervoltage",
    13: "Discharge overcurrent",
    14: "Discharge short circuit",
    15: "Discharge overtemperature",
    16: "Charging MOSFET abnormal",
    17: "Discharging MOSFET abnormal",
    18: "GPS disconnected",
    19: "Recommendation: change the BMS settings password",  # confirmed in the JK app
    20: "Discharge on failed",
    21: "Battery overtemperature",
    22: "Temperature sensor anomaly",
    23: "PL module anomaly",
    24: "SCP release failed",
    25: "Discharge OCP II",
    26: "Discharge OCP III",
    27: "Discharge undertemperature alarm",
    28: "GPS remote lock",
}
# Bits that are notices, not faults (shown in blue, not as a warning): bit 4 is the normal end of charging.
INFO_BITS = {4, 19}


def checksum(data) -> int:
    return sum(data) & 0xFF


def build_command(cmd: int, value: int = 0, length: int = 0) -> bytes:
    """20-byte request frame: AA 55 90 EB <cmd> <len> <value LE32> ... <crc>"""
    f = bytearray(20)
    f[0:4] = b"\xAA\x55\x90\xEB"
    f[4] = cmd
    f[5] = length
    f[6:10] = (value & 0xFFFFFFFF).to_bytes(4, "little")
    f[19] = checksum(f[:19])
    return bytes(f)


class FrameAssembler:
    """Collects 20-byte BLE notifications into 300-byte frames."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes):
        frames = []
        if len(self.buf) > MAX_BUF:
            log.warning("frame buffer overflow, dropping")
            self.buf.clear()
        if len(data) >= 4 and bytes(data[:4]) == HEADER:
            self.buf.clear()
        self.buf += data
        if len(self.buf) >= FRAME_LEN:
            frame = bytes(self.buf[:FRAME_LEN])
            self.buf.clear()
            if checksum(frame[:-1]) == frame[-1]:
                frames.append(frame)
            else:
                log.warning("CRC mismatch (got 0x%02X, expected 0x%02X)", frame[-1], checksum(frame[:-1]))
        return frames


def parse_cell_info(f: bytes) -> dict:
    u8 = lambda i: f[i]
    u16 = lambda i: struct.unpack_from("<H", f, i)[0]
    i16 = lambda i: struct.unpack_from("<h", f, i)[0]
    u32 = lambda i: struct.unpack_from("<I", f, i)[0]
    i32 = lambda i: struct.unpack_from("<i", f, i)[0]

    mask = u32(54 + OFF1)
    cells = []
    for i in range(32):
        v = u16(6 + 2 * i) / 1000
        r = u16(64 + OFF1 + 2 * i) / 1000
        enabled = bool(mask >> i & 1) if mask else v > 0
        if enabled:
            cells.append({"n": i + 1, "v": round(v, 3), "r": round(r, 3)})

    live = [c for c in cells if c["v"] > 0]
    if live:
        vmin = min(live, key=lambda c: c["v"])
        vmax = max(live, key=lambda c: c["v"])
        avg = sum(c["v"] for c in live) / len(live)
        stats = {
            "min": vmin["v"], "min_cell": vmin["n"],
            "max": vmax["v"], "max_cell": vmax["n"],
            "avg": round(avg, 3), "delta": round(vmax["v"] - vmin["v"], 3),
        }
        sum_cells = sum(c["v"] for c in live)
    else:
        stats = {"min": 0, "min_cell": 0, "max": 0, "max_cell": 0, "avg": 0, "delta": 0}
        sum_cells = 0.0

    pack_v = u32(118 + OFF2) / 1000
    current = i32(126 + OFF2) / 1000  # + charging, - discharging
    errors_raw = u32(134 + OFF2)
    errors = []
    error_bits = []
    for bit in range(32):
        if errors_raw >> bit & 1:
            error_bits.append(bit)
            errors.append(ERROR_NAMES.get(bit, f"bit {bit}"))

    absent = u16(182 + OFF2)  # bit0 MOS, bit1 T1 ... bit5 T5 (set = sensor absent)
    temps = {"mos": round(i16(112 + OFF2) / 10, 1)}
    temps["t1"] = round(i16(130 + OFF2) / 10, 1)
    temps["t2"] = round(i16(132 + OFF2) / 10, 1)
    for name, off, bit in (("t3", 226, 3), ("t4", 224, 4), ("t5", 222, 5)):
        if not (absent >> bit & 1):
            temps[name] = round(i16(off + OFF2) / 10, 1)

    # cross-check: pack voltage must roughly equal the sum of cell voltages
    sane = bool(live) and abs(pack_v - sum_cells) <= max(0.6, 0.02 * pack_v)

    return {
        "counter": u8(5),
        "pack_v": round(pack_v, 3),
        "current": round(current, 3),
        "power": round(pack_v * current, 1),
        "soc": u8(141 + OFF2),
        "soh": u8(158 + OFF2),
        "cap_remaining": round(u32(142 + OFF2) / 1000, 2),
        "cap_nominal": round(u32(146 + OFF2) / 1000, 2),
        "cycles": u32(150 + OFF2),
        "cycle_capacity": round(u32(154 + OFF2) / 1000, 1),
        "runtime_s": u32(162 + OFF2),
        "cells": cells,
        "cell_stats": stats,
        "cell_count": len(cells),
        "temps": temps,
        "balance_current": round(i16(138 + OFF2) / 1000, 3),
        "balance_mode": u8(140 + OFF2),  # 0 off, 1 charging balancer, 2 discharging balancer
        "chg_mos": bool(u8(166 + OFF2)),
        "dsg_mos": bool(u8(167 + OFF2)),
        "precharge": bool(u8(168 + OFF2)),
        "heating": bool(u8(183 + OFF2)),
        "heating_current": round(i16(204 + OFF2) / 1000, 3),
        "errors_raw": f"0x{errors_raw:08X}",
        "errors": errors,
        "error_bits": error_bits,
        "sane": sane,
    }


def _cstr(b: bytes) -> str:
    s = bytes(b).split(b"\0")[0].decode("ascii", "ignore").strip()
    return s if s.isprintable() else ""


def parse_device_info(f: bytes) -> dict:
    """Best effort; layout from esphome-jk-bms decode_device_info_."""
    return {
        "vendor": _cstr(f[6:22]),
        "hw": _cstr(f[22:30]),
        "sw": _cstr(f[30:38]),
        "uptime_s": struct.unpack_from("<I", f, 38)[0],
        "power_on": struct.unpack_from("<I", f, 42)[0],
    }


# --------------------------------------------------------------------------
# Synthetic frames (for --demo and self tests)
# --------------------------------------------------------------------------
def build_demo_frame(t: float, counter: int = 0, cells: int = 8) -> bytes:
    f = bytearray(FRAME_LEN)
    f[0:4] = HEADER
    f[4] = FRAME_CELL_INFO
    f[5] = counter & 0xFF
    total = 0
    for i in range(cells):
        mv = int(3320 + 25 * math.sin(t / 7 + i) + (18 if i == 3 else 0))
        total += mv
        struct.pack_into("<H", f, 6 + 2 * i, mv)
        struct.pack_into("<H", f, 64 + OFF1 + 2 * i, 1 + i % 3)
    struct.pack_into("<I", f, 54 + OFF1, (1 << cells) - 1)
    current_ma = int(12000 * math.sin(t / 15))
    struct.pack_into("<h", f, 112 + OFF2, 312)
    struct.pack_into("<I", f, 118 + OFF2, total)
    struct.pack_into("<i", f, 126 + OFF2, current_ma)
    struct.pack_into("<h", f, 130 + OFF2, 241)
    struct.pack_into("<h", f, 132 + OFF2, 236)
    struct.pack_into("<h", f, 138 + OFF2, 480 if int(t) % 20 < 10 else 0)
    f[140 + OFF2] = 1 if int(t) % 20 < 10 else 0
    f[141 + OFF2] = 67
    struct.pack_into("<I", f, 142 + OFF2, 134000)
    struct.pack_into("<I", f, 146 + OFF2, 200000)
    struct.pack_into("<I", f, 150 + OFF2, 42)
    struct.pack_into("<I", f, 154 + OFF2, 8400000)
    f[158 + OFF2] = 98
    struct.pack_into("<I", f, 162 + OFF2, 5_400_000)
    f[166 + OFF2] = 1
    f[167 + OFF2] = 1
    struct.pack_into("<H", f, 182 + OFF2, 0b111000)  # T3..T5 absent
    f[-1] = checksum(f[:-1])
    return bytes(f)


def build_demo_device_info() -> bytes:
    f = bytearray(FRAME_LEN)
    f[0:4] = HEADER
    f[4] = FRAME_DEVICE_INFO
    f[6:6 + 11] = b"JK_B2A8S20P"
    f[22:22 + 4] = b"V11A"
    f[30:30 + 6] = b"V11.54"
    struct.pack_into("<I", f, 38, 5_400_000)
    struct.pack_into("<I", f, 42, 180)
    f[-1] = checksum(f[:-1])
    return bytes(f)


# --------------------------------------------------------------------------
# State holder + web server
# --------------------------------------------------------------------------
class Monitor:
    def __init__(self, raw_log: str | None = None):
        self.status = "starting"
        self.address = None
        self.device = {}
        self.data = None
        self.last_frame = 0.0  # monotonic
        self.last_raw = b""
        self.raw_log = raw_log

    def snapshot(self) -> dict:
        age = round(time.monotonic() - self.last_frame, 1) if self.last_frame else None
        return {
            "status": self.status,
            "address": self.address,
            "device": self.device,
            "data": self.data,
            "age": age,
        }

    def set_status(self, status: str, address: str | None = None):
        self.status = status
        if address:
            self.address = address
        self.notify()

    def on_frame(self, frame: bytes):
        ftype = frame[4]
        if self.raw_log:
            with open(self.raw_log, "a") as fh:
                fh.write(f"{time.time():.3f} {ftype:02X} {frame.hex()}\n")
        if ftype == FRAME_CELL_INFO:
            try:
                self.data = parse_cell_info(frame)
            except Exception:
                log.exception("failed to parse cell info frame")
                return
            self.last_frame = time.monotonic()
            self.last_raw = frame
            self.status = "connected"
        elif ftype == FRAME_DEVICE_INFO:
            self.device = parse_device_info(frame)
            log.info("device info: %s", self.device)
        elif ftype == FRAME_SETTINGS:
            log.debug("settings frame ignored")
        else:
            log.debug("unknown frame type 0x%02X", ftype)
        self.notify()

    def notify(self):
        pass  # the GUI polls snapshot()


# --------------------------------------------------------------------------
# Data sources
# --------------------------------------------------------------------------
async def demo_loop(mon: Monitor):
    mon.set_status("connected", "DEMO")
    mon.on_frame(build_demo_device_info())
    n = 0
    while True:
        mon.on_frame(build_demo_frame(time.time(), n))
        n += 1
        await asyncio.sleep(1)


def _pick_chars(client):
    notify_ch = write_ch = None
    for svc in client.services:
        if svc.uuid.lower() != SERVICE_UUID:
            continue
        for ch in svc.characteristics:
            if ch.uuid.lower() != CHAR_UUID:
                continue
            props = set(ch.properties)
            if notify_ch is None and ({"notify", "indicate"} & props):
                notify_ch = ch
            if write_ch is None and ({"write", "write-without-response"} & props):
                write_ch = ch
    return notify_ch, write_ch


# Upper bound for the BLE disconnect when a session ends. A device that does not answer must not keep the
# session (and the GUI's wait for it) alive; the link is then dropped by BlueZ.
CLOSE_TIMEOUT = 2.0
# First pause before a repeated connection attempt (then 2x, 4x ... up to 30 s). Short, because the first
# attempt often fails while the BMS still holds the previous link.
RETRY_FIRST = 1
# How long a new session waits for the previous one to release the BMS before it connects.
PREV_WAIT = 8.0


# Pause after a transient local BlueZ error (see _is_transient).
TRANSIENT_RETRY = 0.5


def _is_transient(exc: BaseException) -> bool:
    text = repr(exc)
    return any(k in text for k in ("InProgress", "No Bluetooth adapters", "NotReady", "Not Ready"))


async def _close_client(client):
    """Disconnect the BLE client, bounded by CLOSE_TIMEOUT. Logs timing for diagnosis."""
    t0 = time.monotonic()
    log.info("[TIMING] BLE disconnect begin")
    try:
        await asyncio.wait_for(client.disconnect(), timeout=CLOSE_TIMEOUT)
        log.info("[TIMING] BLE disconnect end after %.2f s", time.monotonic() - t0)
    except asyncio.TimeoutError:
        log.warning("[TIMING] BLE disconnect not finished after %.1f s, dropping it", CLOSE_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        log.info("[TIMING] BLE disconnect error after %.2f s: %r", time.monotonic() - t0, e)


async def ble_loop(mon: Monitor, args):
    from bleak import BleakClient, BleakScanner

    prefix = args.name_prefix.upper()
    delay = RETRY_FIRST
    while True:
        stage = "scan"
        try:
            mon.set_status("scanning")
            if args.address:
                dev = await BleakScanner.find_device_by_address(args.address, timeout=15)
            else:
                dev = await BleakScanner.find_device_by_filter(
                    lambda d, adv: ((d.name or adv.local_name or "").upper().startswith(prefix)),
                    timeout=15,
                )
            if dev is None:
                log.info("no BMS found, retrying")
                mon.set_status("offline")
                await asyncio.sleep(delay)
                continue

            log.info("found %s (%s)", dev.name, dev.address)

            pin = getattr(args, "pin", None)
            if pin:
                mon.set_status("pairing", dev.address)
                try:
                    from blepair import PairError, ensure_paired
                    await ensure_paired(dev.address, pin)
                except PairError as e:
                    # Most JK BMS do not use Bluetooth pairing at all, so just try to connect anyway.
                    log.warning("Pairing failed (%s), trying to connect without it", e)
                except Exception as e:  # noqa: BLE001 - e.g. no D-Bus; try to connect anyway
                    log.warning("pairing step skipped: %r", e)

            stage = "connect"
            mon.set_status("connecting", dev.address)
            gone = asyncio.Event()
            asm = FrameAssembler()

            client = BleakClient(dev, disconnected_callback=lambda c: gone.set(), timeout=20)
            try:
                await client.connect()
                notify_ch, write_ch = _pick_chars(client)
                if notify_ch is None or write_ch is None:
                    raise RuntimeError("FFE0/FFE1 characteristics not found - not a JK BMS?")
                use_response = "write-without-response" not in write_ch.properties

                async def send(cmd):
                    await client.write_gatt_char(write_ch, build_command(cmd), response=use_response)

                def on_notify(_, data: bytearray):
                    for frame in asm.feed(bytes(data)):
                        mon.on_frame(frame)

                await client.start_notify(notify_ch, on_notify)
                await send(CMD_DEVICE_INFO)
                await asyncio.sleep(0.6)
                await send(CMD_CELL_INFO)
                mon.last_frame = 0.0
                stage = "session"
                mon.set_status("connected", dev.address)
                delay = RETRY_FIRST
                started = time.monotonic()

                while not gone.is_set():
                    await asyncio.sleep(1)
                    idle = time.monotonic() - (mon.last_frame or started)
                    if idle > 30:
                        log.warning("no data for 30 s, reconnecting")
                        break
                    if idle > 5:
                        await send(CMD_CELL_INFO)  # BMS stops streaming sometimes; ask again
            finally:
                await _close_client(client)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("BLE error (%s): %r", stage, e)
            if _is_transient(e):
                # BlueZ is busy ("Operation already in progress") or briefly has no adapter: not a fault of the
                # BMS, so retry soon and do not back off.
                delay = TRANSIENT_RETRY
        mon.set_status("offline")
        await asyncio.sleep(delay)
        delay = delay * 2 if delay > TRANSIENT_RETRY else RETRY_FIRST
        delay = min(delay, 30)


# --------------------------------------------------------------------------
# Worker thread + scanner used by the GUI
# --------------------------------------------------------------------------
def _cancel_leftovers(loop):
    """Cancel tasks still pending on the worker loop and let them finish briefly before the loop is closed."""
    try:
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            loop.run_until_complete(asyncio.wait(pending, timeout=1.0))
        loop.run_until_complete(loop.shutdown_asyncgens())
    except Exception:  # noqa: BLE001
        log.debug("cleanup of leftover tasks failed", exc_info=True)


class BmsWorker(threading.Thread):
    """Runs the BLE loop (or the demo) in its own asyncio loop. Read worker.mon.snapshot().

    Lifecycle: stop_async() never blocks. It only requests cancellation of the loop task; the thread
    closes the BLE client (bounded by CLOSE_TIMEOUT), cleans up, calls on_done(self) and exits.
    A worker given `prev` waits (in its own thread) until the previous session has finished before it
    connects, so two sessions never talk to the BMS at the same time."""

    def __init__(self, address=None, pin=None, demo=False, name_prefix="JK", prev=None, on_done=None):
        super().__init__(daemon=True)
        self.args = types.SimpleNamespace(address=address, pin=pin, name_prefix=name_prefix)
        self.demo = demo
        self.mon = Monitor()
        self.loop = None
        self._task = None
        self._prev = prev
        self._on_done = on_done
        self._lock = threading.Lock()
        self._stop_req = False

    def run(self):
        try:
            prev, self._prev = self._prev, None  # do not keep the old worker referenced
            if prev is not None and prev.is_alive():
                log.info("[TIMING] new session waits for the previous one to close")
                t0 = time.monotonic()
                prev.join(timeout=PREV_WAIT)
                log.info("[TIMING] previous session finished after %.2f s (still alive: %s)",
                         time.monotonic() - t0, prev.is_alive())
            if self._stop_req:
                return
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            with self._lock:
                self.loop = loop
                coro = demo_loop(self.mon) if self.demo else ble_loop(self.mon, self.args)
                self._task = loop.create_task(coro)
                if self._stop_req:  # stop was requested before the task existed
                    loop.call_soon(self._task.cancel)
            try:
                loop.run_until_complete(self._task)
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("worker crashed")
            finally:
                _cancel_leftovers(loop)
                loop.close()
                self.loop = None
        finally:
            log.info("[TIMING] worker thread finished")
            if self._on_done is not None:
                try:
                    self._on_done(self)
                except Exception:  # noqa: BLE001
                    pass

    def stop_async(self):
        """Ask the session to end. Returns at once; never waits for BLE."""
        with self._lock:
            if self._stop_req:
                return
            self._stop_req = True
            loop, task = self.loop, self._task
        log.info("[TIMING] worker stop requested")
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:  # loop already closed: the thread is finishing anyway
                pass

    def stop(self, timeout: float = 2.0):
        """Blocking variant for callers that really need to wait (tests, scripts)."""
        self.stop_async()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)


def scan_devices(timeout: float = 8.0) -> dict:
    """Blocking BLE scan. Returns {address: {"name", "rssi", "ffe0"}}."""
    async def go():
        from bleak import BleakScanner
        return await BleakScanner.discover(timeout=timeout, return_adv=True)

    found = {}
    for addr, (dev, adv) in asyncio.run(go()).items():
        found[addr] = {
            "name": dev.name or adv.local_name or "",
            "rssi": adv.rssi,
            "ffe0": any(u.lower().startswith("0000ffe0") for u in adv.service_uuids),
        }
    return found
