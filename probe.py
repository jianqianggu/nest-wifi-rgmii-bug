#!/usr/bin/env python3
"""Diagnostic probe for unidirectional RGMII RX byte-pattern drops on Nest Wifi (H2D / MISTRAL).

Uses only the Python standard library and the system `ping` binary.
Note: Uses `-s 14` (< 16 bytes) by default for pattern checks so Linux `iputils ping`
does NOT overwrite payload bytes 0..15 with `struct timeval` (whose Unix epoch bytes can
themselves contain `0x25`/`0x2d`/`0xa5`/`0xad`, e.g. `0x6b2de675` on 2026-12-25).
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import socket
import subprocess
import sys
import time


POISON_PATTERNS = [
    ("00", "all-zero baseline"),
    ("41", "ASCII 'A' baseline"),
    ("25", "poison 0x25 (0101 -> 0010)"),
    ("52", "reversed 0x52 (0010 -> 0101)"),
    ("2d", "poison 0x2d (1101 -> 0010)"),
    ("d2", "reversed 0xd2 (0010 -> 1101)"),
    ("a5", "poison 0xa5 (0101 -> 1010)"),
    ("5a", "reversed 0x5a (1010 -> 0101)"),
    ("ad", "poison 0xad (1101 -> 1010)"),
    ("da", "reversed 0xda (1010 -> 1101)"),
    ("4b", "weak 0x4b (1011 -> 0100)"),
    ("35", "0x35 (0101 -> 0011)"),
    ("def", "default iputils/BSD payload"),
]


def run_ping(host: str, count: int, size: int, pattern: str | None, interface: str | None) -> tuple[int, int, str]:
    is_mac = platform.system() == "Darwin"
    cmd = ["ping", "-c", str(count), "-s", str(size)]
    if is_mac:
        cmd += ["-i", "0.1", "-W", "1000"]
        if interface:
            cmd += ["-b", interface]
    else:
        cmd += ["-i", "0.06", "-W", "1"]
        if interface:
            cmd += ["-I", interface]
    if pattern and pattern != "def":
        cmd += ["-p", pattern]
    cmd.append(host)

    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = proc.stdout + "\n" + proc.stderr
    m = re.search(r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received", out)
    rtt_m = re.search(r"(?:rtt|round-trip)\s+min/avg/max(?:/\w+)?\s*=\s*([^\n]+)", out)
    rtt = rtt_m.group(1).strip() if rtt_m else "-"
    if m:
        return int(m.group(1)), int(m.group(2)), rtt
    return count, 0, f"err ({proc.returncode})"


def raw_http_get(host: str, extra_header: bytes = b"", timeout: float = 1.5) -> tuple[bool, bool, bytes]:
    """Return (tcp_connected, got_200_ok, response_bytes)."""
    req = (
        b"GET /api/v1/status HTTP/1.1\r\n"
        b"Host: " + host.encode("ascii") + b"\r\n"
        + extra_header
        + b"Connection: close\r\n\r\n"
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    connected = False
    chunks = []
    try:
        sock.connect((host, 80))
        connected = True
        sock.sendall(req)
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    except OSError:
        pass
    finally:
        sock.close()
    raw = b"".join(chunks)
    return connected, (b"200 OK" in raw[:64]), raw


def fetch_status(host: str) -> None:
    print("=== /api/v1/status (raw TCP, no '-' in request) ===")
    for _ in range(5):
        conn, ok, raw = raw_http_get(host, timeout=2.5)
        if ok and b"\r\n\r\n" in raw:
            body = raw.split(b"\r\n\r\n", 1)[1].decode("utf-8", "replace")
            try:
                data = json.loads(body)
                sys_info = data.get("system", {})
                sw_info = data.get("software", {})
                wan_info = data.get("wan", {})
                print(f"  modelId:         {sys_info.get('modelId')} ({sys_info.get('hardwareId')})")
                print(f"  groupRole:       {sys_info.get('groupRole')}")
                print(f"  softwareVersion: {sw_info.get('softwareVersion')} (update: {sw_info.get('updateStatus')} -> {sw_info.get('updateNewVersion')})")
                print(f"  uptime:          {sys_info.get('uptime')} s")
                print(f"  lan0Link:        {sys_info.get('lan0Link')}  |  wan.ethernetLink: {wan_info.get('ethernetLink')}  |  online: {wan_info.get('online')}")
                return
            except json.JSONDecodeError:
                print("  200 OK received, but JSON parse failed.")
                return
    print("  Failed to retrieve /api/v1/status after 5 attempts.")


def run_http_char_tests(host: str, trials: int) -> None:
    print(f"\n=== Single-Byte HTTP Header Tests ({trials} trials each) ===")
    cases = [
        ("none (70B)", b""),
        ("X: A (0x41)", b"X: A\r\n"),
        ("X: A*900 (975B)", b"X: " + b"A" * 900 + b"\r\n"),
        ("UserAgent: A (no '-')", b"UserAgent: A\r\n"),
        ("User-Agent: A ('-' 0x2d)", b"User-Agent: A\r\n"),
        ("X: - ('-' 0x2d)", b"X: -\r\n"),
        ("X: % ('%' 0x25)", b"X: %\r\n"),
        ("X: ! ('!' 0x21)", b"X: !\r\n"),
    ]
    for label, hdr in cases:
        conns = 0
        oks = 0
        for _ in range(trials):
            c, ok, _ = raw_http_get(host, hdr)
            conns += int(c)
            oks += int(ok)
        print(f"  {label:<26} tcp_conn={conns}/{trials}  http_200={oks}/{trials}")


def run_icmp_patterns(host: str, count: int, size: int, interface: str | None) -> None:
    epoch_hex = f"0x{int(time.time()):08x}"
    ts_note = "no struct timeval timestamp" if size < 16 else f"includes timeval={epoch_hex}"
    print(f"\n=== ICMP Pattern Checks (size={size}B [{ts_note}], count={count}) ===")
    for pat, desc in POISON_PATTERNS:
        tx, rx, rtt = run_ping(host, count, size, pat, interface)
        print(f"  pat={pat:<4} ({desc:<28}): {rx:>2}/{tx:<2}  rtt={rtt}")


def run_2d_sweep(host: str, count: int, size: int, interface: str | None) -> None:
    print(f"\n=== Multi-PID 2D Byte Sweep (size={size}B, count={count} x 2 PIDs) ===")
    bad_rows = []
    for hi in range(16):
        pat = "".join(f"{hi:x}{lo:x}" for lo in range(16))
        tx1, rx1, _ = run_ping(host, count, size, pat, interface)
        tx2, rx2, _ = run_ping(host, count, size, pat, interface)
        rx, tx = rx1 + rx2, tx1 + tx2
        print(f"  row 0x{hi:x}_: {rx}/{tx}")
        if rx <= tx // 2:
            bad_rows.append(hi)

    bad_cols = []
    for lo in range(16):
        pat = "".join(f"{hi:x}{lo:x}" for hi in range(16))
        tx1, rx1, _ = run_ping(host, count, size, pat, interface)
        tx2, rx2, _ = run_ping(host, count, size, pat, interface)
        rx, tx = rx1 + rx2, tx1 + tx2
        print(f"  col 0x_{lo:x}: {rx}/{tx}")
        if rx <= tx // 2:
            bad_cols.append(lo)

    if bad_rows and bad_cols:
        print("\n=== Intersection Matrix (bad rows x bad cols, 3 PIDs each) ===")
        header = "       " + "  ".join(f"_{lo:x}  " for lo in bad_cols)
        print(header)
        for hi in bad_rows:
            cells = []
            for lo in bad_cols:
                rxs = [run_ping(host, count, size, f"{hi:x}{lo:x}", interface)[1] for _ in range(3)]
                cells.append(f"{sum(rxs):>2}/{count * 3}")
            print(f"  0x{hi:x}_: " + "  ".join(cells))
    else:
        print("\n  No degraded byte rows/columns detected.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe a Nest Wifi / Google Wifi router for unidirectional RGMII RX byte-pattern drops."
    )
    parser.add_argument("host", help="IP address of the Nest Wifi router (e.g. 192.168.0.18)")
    parser.add_argument("-c", "--count", type=int, default=8, help="ICMP echo count per pattern (default: 8)")
    parser.add_argument(
        "-s",
        "--size",
        type=int,
        default=14,
        help="ICMP payload size in bytes (default: 14 to avoid iputils 16-byte timestamp; pass 1472 for full MTU)",
    )
    parser.add_argument("-I", "--interface", help="Optional source network interface")
    parser.add_argument("--http-trials", type=int, default=4, help="Trials per HTTP header case (default: 4)")
    parser.add_argument("--sweep", action="store_true", help="Also run 16-row + 16-col 2D byte sweep")
    args = parser.parse_args()

    fetch_status(args.host)
    run_icmp_patterns(args.host, args.count, args.size, args.interface)
    run_http_char_tests(args.host, args.http_trials)
    if args.sweep:
        run_2d_sweep(args.host, min(args.count, 6), args.size, args.interface)
    return 0


if __name__ == "__main__":
    sys.exit(main())
