# Google Nest Wifi (H2D / MISTRAL): Unidirectional RGMII RX Byte-Pattern Packet Drops

My Google Nest Wifi Router (1st-gen H2D, board `MISTRAL`) running in Bridge Mode stopped passing normal traffic after ~6.8 days of uptime. Instead of losing link or dropping packets randomly, its Ethernet ingress was silently dropping **100% of frames containing specific raw byte values** (`0x25`, `0x2d`, `0x35`, `0xa5`), while passing full 1,518-byte frames filled with `0x00` or `0x41`.

Swapping the external LAN and WAN Ethernet cables did not change the behavior; traffic passed through both external ports cleanly when hardware-switched port-to-port, while traffic from *either* port into the router's CPU hit the exact same drops. A 30-second cold power-cycle fixed it completely (0% loss across all byte patterns, downstream port restored from 100 Mb/s to 1000 Mb/s, and a stalled OTA update immediately completed).

The evidence points to an internal **QCA8334 switch → QCS404 CPU (`dwmac-qcom-ethqos`) RGMII RX** timing/register fault.

## Hardware & Firmware

| Field | Value |
| --- | --- |
| Model | Google Nest Wifi Router (`H2D`) |
| Board / Hardware ID | `MISTRAL` (`MISTRAL D2B-A2B-A3Q-I54`) |
| SoC / Ethernet MAC | Qualcomm `QCS404` (`dwmac-qcom-ethqos`, RGMII) |
| Ethernet Switch | Qualcomm Atheros `QCA8334` (2 external RJ45 ports + RGMII CPU port) |
| Mode | Bridge Mode (`system.groupRole: "none"`) |
| Firmware during fault | `14150.883.1264` (`stable-channel`), uptime `591,046 s` (~6.8d) → `638,585 s` (~7.4d) |
| Firmware after recovery | `14150.883.1377` (downloaded immediately after cold reboot) |

## Topology

```text
[Upstream Router 192.168.0.1] ── RJ45 Port A ──► [ QCA8334 Switch ] ◄── RJ45 Port B ── [Wired Client B (192.168.0.25)]
       │                                                  ║
       │                                      Internal RGMII bus (RX fault)
       ▼                                                  ║
[Wired Client A (192.168.0.12)]                    [ QCS404 CPU ]
   (1000Mb/s Full Duplex)                                 │
                                        [192.168.0.18 + Nest Wi-Fi AP]
                                                          │
                                                [Wi-Fi clients / speaker]
```

*(Note: In Bridge Mode, `/api/v1/status` reported `system.lan0Link: true` and `wan.ethernetLink: false` both before and after swapping the two RJ45 cables, even though both ports were linked and forwarding L2 frames.)*

## How the Fault Looked

- Wi-Fi clients associated to the Nest Wifi AP lost internet (e.g. a Google Home speaker showed `connected: false`, `setup_state: 52` on the Nest Wifi BSSID, and immediately went back to `connected: true`, `setup_state: 60` once it roamed to the upstream router).
- `curl http://192.168.0.18/api/v1/status` timed out 100% of the time — because `curl` sends `User-Agent: curl/8.5.0`, which contains `'-'` (`0x2d`).
- Standard `iputils ping 192.168.0.18` failed 100% — because its default payload counts `0x10..0xff` and hits `0x25` and `0x2d`.
- Any encrypted/random traffic (TLS, HTTPS, DNS, OTA updates) hit one of the bad bytes in nearly every packet and stalled.

## Reproducers & Measurements

All wired tests below were run from a Linux host on the upstream router (`192.168.0.12`, 1000Mb/s Full Duplex) and a second Linux host (`192.168.0.25`, ASIX AX88179 USB 3.0 GbE) plugged directly into the Nest Wifi's other RJ45 port.

### 1. Full-MTU frames pass on `0x00`/`0xaa`, drop 100% on `0x25`

Control checks from `192.168.0.12` to `192.168.0.1`, `192.168.0.25`, and `192.168.0.30` with `ping -c 8 -s 1472 -p 25` returned **24/24 (0% loss)**.

To the Nest Wifi (`192.168.0.18`):

