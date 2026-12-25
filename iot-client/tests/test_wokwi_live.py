#!/usr/bin/env python3
"""
Live end-to-end tests for ProofBase ESP32 IoT client in Wokwi.
- Streams EVERY ESP32 serial line, CLI command, API check, and assertion live to console.
- Saves the complete transcript automatically to a timestamped .log file for Lab #4 report.
- Mutates emulator state live (email/pass/proto, limits/ALARM, sim=1, SIGN, v_nom, offline URL, reboot)
  and verifies persistence directly against the ProofBase FastAPI backend.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from getpass import getpass
import json
import os
from pathlib import Path
import re
import socket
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
    print("Не встановлено pyserial. Виконай: pip install pyserial", file=sys.stderr)
    sys.exit(2)


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
SMP_RE = re.compile(
    r"SMP:\s+T=(-?[0-9.]+)\s+\(raw\s+(-?[0-9.]+),\s*sd\s+([0-9.]+)\)\s*C"
    r"\s*\|\s*I=(-?[0-9.]+)\s+\(sd\s+([0-9.]+)\)\s*A"
    r"\s*\|\s*P=(-?[0-9.]+)\s*W\s+E=(-?[0-9.]+)\s*J"
    r"\s*\|\s*dT/dt=(-?[0-9.]+)\s*C/m\s+Tp=(-?[0-9.]+)\s*C"
    r"\s*\|\s*(\w+)"
)


class LiveLogger:
    """Thread-safe console + file logger so every single line is captured live."""

    def __init__(self, log_path: Optional[Path]) -> None:
        self._lock = threading.Lock()
        self.log_path = log_path
        self._fh = None
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(log_path, "w", encoding="utf-8")

    def log(self, tag: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"{ts} [{tag:<6}] {message}"
        with self._lock:
            print(line, flush=True)
            if self._fh is not None:
                self._fh.write(line + "\n")
                self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None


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
    def __init__(self, base_url: str, email: str, password: str, logger: LiveLogger) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self.logger = logger
        self.token: Optional[str] = None

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict] = None,
        form: bool = False,
        auth: bool = True,
        quiet: bool = False,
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
                parsed = json.loads(raw) if raw else None
                if not quiet:
                    summary = f"len={len(parsed)}" if isinstance(parsed, list) else "ok"
                    self.logger.log("API", f"{method} {path} -> HTTP {resp.status} ({summary})")
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw else raw
            except json.JSONDecodeError:
                parsed = raw
            if not quiet:
                self.logger.log("API", f"{method} {path} -> HTTP {exc.code}: {str(parsed)[:160]}")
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
            raise RuntimeError(f"Помилка входу на бекенд ({code}): {data}")
        self.token = data["access_token"]
        self.logger.log("API", f"JWT отримано для {self.email}")

    def get_protocols(self) -> list[dict]:
        code, data = self.request("GET", "/api/v1/protocols/")
        if code != 200 or not isinstance(data, list):
            raise RuntimeError(f"GET /protocols/ failed ({code}): {data}")
        return data

    def create_open_protocol(self, product_id: int = 1, checklist_id: int = 1) -> dict:
        payload = {
            "product_id": product_id,
            "checklist_id": checklist_id,
            "title": "Live E2E Wokwi auto-test",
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

    def get_measurements(self, proto_id: int, quiet: bool = False) -> list[dict]:
        code, data = self.request("GET", f"/api/v1/protocols/{proto_id}/measurements", quiet=quiet)
        if code != 200 or not isinstance(data, list):
            raise RuntimeError(f"GET /protocols/{proto_id}/measurements failed ({code}): {data}")
        return data


class WokwiSerial:
    def __init__(self, port: int, logger: LiveLogger) -> None:
        self.host = "127.0.0.1"
        self.port = port
        self.url = f"tcp://{self.host}:{self.port}"
        self.logger = logger
        self.logger.log("INIT", f"Connecting to {self.url} ...")
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=5.0)
            self.sock.settimeout(0.25)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to connect to {self.url}: {exc}\n"
                "Check rfc2217ServerPort = 4000 in wokwi.toml and ensure Wokwi is running."
            ) from exc

        self._write_lock = threading.Lock()
        self._lock = threading.Lock()
        self._lines: deque[tuple[int, str]] = deque(maxlen=5000)
        self._seq = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        buf = bytearray()
        iac_state = 0  # 0=data, 1=IAC, 2=opt, 3=SB, 4=SB+IAC
        while not self._stop.is_set():
            try:
                chunk = self.sock.recv(1024)
            except socket.timeout:
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                self.logger.log("WARN", f"TCP read error: {exc}")
                time.sleep(0.1)
                continue
            if not chunk:
                if not self._stop.is_set():
                    self.logger.log("WARN", "Wokwi closed Serial TCP connection")
                break
            for b in chunk:
                if iac_state == 1:
                    if b in (0xFB, 0xFC, 0xFD, 0xFE):
                        iac_state = 2
                        continue
                    if b == 0xFA:
                        iac_state = 3
                        continue
                    iac_state = 0
                    continue
                if iac_state == 2:
                    iac_state = 0
                    continue
                if iac_state == 3:
                    if b == 0xFF:
                        iac_state = 4
                    continue
                if iac_state == 4:
                    iac_state = 0 if b == 0xF0 else 3
                    continue
                if b == 0xFF:
                    iac_state = 1
                    continue
                if b == 0:
                    continue
                if b in (10, 13):
                    if buf:
                        line = ANSI_RE.sub("", buf.decode("utf-8", errors="replace")).strip()
                        buf.clear()
                        if line:
                            with self._lock:
                                self._lines.append((self._seq, line))
                                self._seq += 1
                            self.logger.log("ESP", line)
                else:
                    buf.append(b)

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
        self._thread.join(timeout=1.0)

    def mark(self) -> int:
        with self._lock:
            return self._seq

    def lines_since(self, mark: int) -> list[str]:
        with self._lock:
            return [line for seq, line in self._lines if seq >= mark]

    def send(self, cmd: str, mask_log: Optional[str] = None) -> int:
        m = self.mark()
        self.logger.log("CMD >>", mask_log if mask_log is not None else cmd)
        with self._write_lock:
            self.sock.sendall((cmd + "\n").encode("utf-8"))
        return m

    def clear_line_buffer(self) -> None:
        with self._write_lock:
            self.sock.sendall(b"\n")
        time.sleep(0.3)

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
        tail = " | ".join(self.lines_since(since)[-6:])
        raise TimeoutError(f"Таймаут {timeout:.0f}с в очікуванні /{rx.pattern}/. Останні рядки: {tail}")

    def set_param(self, key: str, value: object, timeout: float = 6.0) -> str:
        mask = f"set {key} ***" if key == "pass" else None
        m = self.send(f"set {key} {value}", mask_log=mask)
        matched = self.wait_for(
            rf"(Saved to NVS:\s*{re.escape(key)}\b|Safety limit|must be in)",
            since=m,
            timeout=timeout,
        )
        time.sleep(0.15)
        return matched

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
            raise TimeoutError(f"Очікувалися {count} рядків SMP за {timeout:.0f}с, отримано {len(samples)}")
        return samples


def wait_until(predicate: Callable[[], bool], timeout: float, desc: str, interval: float = 0.5) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"Умова не виконана за {timeout:.0f}с: {desc}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Live E2E тести для ESP32 IoT клієнта у Wokwi")
    parser.add_argument("--port", type=int, default=4000, help="Порт RFC2217 Wokwi (за замовч. 4000)")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="URL бекенду з хоста")
    parser.add_argument(
        "--wokwi-api-url",
        default="http://host.wokwi.internal:8000",
        help="URL бекенду зсередини Wokwi",
    )
    parser.add_argument("--email", default=os.getenv("PROOFBASE_EMAIL", "ulya@proofbase.ua"))
    parser.add_argument("--password", default=os.getenv("PROOFBASE_PASS"))
    parser.add_argument("--deactivated-email", default="engineer@proofbase.ua")
    parser.add_argument("--proto", type=int, default=None, help="ID відкритого протоколу")
    parser.add_argument("--locked-proto", type=int, default=None, help="ID заблокованого протоколу (409)")
    parser.add_argument("--create-proto", action="store_true", help="Створити відкритий протокол, якщо немає")
    parser.add_argument("--qr", default=None, help="QR-код виробу (підтягнеться сам, якщо не вказати)")
    parser.add_argument(
        "--hold",
        type=float,
        default=2.0,
        help="Пауза (с) на візуальних змінах LED (ALARM/NORMAL/SIGN), щоб встигнути побачити вживу",
    )
    parser.add_argument(
        "--log",
        default=None,
        help="Шлях до .log-файлу (за замовч. tests/wokwi_live_YYYYMMDD_HHMMSS.log)",
    )
    args = parser.parse_args()

    password = args.password or getpass(f"Пароль для {args.email}: ")
    default_log = Path(__file__).parent / f"wokwi_live_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    log_path = Path(args.log) if args.log else default_log
    logger = LiveLogger(log_path)

    esp: Optional[WokwiSerial] = None
    results: list[tuple[str, str, str]] = []
    open_proto_id: Optional[int] = args.proto

    try:
        logger.log("INIT", f"Лог сесії записується у: {log_path}")
        api = ProofBaseAPI(args.api_url, args.email, password, logger)
        api.login()

        protocols = api.get_protocols()
        open_statuses = {"draft", "in_progress", "returned"}
        locked_statuses = {"in_review", "approved", "archived"}

        if open_proto_id is None:
            open_matches = [p for p in protocols if p.get("status") in open_statuses]
            if open_matches:
                open_proto_id = int(open_matches[-1]["id"])
            elif args.create_proto:
                created = api.create_open_protocol()
                open_proto_id = int(created["id"])
                logger.log("INIT", f"Створено відкритий протокол #{open_proto_id} ({created.get('status')})")
            else:
                raise RuntimeError(
                    "Немає відкритого протоколу (draft/in_progress/returned). "
                    "Передай --proto <ID> або --create-proto."
                )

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

        logger.log(
            "INIT",
            f"Відкритий proto=#{open_proto_id} | Заблокований proto=#{locked_proto_id} | QR={qr_code}",
        )

        esp = WokwiSerial(args.port, logger)
        esp.clear_line_buffer()

        def run_test(name: str, desc: str, fn: Callable[[], None]) -> None:
            logger.log("TEST", f"===== {name}: {desc} =====")
            t0 = time.monotonic()
            try:
                fn()
                dt = time.monotonic() - t0
                logger.log("PASS", f"{name} ({dt:.1f}s)")
                results.append((name, "PASS", f"{dt:.1f}s"))
            except TestSkipped as exc:
                logger.log("SKIP", f"{name}: {exc}")
                results.append((name, "SKIP", str(exc)))
            except Exception as exc:
                dt = time.monotonic() - t0
                logger.log("FAIL", f"{name} ({dt:.1f}s): {exc}")
                results.append((name, "FAIL", str(exc)))

        def clear_queue_wait() -> None:
            assert esp is not None
            esp.send("qclear")
            wait_until(
                lambda: int(esp.get_status().get("queue", -1)) == 0,
                timeout=8.0,
                desc="очищення SPIFFS-черги до 0",
                interval=0.8,
            )

        def t01_boot_and_ntp() -> None:
            assert esp is not None
            st = esp.get_status()
            assert st.get("device_id"), f"Порожній device_id: {st}"
            assert st.get("wifi_connected") is True, f"Wi-Fi не підключено: {st}"
            ntp = str(st.get("ntp_utc", ""))
            assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ntp), f"NTP не синхронізовано: {ntp}"

        def t02_deactivated_403() -> None:
            assert esp is not None
            if not args.deactivated_email:
                raise TestSkipped("--deactivated-email не задано")
            logger.log("LIVE", f"Перемикаємо емулятор на деактивований {args.deactivated_email}...")
            esp.set_param("url", args.wokwi_api_url)
            esp.set_param("email", args.deactivated_email)
            esp.set_param("pass", password)
            m = esp.send("login")
            esp.wait_for(r"Login failed \(403\)", since=m, timeout=15.0)
            time.sleep(0.8)  # дати дограти фоновому login після set email
            st = esp.get_status()
            assert st.get("token") == "NONE", f"Очікувався token=NONE після 403, отримано {st.get('token')}"

        def t03_active_login_and_limits() -> None:
            assert esp is not None
            assert open_proto_id is not None
            logger.log("LIVE", f"Логінимося під {args.email} і підтягуємо допуски протоколу #{open_proto_id}...")
            esp.set_param("url", args.wokwi_api_url)
            esp.set_param("email", args.email)
            esp.set_param("pass", password)
            esp.set_param("proto", open_proto_id)
            esp.set_param("upl_ms", 60000)
            esp.set_param("smp_ms", 1000)
            esp.set_param("use_local_lim", 0)
            esp.set_param("sim", 0)
            esp.set_param("v_nom", 12)
            clear_queue_wait()
            time.sleep(0.5)
            m = esp.send("login")
            esp.wait_for(r"JWT token acquired", since=m, timeout=15.0)
            esp.send("limits")
            time.sleep(1.0)
            st = esp.get_status()
            assert st.get("email") == args.email, f"Невірний email: {st.get('email')}"
            assert st.get("token") == "OK", f"Очікувався token=OK, отримано {st.get('token')}"
            assert st.get("proto_id") == open_proto_id, f"Невірний proto_id: {st.get('proto_id')}"
            assert st.get("proto_loaded") is True, f"Допуски не завантажились: {st}"
            assert "(unset)" not in str(st.get("limits", "")), f"Порожні допуски: {st.get('limits')}"

        def t04_telemetry_math_and_energy() -> None:
            assert esp is not None
            v_nom = float(esp.get_status().get("v_nom", 12.0))
            samples = esp.wait_samples(3, timeout=12.0)
            for s in samples:
                expected_p = v_nom * s.current_a
                assert abs(s.power_w - expected_p) < 0.35, (
                    f"Розбіжність потужності: P={s.power_w}, очікувалось ~{expected_p:.2f} ({s.raw_line})"
                )
            assert samples[-1].energy_j >= samples[0].energy_j, (
                f"Енергія зменшилась без скидання: {samples[0].energy_j} -> {samples[-1].energy_j}"
            )
            m = esp.send("reset_energy")
            after = esp.wait_samples(1, since=m, timeout=6.0)[0]
            assert after.energy_j < samples[-1].energy_j or after.energy_j <= max(10.0, 3.0 * after.power_w), (
                f"Енергія не скинулась: було={samples[-1].energy_j}, стало={after.energy_j}"
            )

        def t05_qr_lookup() -> None:
            assert esp is not None
            if not qr_code:
                raise TestSkipped("У бекенді немає жодного виробу з qr_code")
            m = esp.send(f"qr {qr_code}")
            line = esp.wait_for(r"(QR Product|Product #|HTTP \d+)", since=m, timeout=15.0)
            assert "HTTP 4" not in line and "HTTP 5" not in line, f"Помилка пошуку QR: {line}"

        def t06_upload_to_backend() -> None:
            assert esp is not None
            assert open_proto_id is not None
            before = len(api.get_measurements(open_proto_id))
            esp.send("send")
            wait_until(
                lambda: len(api.get_measurements(open_proto_id, quiet=True)) >= before + 1,
                timeout=15.0,
                desc="збільшення кількості вимірювань у БД після send",
            )
            rows = api.get_measurements(open_proto_id)
            newest_id = max(int(r["id"]) for r in rows)
            logger.log("API", f"Нове вимірювання збережено в БД: id={newest_id} (всього={len(rows)})")
            st = esp.get_status()
            assert int(st.get("last_meas_id", -1)) > 0, f"Невалідний last_meas_id: {st.get('last_meas_id')}"

        def t07_sign_measurement_br3() -> None:
            assert esp is not None
            assert open_proto_id is not None
            before_ids = {int(x["id"]) for x in api.get_measurements(open_proto_id)}
            esp.send("send")
            new_ids: list[int] = []

            def got_new() -> bool:
                rows = api.get_measurements(open_proto_id, quiet=True)
                diff = [int(x["id"]) for x in rows if int(x["id"]) not in before_ids]
                if diff:
                    new_ids.append(max(diff))
                    return True
                return False

            wait_until(got_new, timeout=15.0, desc="поява свіжого вимірювання перед підписом")
            target_id = new_ids[0]
            # Переконаємось, що ESP32 вже оновив last_meas_id, аби підписати саме target_id
            wait_until(
                lambda: int(esp.get_status().get("last_meas_id", -1)) == target_id,
                timeout=8.0,
                desc=f"синхронізація last_meas_id=={target_id} на ESP32",
                interval=0.7,
            )
            logger.log("LIVE", f"Підписуємо #{target_id}: на Wokwi на ~1.2 с має засвітитись СИНІЙ LED!")
            esp.send("sign")
            if args.hold > 0:
                time.sleep(min(args.hold, 1.5))
            wait_until(
                lambda: any(
                    int(x["id"]) == target_id and bool(x.get("is_signed"))
                    for x in api.get_measurements(open_proto_id, quiet=True)
                ),
                timeout=15.0,
                desc=f"is_signed=true для вимірювання #{target_id} у БД",
            )
            logger.log("API", f"Підтверджено в БД: вимірювання #{target_id} -> is_signed=true")

        def t08_live_alarm_and_recovery() -> None:
            assert esp is not None
            cur = esp.wait_samples(1, timeout=6.0)[0]
            esp.set_param("use_local_lim", 1)
            esp.set_param("i_min", 0)
            esp.set_param("i_max", 10)
            if cur.temp_c >= 15.0:
                esp.set_param("t_min", 0)
                esp.set_param("t_max", int(cur.temp_c - 10.0))
            else:
                esp.set_param("t_min", int(cur.temp_c + 15.0))
                esp.set_param("t_max", 100)

            m = esp.mark()
            logger.log("LIVE", "Симулюємо перегрів (локальні межі): на Wokwi має загорітись ЧЕРВОНИЙ LED (ALARM)!")
            esp.wait_for(r"SMP:.*\|\s*ALARM\b", since=m, timeout=15.0)
            if args.hold > 0:
                time.sleep(args.hold)

            esp.set_param("t_min", 0)
            esp.set_param("t_max", 120)
            m2 = esp.mark()
            logger.log("LIVE", "Розширюємо межі: на Wokwi має повернутись ЗЕЛЕНИЙ LED (NORMAL)!")
            esp.wait_for(r"SMP:.*\|\s*NORMAL\b", since=m2, timeout=15.0)
            if args.hold > 0:
                time.sleep(args.hold)

            esp.set_param("use_local_lim", 0)
            esp.send("limits")
            time.sleep(0.6)

        def t09_live_auto_sim_profile() -> None:
            assert esp is not None
            logger.log("LIVE", "Вмикаємо автопрофіль нагріву/охолодження sim=1 наживу...")
            esp.set_param("sim", 1)
            try:
                samples = esp.wait_samples(5, timeout=15.0)
                temps = [s.temp_c for s in samples]
                logger.log("LIVE", f"Профіль T за 5 кроків: {temps}")
                assert (max(temps) - min(temps)) > 0.05, f"sim=1 не змінив температуру: {temps}"
            finally:
                esp.set_param("sim", 0)

        def t10_safety_and_test_sequence() -> None:
            assert esp is not None
            assert open_proto_id is not None
            logger.log("LIVE", "Перевіряємо блокування небезпечної напруги v_nom=30 В...")
            msg = esp.set_param("v_nom", 30)
            logger.log("LIVE", f"Відповідь безпеки: {msg}")
            st_sec = esp.get_status()
            assert float(st_sec.get("v_nom", 99.0)) <= 24.0, (
                f"Порушення безпеки! v_nom={st_sec.get('v_nom')}"
            )

            before = len(api.get_measurements(open_proto_id))
            esp.set_param("v_nom", 12)
            esp.set_param("test_cycles", 3)
            esp.set_param("test_int_ms", 2000)
            logger.log("LIVE", "Запускаємо повторюваний тест: 3 цикли з інтервалом 2 с...")
            m = esp.send("test start")
            deadline = time.monotonic() + 35.0
            last_db_check = 0.0
            completed = False
            while time.monotonic() < deadline:
                lines = esp.lines_since(m)
                if any(re.search(r"(TEST COMPLETE|TEST FINISHED|=== TEST)", ln) for ln in lines):
                    completed = True
                    break
                if time.monotonic() - last_db_check >= 2.5:
                    last_db_check = time.monotonic()
                    count_now = len(api.get_measurements(open_proto_id, quiet=True))
                    if count_now >= before + 3:
                        st_now = esp.get_status()
                        if st_now.get("test_state") != "RUNNING":
                            completed = True
                            break
                time.sleep(0.25)
            assert completed, "Тест на 3 цикли не завершився за 35с"
            wait_until(
                lambda: len(api.get_measurements(open_proto_id, quiet=True)) >= before + 3,
                timeout=15.0,
                desc="надходження >=3 вимірювань із test start у БД",
            )
            after = len(api.get_measurements(open_proto_id))
            logger.log("API", f"Додано вимірювань під час test start: {after - before}")

        def t11_locked_protocol_409() -> None:
            assert esp is not None
            assert open_proto_id is not None
            if locked_proto_id is None:
                raise TestSkipped("У бекенді немає заблокованого протоколу")
            logger.log("LIVE", f"Перемикаємося на заблокований протокол #{locked_proto_id} (очікуємо HTTP 409)...")
            esp.set_param("proto", locked_proto_id)
            time.sleep(0.7)
            q_before = int(esp.get_status().get("queue", 0))
            m = esp.send("send")
            esp.wait_for(r"HTTP 409", since=m, timeout=15.0)
            time.sleep(1.5)
            q_after = int(esp.get_status().get("queue", 0))
            assert q_after == q_before, f"Запис із HTTP 409 потрапив у чергу ({q_before} -> {q_after})"
            esp.set_param("proto", open_proto_id)
            esp.send("limits")
            time.sleep(0.6)

        def t12_offline_queue_and_flush() -> None:
            assert esp is not None
            assert open_proto_id is not None
            clear_queue_wait()
            before = len(api.get_measurements(open_proto_id))
            logger.log("LIVE", "Імітуємо обрив зв'язку (url -> порт 9999)...")
            esp.set_param("url", "http://host.wokwi.internal:9999")
            m = esp.send("send")
            esp.wait_for(r"Saved offline", since=m, timeout=40.0)
            st_off = esp.get_status()
            assert int(st_off.get("queue", 0)) >= 1, f"Очікувалась непуста черга, отримано {st_off.get('queue')}"

            logger.log("LIVE", f"Повертаємо {args.wokwi_api_url} і вивантажуємо чергу (flush)...")
            esp.set_param("url", args.wokwi_api_url)
            m_login = esp.send("login")
            esp.wait_for(r"JWT token acquired", since=m_login, timeout=15.0)
            esp.send("flush")
            wait_until(
                lambda: int(esp.get_status().get("queue", 99)) == 0,
                timeout=30.0,
                desc="спорожнення черги SPIFFS після flush",
                interval=1.0,
            )
            wait_until(
                lambda: len(api.get_measurements(open_proto_id, quiet=True)) >= before + 1,
                timeout=15.0,
                desc="доставка офлайн-запису у БД",
            )

        def t13_nvs_persistence_after_reboot() -> None:
            assert esp is not None
            assert open_proto_id is not None
            esp.set_param("test_cycles", 4)
            logger.log("LIVE", "Перезавантажуємо ESP32 (reboot) і перевіряємо збереження NVS...")
            m = esp.send("reboot")
            esp.wait_for(r"=== ProofBase IoT CLI", since=m, timeout=30.0)
            esp.wait_for(r"Wi-Fi connected with IP", since=m, timeout=30.0)
            esp.wait_for(r"JWT token acquired", since=m, timeout=30.0)
            st = esp.get_status()
            assert st.get("wifi_connected") is True, f"Wi-Fi не піднявся: {st}"
            assert st.get("email") == args.email, f"email не зберігся: {st.get('email')}"
            assert st.get("proto_id") == open_proto_id, f"proto не зберігся: {st.get('proto_id')}"
            assert st.get("test_target") == 4, f"test_cycles не зберігся: {st.get('test_target')}"

        run_test("T01_boot_status_ntp", "Перевірка старту, Wi-Fi та NTP UTC", t01_boot_and_ntp)
        run_test("T02_deactivated_403", "Вхід під деактивованим акаунтом -> HTTP 403", t02_deactivated_403)
        run_test("T03_login_and_limits", "Активний JWT-вхід і допуски протоколу", t03_active_login_and_limits)
        run_test("T04_math_and_energy", "Математика P/E та скидання лічильника енергії", t04_telemetry_math_and_energy)
        run_test("T05_qr_lookup", "Пошук виробу за QR-кодом", t05_qr_lookup)
        run_test("T06_live_upload", "Відправка телеметрії та збереження в БД", t06_upload_to_backend)
        run_test("T07_sign_br3", "Серверний підпис (BR-3) + синій LED", t07_sign_measurement_br3)
        run_test("T08_alarm_recovery", "Локальні межі: ALARM (червоний LED) -> NORMAL", t08_live_alarm_and_recovery)
        run_test("T09_auto_sim", "Автопрофіль нагріву/охолодження sim=1", t09_live_auto_sim_profile)
        run_test("T10_safety_and_test", "Обмеження <=24 В DC + 3-цикловий тест", t10_safety_and_test_sequence)
        run_test("T11_locked_409", "Захист заблокованого протоколу -> HTTP 409", t11_locked_protocol_409)
        run_test("T12_offline_queue", "Офлайн-черга SPIFFS + flush у БД", t12_offline_queue_and_flush)
        run_test("T13_nvs_reboot", "Збереження NVS після reboot", t13_nvs_persistence_after_reboot)

    except Exception as exc:
        logger.log("ERROR", str(exc))
        return 2
    finally:
        if esp is not None:
            if open_proto_id is not None:
                logger.log("CLEAN", "Повертаємо стандартні налаштування ESP32...")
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
                    time.sleep(0.3)
                except Exception:
                    pass
            esp.close()

        if results:
            logger.log("REPORT", "================ ПІДСУМОК ================")
            for name, status, detail in results:
                logger.log("REPORT", f"  {status:<4}  {name:<22}  {detail}")
            passed = sum(1 for _, s, _ in results if s == "PASS")
            failed = sum(1 for _, s, _ in results if s == "FAIL")
            skipped = sum(1 for _, s, _ in results if s == "SKIP")
            logger.log("REPORT", f"ВСЬОГО: {passed} PASS | {failed} FAIL | {skipped} SKIP")
            logger.log("REPORT", f"Повний лог збережено: {log_path}")
        logger.close()

    return 1 if any(s == "FAIL" for _, s, _ in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
