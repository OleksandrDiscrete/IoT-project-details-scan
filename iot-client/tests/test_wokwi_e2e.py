#!/usr/bin/env python3
"""
End-to-end automated tests for ProofBase ESP32 IoT Client running in Wokwi.
Connects to Wokwi Serial via RFC2217 and verifies real backend persistence via REST API.

Checks (13 scenarios):
  T01  Boot status, Wi-Fi IP, device_id, NTP UTC sync
  T02  Deactivated account login -> HTTP 403 & token=NONE
  T03  Active login -> JWT token=OK & protocol limits loaded
  T04  Telemetry math (P ~= v_nom * I, monotonic E, reset_energy)
  T05  QR product lookup
  T06  Manual measurement upload -> confirmed in ProofBase DB
  T07  Server-side signing (BR-3) -> is_signed=True in DB
  T08  Local limits ALARM -> NORMAL recovery (hysteresis check)
  T09  Auto-simulation heating/cooling profile (sim=1)
  T10  Safety limit (v_nom=30 rejected) + 3-cycle low-voltage test sequence
  T11  Locked protocol HTTP 409 (not queued in SPIFFS)
  T12  Offline SPIFFS queue (switch url to dead port -> send -> restore -> flush -> DB)
  T13  NVS persistence across software reboot
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from getpass import getpass
import json
import os
import re
import sys
import threading
import time
from typing import Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

try:
    import serial
except ImportError:
    print("Missing dependency: pyserial. Install with: pip install pyserial", file=sys.stderr)
    sys.exit(2)


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
SMP_RE = re.compile(
    r"SMP:\s+T=(-?[0-9.]+)\s+\(raw\s+(-?[0-9.]+),\s*sd\s+([0-9.]+)\)\s*C"
    r"\s*\|\s*I=(-?[0-9.]+)\s+\(sd\s+([0-9.]+)\)\s*A"
    r"\s*\|\s*P=(-?[0-9.]+)\s*W\s+E=(-?[0-9.]+)\s*J"
    r"\s*\|\s*dT/dt=(-?[0-9.]+)\s*C/m\s+Tp=(-?[0-9.]+)\s*C"
    r"\s*\|\s*(\w+)"
)


@dataclass
class Sample:
    temp_c: float
    raw_c: float
    sd_t: float
    current_a: float
    sd_i: float
    power_w: float
    energy_j: float
    dtdt: float
    tp_c: float
    state: str
    raw_line: str


class TestSkipped(Exception):
    pass


class ProofBaseAPI:
    def __init__(self, base_url: str, email: str, password: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self.token: Optional[str] = None

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict] = None,
        form: bool = False,
        auth: bool = True,
    ) -> tuple[int, object]:
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json"}
        data: Optional[bytes] = None
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            if form:
                data = urllib.parse.urlencode(body).encode("utf-8")
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw else raw
            except json.JSONDecodeError:
                parsed = raw
            return exc.code, parsed

    def login(self) -> None:
        code, data = self.request(
            "POST",
            "/api/v1/auth/login",
            {"email": self.email, "password": self.password},
            auth=False,
        )
        if code == 422:
            code, data = self.request(
                "POST",
                "/api/v1/auth/login",
                {"username": self.email, "password": self.password},
                form=True,
                auth=False,
            )
        if code != 200 or not isinstance(data, dict) or "access_token" not in data:
            raise RuntimeError(f"Backend login failed ({code}): {data}")
        self.token = data["access_token"]

    def get_protocols(self) -> list[dict]:
        code, data = self.request("GET", "/api/v1/protocols/")
        if code != 200 or not isinstance(data, list):
            raise RuntimeError(f"GET /protocols/ failed ({code}): {data}")
        return data

    def create_open_protocol(self, product_id: int = 1, checklist_id: int = 1) -> dict:
        payload = {
            "product_id": product_id,
            "checklist_id": checklist_id,
            "title": "Automated E2E Wokwi test",
            "conditions": "Кімнатна температура 22 °C, живлення 12 В DC",
            "min_temp_c": 15,
            "max_temp_c": 65,
            "min_current_a": 0.1,
            "max_current_a": 2.0,
        }
        code, data = self.request("POST", "/api/v1/protocols/", payload)
        if code not in (200, 201) or not isinstance(data, dict):
            raise RuntimeError(f"POST /protocols/ failed ({code}): {data}")
        return data

    def get_products(self) -> list[dict]:
        code, data = self.request("GET", "/api/v1/products/")
        if code != 200 or not isinstance(data, list):
            raise RuntimeError(f"GET /products/ failed ({code}): {data}")
        return data

    def get_measurements(self, proto_id: int) -> list[dict]:
        code, data = self.request("GET", f"/api/v1/protocols/{proto_id}/measurements")
        if code != 200 or not isinstance(data, list):
            raise RuntimeError(f"GET /protocols/{proto_id}/measurements failed ({code}): {data}")
        return data


class WokwiSerial:
    def __init__(self, port: int, verbose: bool = False) -> None:
        self.url = f"rfc2217://localhost:{port}"
        self.verbose = verbose
        self.ser = serial.serial_for_url(
            self.url, baudrate=115200, timeout=0.2)
        self._lock = threading.Lock()
        self._lines: deque[tuple[int, str]] = deque(maxlen=3000)
        self._seq = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            try:
                chunk = self.ser.read(512)
            except (serial.SerialException, OSError):
                if self._stop.is_set():
                    break
                time.sleep(0.05)
                continue
            if not chunk:
                continue
            for b in chunk:
                if b in (10, 13):  # \n or \r
                    if buf:
                        line = ANSI_RE.sub("", buf.decode("utf-8", errors="replace")).strip()
                        buf.clear()
                        if line:
                            with self._lock:
                                self._lines.append((self._seq, line))
                                self._seq += 1
                            if self.verbose:
                                print(f"  [ESP] {line}")
                else:
                    buf.append(b)

    def close(self) -> None:
        self._stop.set()
        try:
            self.ser.close()
        except Exception:
            pass
        self._thread.join(timeout=1.0)

    def mark(self) -> int:
        with self._lock:
            return self._seq

    def lines_since(self, mark: int) -> list[str]:
        with self._lock:
            return [line for seq, line in self._lines if seq >= mark]

    def send(self, cmd: str) -> int:
        m = self.mark()
        self.ser.write((cmd + "\n").encode("utf-8"))
        self.ser.flush()
        return m

    def flush_input_buffer(self) -> None:
        self.ser.write(b"\n")
        self.ser.flush()
        time.sleep(0.25)

    def wait_for(
        self,
        pattern: str | re.Pattern[str],
        since: int,
        timeout: float = 15.0,
    ) -> str:
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        cursor = since
        while time.monotonic() < deadline:
            with self._lock:
                batch = [(seq, line) for seq, line in self._lines if seq >= cursor]
            for seq, line in batch:
                cursor = seq + 1
                if rx.search(line):
                    return line
            time.sleep(0.05)
        tail = "\n    ".join(self.lines_since(since)[-10:])
        raise TimeoutError(
            f"Timeout ({timeout}s) waiting for /{rx.pattern}/. Recent serial:\n    {tail}"
        )

    def set_param(self, key: str, value: object, timeout: float = 5.0) -> None:
        m = self.send(f"set {key} {value}")
        self.wait_for(rf"(Saved to NVS:\s*{re.escape(key)}\b|Safety limit)", since=m, timeout=timeout)
        time.sleep(0.15)

    def get_status(self, timeout: float = 8.0) -> dict[str, object]:
        m = self.send("status")
        self.wait_for(r"--- ProofBase IoT Client", since=m, timeout=timeout)
        self.wait_for(r"^-{20,}$", since=m, timeout=timeout)
        block = "\n".join(self.lines_since(m))

        def grab(rx: str) -> Optional[re.Match[str]]:
            return re.search(rx, block)

        info: dict[str, object] = {"raw": block}
        if gm := grab(r"device_id:\s+(\S+)"):
            info["device_id"] = gm.group(1)
        if gm := grab(r"connected=(YES|NO)"):
            info["wifi_connected"] = gm.group(1) == "YES"
        if gm := grab(r"api_url:\s+(\S+)"):
            info["api_url"] = gm.group(1)
        if gm := grab(r"email='([^']*)'"):
            info["email"] = gm.group(1)
        if gm := grab(r"token=(\S+)"):
            info["token"] = gm.group(1)
        if gm := grab(r"ntp_utc:\s+(\S+)"):
            info["ntp_utc"] = gm.group(1)
        if gm := grab(r"protocol_id:\s+(\d+)\s+\(loaded=(\d+),\s*status=([^)]+)\)"):
            info["proto_id"] = int(gm.group(1))
            info["proto_loaded"] = gm.group(2) == "1"
            info["proto_status"] = gm.group(3)
        if gm := grab(r"limits:\s+(.+)"):
            info["limits"] = gm.group(1)
        if gm := grab(r"v_nom=([0-9.]+)\s*V"):
            info["v_nom"] = float(gm.group(1))
        if gm := grab(
            r"state=(\w+)\s+cycle=(\d+)/(\d+)\s+pass=(\d+)\s+fail=(\d+)\s+\(target=(\d+),\s*int=(\d+)\s*ms\)"
        ):
            info["test_state"] = gm.group(1)
            info["test_pass"] = int(gm.group(4))
            info["test_fail"] = int(gm.group(5))
            info["test_target"] = int(gm.group(6))
        if gm := grab(
            r"last_meas:\s+id=(-?\d+)\s+signed=(\d+)\s+\|\s+queue=(\d+)/(\d+)\s+\|\s+sim=(\d+)\s+\|\s+ble=(\d+)"
        ):
            info["last_meas_id"] = int(gm.group(1))
            info["last_meas_signed"] = gm.group(2) == "1"
            info["queue"] = int(gm.group(3))
            info["queue_max"] = int(gm.group(4))
            info["sim"] = gm.group(5) == "1"
        return info

    def wait_samples(self, count: int, since: Optional[int] = None, timeout: float = 20.0) -> list[Sample]:
        start = self.mark() if since is None else since
        samples: list[Sample] = []
        cursor = start
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and len(samples) < count:
            with self._lock:
                batch = [(seq, line) for seq, line in self._lines if seq >= cursor]
            for seq, line in batch:
                cursor = seq + 1
                if m := SMP_RE.search(line):
                    samples.append(
                        Sample(
                            temp_c=float(m.group(1)),
                            raw_c=float(m.group(2)),
                            sd_t=float(m.group(3)),
                            current_a=float(m.group(4)),
                            sd_i=float(m.group(5)),
                            power_w=float(m.group(6)),
                            energy_j=float(m.group(7)),
                            dtdt=float(m.group(8)),
                            tp_c=float(m.group(9)),
                            state=m.group(10),
                            raw_line=line,
                        )
                    )
                    if len(samples) >= count:
                        break
            time.sleep(0.05)
        if len(samples) < count:
            raise TimeoutError(f"Expected {count} SMP samples within {timeout}s, got {len(samples)}")
        return samples


def wait_until(predicate: Callable[[], bool], timeout: float, desc: str, interval: float = 0.5) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"Condition not met within {timeout}s: {desc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="E2E tests for ProofBase Wokwi ESP32 client")
    parser.add_argument("--port", type=int, default=4000, help="Wokwi RFC2217 port (default: 4000)")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="Host backend URL")
    parser.add_argument(
        "--wokwi-api-url",
        default="http://host.wokwi.internal:8000",
        help="Backend URL reachable from Wokwi",
    )
    parser.add_argument("--email", default=os.getenv("PROOFBASE_EMAIL", "ulya@proofbase.ua"))
    parser.add_argument("--password", default=os.getenv("PROOFBASE_PASS"))
    parser.add_argument("--deactivated-email", default="engineer@proofbase.ua")
    parser.add_argument("--proto", type=int, default=None, help="Open protocol ID (auto-detected if omitted)")
    parser.add_argument("--locked-proto", type=int, default=None, help="Locked protocol ID for HTTP 409 test")
    parser.add_argument("--create-proto", action="store_true", help="Create open protocol if none exist")
    parser.add_argument("--qr", default=None, help="Product QR code (auto-fetched if omitted)")
    parser.add_argument("--verbose", action="store_true", help="Stream ESP32 serial logs")
    args = parser.parse_args()

    password = args.password or getpass(f"Password for {args.email}: ")

    print(f"[INIT] Authenticating to backend {args.api_url} as {args.email}...")
    api = ProofBaseAPI(args.api_url, args.email, password)
    api.login()

    protocols = api.get_protocols()
    open_statuses = {"draft", "in_progress", "returned"}
    locked_statuses = {"in_review", "approved", "archived"}

    open_proto_id = args.proto
    if open_proto_id is None:
        open_matches = [p for p in protocols if p.get("status") in open_statuses]
        if open_matches:
            open_proto_id = int(open_matches[-1]["id"])
        elif args.create_proto:
            created = api.create_open_protocol()
            open_proto_id = int(created["id"])
            print(f"[INIT] Created open protocol #{open_proto_id} (status={created.get('status')})")
        else:
            print(
                "No open protocol (draft/in_progress/returned) found. "
                "Pass --proto <id> or --create-proto.",
                file=sys.stderr,
            )
            return 2

    locked_proto_id = args.locked_proto
    if locked_proto_id is None:
        locked_matches = [p for p in protocols if p.get("status") in locked_statuses]
        if locked_matches:
            locked_proto_id = int(locked_matches[-1]["id"])

    qr_code = args.qr
    if not qr_code:
        products = api.get_products()
        qr_matches = [p.get("qr_code") for p in products if p.get("qr_code")]
        qr_code = qr_matches[0] if qr_matches else None

    print(f"[INIT] Open protocol=#{open_proto_id} | Locked protocol=#{locked_proto_id} | QR={qr_code}")
    print(f"[INIT] Connecting to Wokwi RFC2217 on localhost:{args.port}...")
    esp = WokwiSerial(args.port, verbose=args.verbose)
    esp.flush_input_buffer()

    results: list[tuple[str, str, str]] = []

    def run_test(name: str, fn: Callable[[], None]) -> None:
        t0 = time.monotonic()
        try:
            fn()
            dt = time.monotonic() - t0
            print(f"  [PASS] {name} ({dt:.1f}s)")
            results.append((name, "PASS", f"{dt:.1f}s"))
        except TestSkipped as exc:
            print(f"  [SKIP] {name}: {exc}")
            results.append((name, "SKIP", str(exc)))
        except Exception as exc:
            dt = time.monotonic() - t0
            print(f"  [FAIL] {name} ({dt:.1f}s): {exc}")
            results.append((name, "FAIL", str(exc)))

    def setup_active_session() -> None:
        esp.set_param("url", args.wokwi_api_url)
        esp.set_param("email", args.email)
        esp.set_param("pass", password)
        esp.set_param("proto", open_proto_id)
        esp.set_param("upl_ms", 60000)
        esp.set_param("smp_ms", 1000)
        esp.set_param("use_local_lim", 0)
        esp.set_param("sim", 0)
        esp.set_param("v_nom", 12)
        esp.send("qclear")
        time.sleep(0.3)
        m = esp.send("login")
        esp.wait_for(r"JWT token acquired", since=m, timeout=15.0)
        esp.send("limits")
        time.sleep(0.8)

    def t01_boot_and_status() -> None:
        st = esp.get_status()
        assert st.get("device_id"), f"Empty device_id: {st}"
        assert st.get("wifi_connected") is True, f"Wi-Fi not connected: {st}"
        ntp = str(st.get("ntp_utc", ""))
        assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ntp), f"NTP not synced: {ntp}"

    def t02_deactivated_403() -> None:
        if not args.deactivated_email:
            raise TestSkipped("--deactivated-email is empty")
        esp.set_param("email", args.deactivated_email)
        m = esp.send("login")
        esp.wait_for(r"Login failed \(403\)", since=m, timeout=15.0)
        st = esp.get_status()
        assert st.get("token") == "NONE", f"Expected token=NONE after 403, got {st.get('token')}"

    def t03_login_and_limits() -> None:
        setup_active_session()
        st = esp.get_status()
        assert st.get("email") == args.email, f"Wrong email: {st.get('email')}"
        assert st.get("token") == "OK", f"Expected token=OK, got {st.get('token')}"
        assert st.get("proto_id") == open_proto_id, f"Wrong proto_id: {st.get('proto_id')}"
        assert st.get("proto_loaded") is True, f"Protocol limits not loaded: {st}"
        assert "(unset)" not in str(st.get("limits", "")), f"Unset limits: {st.get('limits')}"

    def t04_telemetry_math_and_energy() -> None:
        samples = esp.wait_samples(3, timeout=12.0)
        for s in samples:
            expected_p = 12.0 * s.current_a
            assert abs(s.power_w - expected_p) < 0.35, (
                f"Power mismatch: P={s.power_w}, expected ~{expected_p:.2f} ({s.raw_line})"
            )
        assert samples[-1].energy_j >= samples[0].energy_j, (
            f"Energy decreased: {samples[0].energy_j} -> {samples[-1].energy_j}"
        )
        m = esp.send("reset_energy")
        after = esp.wait_samples(1, since=m, timeout=6.0)[0]
        assert after.energy_j < samples[-1].energy_j or after.energy_j < max(5.0, 2.0 * after.power_w), (
            f"Energy did not reset: before={samples[-1].energy_j}, after={after.energy_j}"
        )

    def t05_qr_lookup() -> None:
        if not qr_code:
            raise TestSkipped("No product with qr_code found on backend")
        m = esp.send(f"qr {qr_code}")
        line = esp.wait_for(r"(QR Product|Product #|HTTP \d+)", since=m, timeout=15.0)
        assert "HTTP 4" not in line and "HTTP 5" not in line, f"QR lookup error: {line}"

    def t06_upload_to_backend() -> None:
        before = len(api.get_measurements(open_proto_id))
        esp.send("send")
        wait_until(
            lambda: len(api.get_measurements(open_proto_id)) >= before + 1,
            timeout=15.0,
            desc="backend measurement count should increase after send",
        )
        st = esp.get_status()
        assert int(st.get("last_meas_id", -1)) > 0, f"Invalid last_meas_id: {st.get('last_meas_id')}"

    def t07_sign_measurement_br3() -> None:
        before_ids = {int(x["id"]) for x in api.get_measurements(open_proto_id)}
        esp.send("send")
        new_id: list[int] = []

        def got_new() -> bool:
            rows = api.get_measurements(open_proto_id)
            diff = [int(x["id"]) for x in rows if int(x["id"]) not in before_ids]
            if diff:
                new_id.append(max(diff))
                return True
            return False

        wait_until(got_new, timeout=15.0, desc="fresh measurement before sign")
        target_id = new_id[0]
        esp.send("sign")
        wait_until(
            lambda: any(
                int(x["id"]) == target_id and bool(x.get("is_signed"))
                for x in api.get_measurements(open_proto_id)
            ),
            timeout=15.0,
            desc=f"measurement #{target_id} should have is_signed=true in DB",
        )

    def t08_local_limits_alarm_and_recovery() -> None:
        cur = esp.wait_samples(1, timeout=6.0)[0]
        esp.set_param("use_local_lim", 1)
        esp.set_param("i_min", 0)
        esp.set_param("i_max", 5)
        if cur.temp_c >= 15.0:
            esp.set_param("t_min", 0)
            esp.set_param("t_max", int(cur.temp_c - 10.0))
        else:
            esp.set_param("t_min", int(cur.temp_c + 15.0))
            esp.set_param("t_max", 100)

        m = esp.mark()
        esp.wait_for(r"SMP:.*\|\s*ALARM\b", since=m, timeout=15.0)

        esp.set_param("t_min", 0)
        esp.set_param("t_max", 120)
        m2 = esp.mark()
        esp.wait_for(r"SMP:.*\|\s*NORMAL\b", since=m2, timeout=15.0)

        esp.set_param("use_local_lim", 0)
        esp.send("limits")
        time.sleep(0.5)

    def t09_auto_sim_profile() -> None:
        esp.set_param("sim", 1)
        try:
            samples = esp.wait_samples(4, timeout=12.0)
            temps = [s.temp_c for s in samples]
            assert (max(temps) - min(temps)) > 0.05, f"sim=1 did not vary temperature: {temps}"
        finally:
            esp.set_param("sim", 0)

    def t10_safety_and_test_sequence() -> None:
        esp.send("set v_nom 30")
        time.sleep(0.4)
        st = esp.get_status()
        assert float(st.get("v_nom", 99.0)) <= 24.0, f"Safety violation! v_nom={st.get('v_nom')}"

        before = len(api.get_measurements(open_proto_id))
        esp.set_param("v_nom", 12)
        esp.set_param("test_cycles", 3)
        esp.set_param("test_int_ms", 2000)
        m = esp.send("test start")
        esp.wait_for(r"TEST COMPLETE", since=m, timeout=30.0)
        wait_until(
            lambda: len(api.get_measurements(open_proto_id)) >= before + 3,
            timeout=15.0,
            desc="expected >= 3 measurements from test sequence",
        )

    def t11_locked_protocol_409() -> None:
        if locked_proto_id is None:
            raise TestSkipped("No locked protocol found on backend")
        esp.set_param("proto", locked_proto_id)
        time.sleep(0.5)
        q_before = int(esp.get_status().get("queue", 0))
        m = esp.send("send")
        esp.wait_for(r"HTTP 409", since=m, timeout=15.0)
        time.sleep(1.5)
        q_after = int(esp.get_status().get("queue", 0))
        assert q_after == q_before, f"HTTP 409 item leaked into queue ({q_before} -> {q_after})"
        esp.set_param("proto", open_proto_id)
        esp.send("limits")
        time.sleep(0.5)

    def t12_offline_queue_and_flush() -> None:
        esp.send("qclear")
        time.sleep(0.4)
        before = len(api.get_measurements(open_proto_id))
        esp.set_param("url", "http://host.wokwi.internal:9999")
        m = esp.send("send")
        esp.wait_for(r"Saved offline", since=m, timeout=35.0)
        st_off = esp.get_status()
        assert int(st_off.get("queue", 0)) >= 1, f"Expected offline queue >= 1, got {st_off.get('queue')}"

        esp.set_param("url", args.wokwi_api_url)
        m_login = esp.send("login")
        esp.wait_for(r"JWT token acquired", since=m_login, timeout=15.0)
        esp.send("flush")
        wait_until(lambda: int(esp.get_status().get("queue", 99)) == 0, timeout=30.0, desc="queue drained to 0")
        wait_until(
            lambda: len(api.get_measurements(open_proto_id)) >= before + 1,
            timeout=15.0,
            desc="flushed offline measurement persisted in DB",
        )

    def t13_nvs_reboot_persistence() -> None:
        esp.set_param("test_cycles", 4)
        m = esp.send("reboot")
        esp.wait_for(r"=== ProofBase IoT CLI", since=m, timeout=25.0)
        esp.wait_for(r"Wi-Fi connected with IP", since=m, timeout=25.0)
        esp.wait_for(r"JWT token acquired", since=m, timeout=25.0)
        st = esp.get_status()
        assert st.get("wifi_connected") is True, f"Wi-Fi lost after reboot: {st}"
        assert st.get("email") == args.email, f"email lost after reboot: {st.get('email')}"
        assert st.get("proto_id") == open_proto_id, f"proto lost after reboot: {st.get('proto_id')}"
        assert st.get("test_target") == 4, f"test_cycles lost after reboot: {st.get('test_target')}"

    try:
        print("\nRunning Wokwi E2E suite:")
        run_test("T01_boot_and_status", t01_boot_and_status)
        run_test("T02_deactivated_403", t02_deactivated_403)
        run_test("T03_login_and_limits", t03_login_and_limits)
        run_test("T04_telemetry_math_and_energy", t04_telemetry_math_and_energy)
        run_test("T05_qr_lookup", t05_qr_lookup)
        run_test("T06_upload_to_backend", t06_upload_to_backend)
        run_test("T07_sign_measurement_br3", t07_sign_measurement_br3)
        run_test("T08_local_limits_alarm_and_recovery", t08_local_limits_alarm_and_recovery)
        run_test("T09_auto_sim_profile", t09_auto_sim_profile)
        run_test("T10_safety_and_test_sequence", t10_safety_and_test_sequence)
        run_test("T11_locked_protocol_409", t11_locked_protocol_409)
        run_test("T12_offline_queue_and_flush", t12_offline_queue_and_flush)
        run_test("T13_nvs_reboot_persistence", t13_nvs_reboot_persistence)
    finally:
        # Restore standard working defaults on device
        try:
            esp.set_param("url", args.wokwi_api_url)
            esp.set_param("email", args.email)
            esp.set_param("pass", password)
            esp.set_param("proto", open_proto_id)
            esp.set_param("use_local_lim", 0)
            esp.set_param("sim", 0)
            esp.set_param("smp_ms", 2000)
            esp.set_param("upl_ms", 10000)
            esp.set_param("test_cycles", 5)
            esp.set_param("test_int_ms", 4000)
            esp.send("qclear")
        except Exception:
            pass
        esp.close()

    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    skipped = sum(1 for _, s, _ in results if s == "SKIP")
    print(f"\n=== RESULT: {passed} PASS | {failed} FAIL | {skipped} SKIP ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