| Command (`192.168.0.12` → `192.168.0.18`) | Frame size | Result | Min RTT |
| --- | ---: | --- | ---: |
| `ping -c 8 -s 1472 -p 00` | 1,518 B | 8/8 (0% loss) | 1.405 ms |
| `ping6 -c 8 -s 1400 -p 00` (link-local) | 1,466 B | 8/8 (0% loss) | — |
| `ping6 -c 8 -s 1400 -p aa` (link-local) | 1,466 B | 8/8 (0% loss) | — |
| `ping -c 8 -s 1472` (default pattern) | 1,518 B | **0/8 (100% loss)** | — |
| `ping -c 8 -s 1472 -p 25` | 1,518 B | **0/8 (100% loss)** | — |
| `ping6 -c 8 -s 1400 -p 25` (link-local) | 1,466 B | **0/8 (100% loss)** | — |

This rules out the Ethernet cable: both 100BASE-TX (`x^11 + x^9 + 1`) and 1000BASE-T (`x^33 + x^13 + 1`) LFSR-scramble data on the twisted pair, so raw byte values do not exist on copper. Unscrambled 10BASE-T is physically impossible at `1.405 ms` RTT for a 1,518-byte frame (10BASE-T serialization alone takes >= `2.43 ms` round-trip). The bit corruption has to happen on an unscrambled parallel bus (RGMII).

### 2. Single-character HTTP repro (proves RX-only, intra-byte)

Raw TCP HTTP/1.1 requests to `http://192.168.0.18:80/api/v1/status` (5 attempts each; `conn` = TCP handshake succeeded, `200 OK` = full response received):

| Extra header | Request size | Added byte | `conn` | `200 OK` |
| --- | ---: | --- | :---: | :---: |
| *(none)* | 70 B | — | 5/5 (2nd run: 2/5) | 5/5 (2/2) |
| `X: A` | 76 B | `0x41` | 4/5 | 4/4 |
| `X: ` + 900× `A` | 975 B | `0x41` | 4/5 | 4/4 |
| `UserAgent: A` | 85 B | — | 4/5 | 4/4 |
| `X: !` | 76 B | `0x21` | 5/5 | 5/5 |
| `X: .` | 76 B | `0x2e` | 4/5 | 3/4 |
| **`User-Agent: A`** | 86 B | **`'-'` (`0x2d`)** | 4/5 | **0/4** |
| **`X-P: A`** | 78 B | **`'-'` (`0x2d`)** | 4/5 | **0/4** |
| **`X: -`** | 76 B | **`'-'` (`0x2d`)** | 4/5 | **0/4** |
| **`X: ` + 40× `A` + `-`** | 116 B | **`'-'` (`0x2d`)** | 4/5 | **0/4** |
| **`X: %`** | 76 B | **`'%'` (`0x25`)** | 2/5 | **0/2** |

- **Unidirectional (RX only):** Every `200 OK` returned the router's full 1,358-byte HTTP+JSON response intact, even though the response contains multiple `'-'` (`0x2d`) bytes (`Content-Length`, `utf-8`, `stable-channel`, `D2B-A2B-A3Q-I54`).
- **Intra-byte:** A single `0x2d` dropped the packet regardless of the adjacent bytes (`'r'`, `'X'`, `' '`, `'A'` before it; `'A'`, `'P'`, `'\r'` after it).
- The ~10–20% loss on TCP SYNs and safe pings matches the chance that random header fields (ephemeral port, TCP seq/ack, IP ID, checksum, or FCS) contain one of the poison bytes.

### 3. 2D byte sweep & RGMII nibble transitions

Row/column group sweep across `0x00–0xff` (`ping -c 6 -s 56 -p <pat> 192.168.0.18`), then per-byte checks on the failing rows × columns (packets received out of 6):

