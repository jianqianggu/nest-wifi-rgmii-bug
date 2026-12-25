# Google Nest Wifi (H2D / MISTRAL): Reproducible Unidirectional RGMII RX Byte-Pattern Packet Corruption

A **Google Nest Wifi Router (1st-gen H2D, board `MISTRAL`)** in Bridge Mode can be **deterministically wedged in ~13 seconds** into a persistent state where its internal **`QCA8334` switch → `QCS404` CPU (`dwmac-qcom-ethqos`) RGMII RX** path silently drops **90–100% of incoming Ethernet frames containing any of four exact raw byte values: `0x25`, `0x2d`, `0xa5`, `0xad`** — all four combinations of **`RXD[2:0]: 101 → 010`** on the rising→falling RGMII clock edge (`RXD[3]` don't-care), while their edge-reversed counterparts (`0x52`, `0xd2`, `0x5a`, `0xda`) pass normally.

- **Reproduced 2-for-2 across two physical units on latest firmware:** confirmed on Unit #1 (`14150.883.1264` initial field failure after 6.8 days uptime + `14150.883.1377` on-demand repro in 13.1 s) and on a **brand-new factory-fresh Unit #2** (`14150.883.1377`, wedged on the **very first 14.5 s run** of `repro.py` with zero reboot).
- **Exact trigger:** pushing ~1.7 Gbps full-duplex L2 traffic across the `QCA8334` switch between its two RJ45 ports **concurrently** with moderate CPU traffic (`HTTP` + duplex `ICMP`) into the `QCS404` CPU. Running the exact same CPU traffic (plus 86 Mbps UDP) with *no* switch pass-through passes 100% cleanly (`5,000/5,000` ICMP, `450/450` HTTP).
- **Persistent until cold reboot:** once wedged, the router does **not** reboot and stays persistently broken even after sitting completely idle/cool, and swapping the external LAN/WAN cables does not clear it. Only a ~30-second cold power-cycle restores 0% loss (`3,200/3,200` across all 256 bytes).

## Hardware & Firmware

| Field | Value |
| --- | --- |
| Model | Google Nest Wifi Router (`H2D`) |
| Board / Hardware ID | `MISTRAL` (`MISTRAL D2B-A2B-A3Q-I54`, 2 distinct units verified) |
| SoC / Ethernet MAC | Qualcomm `QCS404` (`dwmac-qcom-ethqos`, RGMII) |
| Ethernet Switch | Qualcomm Atheros `QCA8334` (2 external RJ45 ports + RGMII CPU port) |
| Mode | Bridge Mode (`system.groupRole: "none"`) |
| Firmware tested | `14150.883.1264` (original failure) and **`14150.883.1377`** (on-demand repro) |

## Topology

```text
[Upstream Router 192.168.0.1] ── RJ45 Port A ──► [ QCA8334 Switch ] ◄── RJ45 Port B ── [Host B (192.168.0.25)]
       │                                                  ║
       │                                      Internal RGMII bus (RX fault)
       ▼                                                  ║
[Host A (192.168.0.12)]                            [ QCS404 CPU ]
 (1000Mb/s Full Duplex)                                   │
                                        [192.168.0.18 + Nest Wi-Fi AP]
                                                          │
                                                [Wi-Fi clients / speaker]
```

*(In Bridge Mode, `/api/v1/status` reports `system.lan0Link: true` and `wan.ethernetLink: false` regardless of which cable is in LAN vs WAN, even while both RJ45 ports are linked and forwarding L2 frames.)*

## 13-Second On-Demand Reproducer (`repro.py`)

Both scripts in this repo use only Python 3 stdlib and system `ping` (no root required).

1. Start the TCP partner on **Host B** (wired to the Nest Wifi's second RJ45 port):
   ```bash
   python3 repro.py partner --bind 192.168.0.25
   ```
2. Run the trigger from **Host A** (wired on the upstream side of the Nest Wifi):
   ```bash
   python3 repro.py trigger --router 192.168.0.18 --partner 192.168.0.25
   ```
3. Verify the latched fault (works even on days when `int(time.time())` contains `0x2d` by using `-s 14` to omit `iputils`'s 16-byte `struct timeval` timestamp):
   ```bash
   python3 probe.py 192.168.0.18
   ```

> **Warning:** `repro.py trigger` intentionally wedges the Nest Wifi's internal RGMII RX path into the persistent failure state; a ~30-second cold power-cycle is needed to recover.

### Controlled Isolation Matrix (all on `14150.883.1377`)

Before triggering, baseline health was verified with **3,200 full-MTU (1,518 B) frames (~4.86 MB)** across 12 worst-case SSO patterns plus all 256 byte values: **3,200/3,200 (0.000% loss)**, and 15 idle-to-active EEE wakeup cycles (`0.3 s`–`12 s` idle): **75/75 (0% loss)**.

| Test on `14150.883.1377` | Switch L2 TCP (`A ↔ B`) | UDP → CPU | HTTP + Duplex ICMP → CPU | Result |
| --- | --- | --- | --- | --- |
| Single-var ICMP ramp (50 → 500 pps, 2× 200 pps) | 0 Mbps | 0 Mbps | 4,000/4,000 ICMP | Clean (`10/10` all patterns) |
| Single-var UDP (25 s) | 0 Mbps | 89 Mbps | — | Clean (`10/10` all patterns) |
| 5×25s burst stress (no duplex ICMP) | 719/924 Mbps | 219 Mbps | HTTP only (no ICMP flood) | Clean (`10/10` quiet, `120/120` mid-load) |
| **Control (`PAIR1`, 12.4 s)** | **0 Mbps** | **86 Mbps** | **450/450 HTTP + 5,000/5,000 ICMP** | **Clean (`10/10` all patterns, `up: 286→300 s`)** |
| **Trigger (`PAIR2`, 13.1 s)** | **859/844 Mbps** | **0 Mbps** | **0/16 HTTP + 8/1,400 ICMP** | **WEDGED persistently (no reboot, `up: 302→672 s+`)** |
| **Unit #2 first-try (`repro.py`, 14.5 s)** | **839/830 Mbps** | **0 Mbps** | **0/18 HTTP + 7/1,400 ICMP** | **WEDGED persistently on 1st try (no reboot, L2 `220/220` clean)** |
| Combined all-4 (52 s sustained) | 457/500 Mbps | 65 Mbps | 2/68 HTTP + 9/5,400 ICMP | Hung at ~2 s → **hardware watchdog reboot** at 42 s |

## Multi-Unit Confirmation (2/2 Distinct Units Reproduced)

To rule out a single defective unit, a **brand-new factory-fresh second `H2D` (`MISTRAL D2B-A2B-A3Q-I54`, distinct MAC)** was wired into the exact same cables, updated from factory firmware `12871.24.10` to **`14150.883.1377`**, and placed in Bridge Mode.

- **Clean baseline on Unit #2 (`uptime: 1,949 s`):** `probe.py -c 10 -s 14` passed **10/10 (0% loss)** across all 13 ICMP patterns (`00, 41, 25, 52, 2d, d2, a5, 5a, ad, da, 4b, 35, def`), **4/4 `200 OK`** across all 8 HTTP header cases (including `User-Agent: A`, `X: -`, `X: %`), and **10/10** from Host B on the opposite RJ45 port.
- **Wedged on the very first run of `repro.py` (`14.5 s`):** `switch_tcp = 839 tx / 830 rx Mbps`, `http = 0 ok / 18 err`, `duplex_icmp = 7/1,400` — nearly identical to Unit #1 (`859/844 Mbps`, `0/16`, `8/1,400`).
- **Zero reboot, spotless L2 switch pass-through:** Host B's wired link stayed at `1000 Mb/s` with zero carrier changes (`carrier_changes` unchanged), Unit #2's 2.4 GHz and 5 GHz Wi-Fi AP stayed up at 100% signal, and full-MTU (`1,472 B`) L2 switch pass-through across `QCA8334` remained **100.0% lossless** (`120/120` Host A → Host B across `def/00/25/2d/52/ff`; `100/100` Host B → upstream router across `def/00/25/2d/52`).

| Metric (post-trigger, `14150.883.1377`) | Unit #1 (`H2D` / `MISTRAL`) | Unit #2 (`H2D` / `MISTRAL`, brand-new) |
| --- | --- | --- |
| Clean baseline before `repro.py` | `3,200/3,200` (1,472 B), `4/4` HTTP | `130/130` (13 patterns), `32/32` HTTP |
| Trigger burst (`repro.py`) | `13.1 s`, `859/844 Mbps`, `8/1,400` ICMP | `14.5 s`, `839/830 Mbps`, `7/1,400` ICMP |
| Reboot / RJ45 link drop | None (`uptime` continuous) | None (`carrier_changes` unchanged, Wi-Fi live) |
| `QCA8334` L2 pass-through (`1,472 B`) | `10/10` (`-p 25`) | **`220/220` (0% loss)** (`def, 00, 25, 2d, 52, ff`) |
| Poison set `{25, 2d, a5, ad}` (`sz=14`) | **0–2/18** each (`4/72` total, 5.6%) | **`0/38` each (`0/152` total, 0.0%)** |
| Weak pattern `0x4b` (`sz=14`) | `6/18` (33%) | **`0/38` (0.0%)** |
| Reversed `{52, d2, 5a, da}` (`sz=14`) | `14–17/18` (78–94%) | `2–3/20` (10–15%) |
| Benign (`0x41`, `0x53`, `0xff` @ `sz=14`) | `15/18` (`0x00`, 83%) | `8–9/38` (`21–24%`); `1,472 B 0xaa` `3/10`, `0x00` `2/10` |
| HTTP port 80 (`GET /api/v1/status`) | `4/4` without `-`/`%`, **`0/14`** with `-`/`%` | TCP SYN connects `4/20`, `0/20` HTTP `200 OK` |

Unit #2's even harsher post-wedge loss on benign/reversed frames (~75–85% loss vs ~17% on Unit #1, while `{0x25, 0x2d, 0xa5, 0xad, 0x4b}` drop **`0/190` = 0.0%**) is consistent with normal silicon/board PVT (process/voltage/temperature) margin variation around the same miscalibrated RGMII RX clock-delay state: Unit #2's slipped sampling edge clips not only the worst-case `RXD[2:0]: 101 → 010` odd-mode crosstalk transitions, but also additional transitions present in the router's own Ethernet/IP headers (`0xf8`, `0x93`, `0xd0`, `0xc0` all measured `0/20` repeated at `sz=14`).

## Exact Failure Signature (Reproduced Live on `14150.883.1377`)

### 1. Exact 4-Byte Poison Set: `RXD[2:0] = 101 → 010` (`RXD[3]` Don't-Care)

Measured >8 minutes after `PAIR2` stopped (router completely idle, zero reboot) using 3 separate `ping` PIDs × 6 packets at `sz=14` (omitting `struct timeval` so epoch bytes don't interfere, and averaging across 3 PIDs so random ICMP IDs containing `0x25`/`0x2d` don't cause false positives):

| Poison byte | Rising `RXD[3:0]` | Falling `RXD[3:0]` | Multi-PID pass | Reversed nibbles (`010 → 101`) | Reversed pass |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`0x25`** | `0 1 0 1` | `0 0 1 0` | **1/18 (6%)** | `0x52` (`0010 → 0101`) | **16/18 (89%)** |
| **`0x2d`** | `1 1 0 1` | `0 0 1 0` | **0/18 (0%)** | `0xd2` (`0010 → 1101`) | **17/18 (94%)** |
| **`0xa5`** | `0 1 0 1` | `1 0 1 0` | **2/18 (11%)** | `0x5a` (`1010 → 0101`) | **16/18 (89%)** |
| **`0xad`** | `1 1 0 1` | `1 0 1 0` | **1/18 (6%)** | `0xda` (`1010 → 1101`) | **14/18 (78%)** |
| *(baseline)* `0x00` | `0 0 0 0` | `0 0 0 0` | 15/18 (83%) | — | — |
| *(weak)* `0x4b` | `1 0 1 1` | `0 1 0 0` | 6/18 (33%) | `0xb4` (`0100 → 1011`) | 6/6 (100%) |

- In RGMII DDR mode, low nibble `B[3:0]` clocks on rising `RXC` and high nibble `B[7:4]` clocks on falling `RXC`.
- All four failing bytes are the exact 4 combinations of `RXD[3]` (`0→0`, `1→0`, `0→1`, `1→1`) where the three adjacent traces **`RXD[2:0]` transition `101 → 010`** on the falling clock edge — i.e., **center victim `RXD[1]` rising (`0→1`) while both flanking aggressors `RXD[2]` and `RXD[0]` fall (`1→0`) simultaneously** (textbook worst-case odd-mode capacitive crosstalk slowing `RXD[1]`'s rising edge past the falling-edge setup window when the RGMII RX DLL/delay is miscalibrated).
- The exact same fault appears identically from **Host B** (`192.168.0.25`, opposite RJ45 port): `sz=14` `00: 9/10`, `52: 8/10`, `d2: 8/10`, `5a: 7/10` vs **`25: 0/10`**, **`2d: 0/10`**, **`a5: 0/10`** — while Host B ↔ Upstream Router (`192.168.0.1`) pass-through stays **10/10 (0% loss)** on `1472 B -p 25`.

### 2. Single-Byte HTTP Reproducer (Proves Unidirectional RX-Only Fault)

Measured on the live reproduced fault (`14150.883.1377`, `uptime: 663–672 s`, from Host B → `192.168.0.18:80/api/v1/status`):

| Request variant | Added byte | TCP `conn` | HTTP `200 OK` |
| --- | --- | :---: | :---: |
| Minimal `GET /api/v1/status` (70 B) | — | 4/5 | **4/4** |
| `X: ` + 900× `'A'` (975 B) | `0x41` | 5/5 | **3/5** |
| `UserAgent: A` (85 B, no hyphen) | — | 4/5 | **4/4** |
| **`User-Agent: A` (86 B)** | **`'-'` (`0x2d`)** | 4/5 | **0/4 (100% drop)** |
| **`X: -` (76 B)** | **`'-'` (`0x2d`)** | 5/5 | **0/5 (100% drop)** |
| **`X: %` (76 B)** | **`'%'` (`0x25`)** | 5/5 | **0/5 (100% drop)** |

- **Strictly unidirectional (RX only):** Every `200 OK` returns the router's full 1,358-byte HTTP+JSON response intact even though it contains multiple `'-'` (`0x2d`) bytes (`Content-Length`, `utf-8`, `stable-channel`, `D2B-A2B-A3Q-I54`).
- **Why copper cabling is ruled out:** Both 100BASE-TX (`x^11 + x^9 + 1`) and 1000BASE-T (`x^33 + x^13 + 1`) LFSR-scramble data on twisted-pair copper, and `1.405 ms` min RTT for a 1,518-byte frame (`-s 1472 -p 00` on Dec 22) is physically impossible on unscrambled 10BASE-T (≥ `2.43 ms` serialization alone).
- **Why `curl` and TLS fail:** `curl` sends `User-Agent: curl/...` (contains `'-'` = `0x2d`), and any encrypted TLS/DNS/OTA packet contains random bytes across `0x00–0xff`, hitting one of `{0x25, 0x2d, 0xa5, 0xad}` with probability `1 - (252/256)^N` (>99% by 300 bytes).

### 3. Bonus Diagnostic Gotcha: Unix Epoch `0x2d` Timestamp in Linux `ping`

On Dec 25, 2026 (`03:43 UTC`), `int(time.time()) = 0x6b2de675` happened to contain `0x2d` in byte 2. Because `iputils ping` writes a 16-byte `struct timeval` at payload offset 0 whenever `size >= 16` (overwriting `-p 00`), `ping -s 8 -p 00` passed **10/10** while `ping -s 16 -p 00` immediately collapsed to **1/10**! `probe.py` therefore defaults to `-s 14` (`< 16`) so pattern tests are immune to the current Unix timestamp.

## Additional Isolation Facts (Dec 21–22 Original Incident)

- **Wi-Fi ingress was clean:** A Wi-Fi client directly on the Nest Wifi AP got `10/10 (0% loss)` pinging `192.168.0.18`, while pinging `192.168.0.1` through the Nest Wifi's Ethernet uplink suffered 70–100% loss. A Google Home speaker on the Nest Wifi AP showed `connected: false`, `setup_state: 52` and immediately recovered (`connected: true`, `setup_state: 60`) after roaming to the upstream router.
- **Swapping LAN and WAN cables (without rebooting, `uptime: 638,410 s`) did not fix it:** both RJ45 ports hit the exact same 100% drops into `192.168.0.18`, proving the fault sits on the single shared internal `QCA8334 ↔ QCS404` RGMII CPU bus.
- **Cold power-cycle (30 s unplugged) completely clears it:** restored `0%` loss across all 256 bytes, restored Host B's port from `100 Mb/s` back to `1000 Mb/s`, and unblocked the stalled `14150.883.1377` OTA download.

## Likely Mechanism for Engineering Investigation

The `PAIR1` vs `PAIR2` trigger shows that **CPU-only load (`86 Mbps UDP + 450 HTTP + 5,000 duplex ICMP`) never wedges the link**, whereas **simultaneous ~1.7 Gbps `QCA8334` L2 switching + concurrent `QCS404` RGMII duplex traffic** wedges it in <13 seconds (and adding UDP pushes it into a full ~42-second hardware watchdog reboot).

Likely suspects inside the `QCS404` (`dwmac-qcom-ethqos`) ↔ `QCA8334` subsystem:
1. **RGMII `ethqos` DMA/TX-timeout recovery or `QCA8334` flow-control/buffer stall** triggering a partial MAC/DMA reset (`stmmac_reset_subtask` / `ethqos_dll_configure`) that leaves the `QCS404` `SDCC_DLL_CONFIG` / `PRG_RCLK_DLY` RX clock-delay miscalibrated while `QCA8334` keeps clocking `RXC`.
2. **Simultaneous peak switching current / rail droop** across the `QCA8334` + `QCS404` during full-duplex 1.7 Gbps switching + RGMII CPU traffic causing the `ethqos` RGMII DLL to lose lock and latch into a skewed phase until cold reset.
