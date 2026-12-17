#!/usr/bin/env python3
"""Unified USB Serial and HTTP/Wi-Fi transport client for AC IR Lua Studio."""

import argparse
import glob
import json
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


def auto_detect_serial_port() -> Optional[str]:
    candidates = sorted(
        glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.usbserial*")
    )
    return candidates[0] if candidates else None


class BaseTransport:
    def info(self) -> Dict[str, Any]:
        raise NotImplementedError

    def capture_enable(self, enable: bool, end_gap_us: Optional[int] = None) -> Dict[str, Any]:
        raise NotImplementedError

    def clear_captures(self) -> Dict[str, Any]:
        raise NotImplementedError

    def get_captures(self, since_seq: int = 0) -> Dict[str, Any]:
        raise NotImplementedError

    def wait_for_frame(self, after_seq: int, timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def tx(self, durations: List[int], freq_hz: int = 38000) -> Dict[str, Any]:
        raise NotImplementedError

    def wifi_set(self, ssid: str, password: str = "") -> Dict[str, Any]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class SerialTransport(BaseTransport):
    def __init__(self, port: Optional[str] = None, baudrate: int = 115200):
        import serial  # type: ignore

        self.port = port or auto_detect_serial_port()
        if not self.port:
            raise RuntimeError("No USB serial device found (/dev/cu.usbmodem*)")
        self._ser = serial.Serial(self.port, baudrate=baudrate, timeout=0.1)
        self._rx_events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._resp_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()
        time.sleep(0.1)
        self._drain_events()

    def _reader_loop(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            try:
                chunk = self._ser.read(512)
            except Exception:
                break
            if not chunk:
                continue
            buf.extend(chunk)
            while b"\n" in buf:
                raw_line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if msg.get("event") == "rx":
                    self._rx_events.put(msg)
                else:
                    self._resp_queue.put(msg)

    def _drain_events(self) -> None:
        while True:
            try:
                self._rx_events.get_nowait()
            except queue.Empty:
                break
        while True:
            try:
                self._resp_queue.get_nowait()
            except queue.Empty:
                break

    def _send_cmd(self, payload: Dict[str, Any], timeout: float = 5.0) -> Dict[str, Any]:
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        with self._lock:
            while not self._resp_queue.empty():
                try:
                    self._resp_queue.get_nowait()
                except queue.Empty:
                    break
            self._ser.write(line)
            self._ser.flush()
            try:
                resp = self._resp_queue.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(f"Device timeout on {payload.get('cmd')}") from exc
        if not resp.get("ok", False):
            raise RuntimeError(f"Device error: {resp.get('error', resp)}")
        return resp

    def info(self) -> Dict[str, Any]:
        return self._send_cmd({"cmd": "info"})

    def capture_enable(self, enable: bool, end_gap_us: Optional[int] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"cmd": "capture", "enable": enable}
        if end_gap_us is not None:
            payload["end_gap_us"] = int(end_gap_us)
        return self._send_cmd(payload)

    def clear_captures(self) -> Dict[str, Any]:
        self._drain_events()
        return self._send_cmd({"cmd": "clear"})

    def get_captures(self, since_seq: int = 0) -> Dict[str, Any]:
        return self._send_cmd({"cmd": "captures", "since": int(since_seq)})

    def wait_for_frame(self, after_seq: int, timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, min(0.25, deadline - time.monotonic()))
            try:
                evt = self._rx_events.get(timeout=remaining)
                if int(evt.get("seq", 0)) > after_seq:
                    return evt
            except queue.Empty:
                pass
        # Fallback poll in case event arrived before queue attach
        res = self.get_captures(after_seq)
        caps = res.get("captures") or []
        return caps[0] if caps else None

    def tx(self, durations: List[int], freq_hz: int = 38000) -> Dict[str, Any]:
        return self._send_cmd(
            {"cmd": "tx", "freq_hz": int(freq_hz), "durations": [int(x) for x in durations]},
            timeout=10.0,
        )

    def wifi_set(self, ssid: str, password: str = "") -> Dict[str, Any]:
        return self._send_cmd({"cmd": "wifi_set", "ssid": ssid, "password": password})

    def close(self) -> None:
        self._stop.set()
        try:
            self._ser.close()
        except Exception:
            pass


class HttpTransport(BaseTransport):
    def __init__(self, base_url: str):
        self.base_url = base_url.strip().rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = "http://" + self.base_url
        # Bypass local workstation HTTP_PROXY for LAN device calls
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _req(self, path: str, method: str = "GET", body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._opener.open(req, timeout=10) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code}: {raw}") from exc
        if not parsed.get("ok", False):
            raise RuntimeError(f"Device error: {parsed.get('error', parsed)}")
        return parsed

    def info(self) -> Dict[str, Any]:
        return self._req("/api/info", "GET")

    def capture_enable(self, enable: bool, end_gap_us: Optional[int] = None) -> Dict[str, Any]:
        path = "/api/capture/start" if enable else "/api/capture/stop"
        body: Dict[str, Any] = {}
        if end_gap_us is not None:
            body["end_gap_us"] = int(end_gap_us)
        return self._req(path, "POST", body)

    def clear_captures(self) -> Dict[str, Any]:
        return self._req("/api/capture/clear", "POST", {})

    def get_captures(self, since_seq: int = 0) -> Dict[str, Any]:
        return self._req(f"/api/captures?since={int(since_seq)}", "GET")

    def wait_for_frame(self, after_seq: int, timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            res = self.get_captures(after_seq)
            caps = res.get("captures") or []
            if caps:
                return caps[0]
            time.sleep(0.2)
        return None

    def tx(self, durations: List[int], freq_hz: int = 38000) -> Dict[str, Any]:
        return self._req(
            "/api/tx",
            "POST",
            {"freq_hz": int(freq_hz), "durations": [int(x) for x in durations]},
        )

    def wifi_set(self, ssid: str, password: str = "") -> Dict[str, Any]:
        return self._req("/api/wifi", "POST", {"ssid": ssid, "password": password})


def connect_device(port: Optional[str] = None, url: Optional[str] = None) -> BaseTransport:
    if url:
        return HttpTransport(url)
    return SerialTransport(port=port)


def main() -> int:
    ap = argparse.ArgumentParser(description="AC IR Lua Studio device CLI")
    ap.add_argument("--port", help="USB serial port (e.g. /dev/cu.usbmodem1101)")
    ap.add_argument("--url", help="Device HTTP URL (e.g. http://ac-ir-studio.local)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="Print device and Wi-Fi status")

    p_wifi = sub.add_parser("wifi-set", help="Configure Wi-Fi STA credentials")
    p_wifi.add_argument("--ssid", required=True)
    p_wifi.add_argument("--password", default="")

    p_mon = sub.add_parser("monitor", help="Listen and print raw IR captures")
    p_mon.add_argument("--end-gap-us", type=int, default=200000)

    p_tx = sub.add_parser("tx", help="Transmit raw durations JSON array")
    p_tx.add_argument("--freq", type=int, default=38000)
    p_tx.add_argument("--durations", required=True, help="JSON array or comma-separated us")

    args = ap.parse_args()
    dev = connect_device(port=args.port, url=args.url)
    try:
        if args.cmd == "info":
            print(json.dumps(dev.info(), indent=2, ensure_ascii=False))
        elif args.cmd == "wifi-set":
            print(json.dumps(dev.wifi_set(args.ssid, args.password), indent=2, ensure_ascii=False))
        elif args.cmd == "monitor":
            dev.capture_enable(True, end_gap_us=args.end_gap_us)
            info = dev.info()
            seq = int(info["ir"]["latest_seq"])
            print(f"Listening for IR frames (end_gap_us={args.end_gap_us}, seq>{seq})... Ctrl+C to stop")
            while True:
                frame = dev.wait_for_frame(seq, timeout=1.0)
                if frame:
                    seq = int(frame["seq"])
                    print(
                        f"[#{seq}] freq={frame['freq_hz']}Hz count={frame['count']} "
                        f"head={frame['durations'][:8]}"
                    )
        elif args.cmd == "tx":
            raw = args.durations.strip()
            durs = json.loads(raw) if raw.startswith("[") else [int(x) for x in raw.split(",") if x.strip()]
            print(json.dumps(dev.tx(durs, args.freq), indent=2, ensure_ascii=False))
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