| High \ Low | `_5` (`0101`) | `_8` (`1000`) | `_b` (`1011`) | `_d` (`1101`) | `_e` (`1110`) |
| --- | :---: | :---: | :---: | :---: | :---: |
| `0x2_` (`0010`) | **0/6** | 2/6 | 5/6 | **0/6** | 3/6 |
| `0x3_` (`0011`) | **0/6** | 5/6 | 6/6 | 3/6 | 4/6 |
| `0x4_` (`0100`) | 5/6 | 2/6 | **1/6** | 5/6 | 5/6 |
| `0x6_` (`0110`) | 5/6 | 6/6 | 5/6 | 6/6 | 4/6 |
| `0x8_` (`1000`) | 3/6 | 6/6 | 3/6 | 4/6 | 5/6 |
| `0xa_` (`1010`) | **0/6** | 5/6 | 4/6 | 2/6 | 5/6 |
| `0xd_` (`1101`) | 4/6 | 5/6 | 6/6 | 5/6 | 4/6 |
| `0xe_` (`1110`) | 6/6 | 4/6 | 3/6 | 5/6 | 6/6 |
| `0xf_` (`1111`) | 5/6 | 5/6 | 5/6 | 5/6 | 5/6 |

- Zero-transition bytes (`00, 11, 22, …, ff`): **66/80 (82.5% pass)**.
- In RGMII DDR mode, the low nibble `B[3:0]` is clocked on the rising edge of `RXC` and the high nibble `B[7:4]` on the falling edge:

| Poison byte | Rising `RXD[3:0]` | Falling `RXD[3:0]` | Pass rate | Reversed nibbles | Reversed pass rate |
| :---: | :---: | :---: | :---: | :---: | :---: |
| `0x25` | `0101` | `0010` | **0/6** | `0x52` (`0010 → 0101`) | 4/5 |
| `0x2d` | `1101` | `0010` | **0/6** | `0xd2` (`0010 → 1101`) | 5/5 |
| `0x35` | `0101` | `0011` | **0/6** | `0x53` (`0011 → 0101`) | 6/6 *(row `0x5_`)* |
| `0xa5` | `0101` | `1010` | **0/6** | `0x5a` (`1010 → 0101`) | 6/6 *(row `0x5_`)* |

All four `0/6` bytes share the exact rising→falling transition **`RXD[2]: 1→0` with `RXD[1]: 0→1`** (and `RXD[0]=1` on the rising edge). Reversing the edge order restores normal delivery — characteristic of falling-edge RGMII RX setup/hold skew or simultaneous-switching crosstalk on `RXD[2]`/`RXD[1]`.

### 4. Isolating the fault to the internal QCA8334 → QCS404 RGMII bus

1. **Wi-Fi to CPU was clean:** A Wi-Fi client directly associated to the Nest Wifi AP got `10/10 (0% loss)` pinging `192.168.0.18`, while pinging `192.168.0.1` across the Nest Wifi's Ethernet uplink suffered 70–100% loss.
2. **Swapping LAN and WAN cables (without rebooting, uptime continuous at `638,410 s`):**
   - Client B (`192.168.0.25`) logged Ethernet carrier loss and recovery during the 14-second swap, confirming direct attachment to one of the Nest Wifi's ports.
   - **Both** `192.168.0.12 → 192.168.0.18` and `192.168.0.25 → 192.168.0.18` still dropped **100%** of `56B`, `1472B`, `-p 25`, and `-p 2d` pings, and `curl` still timed out.
   - **Port-to-port pass-through** (`192.168.0.25 ↔ 192.168.0.1` / `192.168.0.12`, switched inside the QCA8334 without hitting the CPU RGMII link) did **not** hit the 100% poison-byte drop (`50/50` on `-p 2d`, `50/50` on default `1472B`, `48/50` on `-p 25`). Client B's port had, however, downgraded to `100 Mb/s` with intermittent burst loss (`0–27%` at 1,472 B).

### 5. Cold power-cycle recovery & 56-hour follow-up

After unplugging power for ~30 seconds:

| Test | Before power-cycle (`14150.883.1264`) | After cold boot (`uptime 52–202 s`) | 56 h later on `14150.883.1377` (`uptime 201,407 s`) |
| --- | --- | --- | --- |
| `curl /api/v1/status` | Timeout | `200 OK` | `200 OK` |
| `192.168.0.12 → 192.168.0.18` (`-p 25`, `-p 2d`) | 0/10 (100% loss) | 10/10 (0% loss) | 10/10 (0% loss) |
| `192.168.0.12 → 192.168.0.18` (`-p 35`, `-p a5`, `def`, `IPv6 -p 25`) | 0/10 (100% loss) | 10/10 (0% loss) | — |
| `192.168.0.25 → 192.168.0.18` (`56B`, `-p 25`, `-p 00`) | 0/10 on `56B`/`-p 25` | 10/10 (0% loss) | — |
| Downstream port (`192.168.0.25`) | `100 Mb/s`, burst drops | `1000 Mb/s`, 30/30 (0% loss) | — |
| OTA update (`14150.883.1377`) | Stuck `idle` (`0.0.0.0`) | Downloaded 100% immediately | Running `14150.883.1377` |

## Reproducer Script

`probe.py` (Python 3 stdlib only, no dependencies) runs the same checks against any Nest Wifi / Google Wifi router:

```bash
# Quick check: /api/v1/status (normal + hyphen-free), poison-byte pings, and HTTP single-char test
python3 probe.py 192.168.0.18

# Include a full 16x16 row/column byte sweep (requires iputils ping with -p on Linux/macOS)
python3 probe.py 192.168.0.18 --sweep
```

## Reproduction Attempts on `14150.883.1377` (Day 2.3)

At `uptime: 201,782–202,602 s` (~56 hours on `14150.883.1377`), I tried to trigger the fault on demand:

1. **RGMII SSN + switch load / thermal stress (5 cycles, ~2.5 min):**
   - Pushed **~1.64 Gbps full-duplex** (`719 Mbps TX / 924 Mbps RX`, ~30 GB total) filled with `0x25 0x2d 0x35 0xa5` between `192.168.0.12` and `192.168.0.25` across the `QCA8334` switch, simultaneously with **219 Mbps** of `0x25 0x2d 0x35 0xa5` UDP + concurrent HTTP requests directly into `192.168.0.18` (`QCS404`).
   - Quiet probes after all 5 cycles: **10/10 (0% loss)** on `0x00`, `0x25`, `0x2d`, `0x35`, `0xa5`.
   - Mid-load differential check (~1.6 Gbps switch load + ~40 Mbps RGMII SSN running concurrently): **20/20 (0% loss)** on `0x00`, `0x25`, `0x2d`, `0x35`, `0xa5`, and default payload (**120/120**). Client B stayed locked at `1000 Mb/s` with `0` link flaps and `0` RX/TX errors.
2. **Downstream RJ45 carrier drop / re-link (47 seconds down):**
   - Cycled Client B's USB Ethernet adapter off/on the Nest Wifi port (47 s carrier down, then re-linked at `1000 Mb/s`).
   - Result: **10/10 (0% loss)** on `def`, `0x00`, `0x25`, `0x2d`, `0x35`, `0xa5` from both sides, `curl /api/v1/status` `200 OK`.
3. **Historical log clue (pre-reboot on `14150.883.1264`):**
   - Client B's NetworkManager logs from the original 6.8-day run showed an unprompted double Ethernet carrier reconnect on **Dec 18 at 01:20:37 and 01:20:41** while the Nest Wifi itself did not reboot — consistent with a spontaneous `QCA8334` switch/PHY hiccup rather than continuous load.

## Open Questions / Hypotheses

Since stock Nest Wifi firmware is locked down (no shell, `ethtool -S`, or MDIO register dump) and short-term load/heat/SSN did not trigger it on `14150.883.1377`, the remaining candidates are:

1. **Spontaneous runtime RGMII RX DLL / delay register corruption or `QCA8334` switch/PHY reset event** — consistent with the unprompted Dec 18 carrier flap, the downstream port getting stuck at `100 Mb/s` until cold reboot, and zero drops under 1.64 Gbps + 219 Mbps SSN stress when healthy.
2. **Multi-day thermal/clock drift** (past ~5–7 days) or a bug specific to `14150.883.1264` that was patched in `14150.883.1377`.

I will update this repo if it recurs on `14150.883.1377`.
