# Saihang BMS (Anenji) Documentation

## Overview

The Saihang BMS (often branded as Anenji) uses a custom Bluetooth Low Energy protocol that is heavily based on Modbus RTU, but wrapped in a proprietary frame starting with `A5 A5`. 
The BMS returns contiguous blocks of registers: a telemetry block with real-time values and a settings block with protection thresholds. The driver requests both blocks separately.

## Device Identification

- **Local Name**: `SH*`, `HL*` (e.g., SH-BMS)
- **Service UUID**: `0000fffa-0000-1000-8000-00805f9b34fb` (Short: `fffa`)
- **Service Data UUID**: `0000180a-0000-1000-8000-00805f9b34fb` (Short: `180a`, empty)
- **Notification Characteristic**: `0000fffc-0000-1000-8000-00805f9b34fb` (read/notify)
- **Write Characteristic**: `0000fffb-0000-1000-8000-00805f9b34fb` (write)

### Device Discovery

The Saihang BMS is detected using:
- A local name matching the prefix `SH` plus service UUID `fffa`, or
- The device must be connectable.

## Protocol Mechanics

### The Polling Command

Unlike some BMS devices that push data automatically, the Saihang BMS requires an active polling command to stream telemetry. The driver periodically writes a Modbus `Read Holding Registers` (0x03) command to the `fffb` characteristic.

The telemetry polling command used by the driver is:
`A5 A5 00 03 00 00 00 3E C5 CB`

- `A5 A5`: Start of Frame (SOF)
- `00`: Device ID
- `03`: Modbus Function (Read Holding Registers)
- `00 00`: Starting Register (Address 0)
- `00 3E`: Number of registers to read (62 registers = 124 bytes of data, registers `0x00`..`0x3D`)
- `CRC16`: Standard Modbus CRC-16

The `0x3E` request covers all telemetry fields, including cell voltages, temperature, MOSFET state, balancer state, MOSFET temperature, and ambient temperature.

The protection thresholds are requested separately with `A5 A5 00 03 00 3E 00 14 25 D8` (registers `0x3E`..`0x51`, 40 bytes of data). The table below gives offsets for a read starting at register zero. Subtract 124 bytes for offsets in the separate 47-byte limits reply.

### Response validation

The two reads return 131 and 47 bytes respectively, including the five-byte
header and two-byte CRC. The response omits the starting register, so the
driver checks the size against the current request before decoding it.

On a 16-cell Saihang BMS, a diagnostic read of `0x53` registers starting at
zero returned 173 bytes. Bytes 129 through 168 matched the 40-byte payload
of the separate limits read. Normal polling uses the two smaller requests.

### temperature
The telemetry block contains up to 4 standard cell NTC sensors starting at byte offset 87. However, the payload contains two additional dedicated sensors:
- **MOSFET Temperature**: Located at byte offset 107.
- **Ambient Temperature**: Located at byte offset 109.
These are now appended dynamically to the `temperatures` array so that Home Assistant can track the internal transistor and ambient case temperature independently.

### Hardware Switch States
The 16-bit word at offset 37 represents the `Fault & Switch Status Bitmask`. 
- **Bit 9 (`0x0200`)**: Charge MOSFET state
- **Bit 10 (`0x0400`)**: Discharge MOSFET state
- **Bit 13 (`0x2000`)**: AC IN state

### Supported Telemetry Memory Map

The table shows example values from several Saihang BMS telemetry captures. Byte offsets include the `A5 A5` frame header.

The driver request (`0x3E` registers) returns a 124-byte data block, which covers all supported runtime telemetry fields.

| **Field** | **Byte Offset** | **Length (bytes)** | **Hexadecimal** | **Decoded Value** | **Description** |
| --- | --- | --- | --- | --- | --- |
| **Frame Header** | 0 | 2 | a5a5 | – | Frame Header (SOF) |
| **Device ID** | 2 | 1 | 00 | 0 | Device ID |
| **Function Code** | 3 | 1 | 03 | 3 | Modbus Function Code (03 = Read Holding Registers) |
| **Payload Length** | 4 | 1 | 7c | 124 | Payload Data Length (124 bytes / 62 registers) |
| **Current** | 5 | 4 | fffffe54 | -4.28 A | Current (screenshot shows -4.40 A) |
| **Total Voltage** | 9 | 4 | 000014d6 | 53.34 V | Total Voltage (screenshot: 53.39 V) |
| **SOC** | 13 | 2 | 0063 | 99 % | Battery Level (SOC) |
| **SOH** | 15 | 2 | 0064 | 100 % | Battery Health (SOH) |
| **Cycle Charge** | 17 | 4 | 00007b55 | 315.73 Ah | Cycle Charge (Remaining Capacity) |
| **Total Charge** | 21 | 4 | 00007c11 | 317.61 Ah | Total Charge (Capacity when fully charged) |
| **Design Capacity** | 25 | 4 | 00007530 | 300.00 Ah | Design Capacity |
| **Cycle Count** | 29 | 2 | 003e | 62 | Cycle Count |
| **Legacy problem flags** | 31 | 2 | ffff | 0 | Active-low flags |
| **Warnings** | 33 | 2 | 0000 | 0 | No active warnings |
| **Protection trips** | 35 | 2 | 0000 | 0 | No active protections |
| **Faults and switches** | 37 | 2 | 2600 | 0 faults | Both MOSFETs and AC IN active |

### Active warnings, protections and faults

The driver reads the warning, protection and fault flags from three 16-bit
words in the standard telemetry reply. No additional BLE request is needed.
Each word is big-endian, with bit 0 as the least significant bit.

| Bit | Warning (offset 33) | Protection (offset 35) | Fault (offset 37) |
| ---: | --- | --- | --- |
| 0 | Cell overvoltage | Cell overvoltage | Charging MOSFET |
| 1 | Cell undervoltage | Cell undervoltage | Discharging MOSFET |
| 2 | Pack overvoltage | Pack overvoltage | Temperature sensor |
| 3 | Pack undervoltage | Pack undervoltage | — |
| 4 | Charge overcurrent | Charge overcurrent | Cell |
| 5 | Discharge overcurrent | Discharge overcurrent | Analog front-end communication |
| 6 | — | Short circuit | — |
| 7 | — | Charger overvoltage | — |
| 8 | Charge overtemperature | Charge overtemperature | — |
| 9 | Discharge overtemperature | Discharge overtemperature | — |
| 10 | Charge undertemperature | Charge undertemperature | — |
| 11 | Discharge undertemperature | Discharge undertemperature | — |
| 12 | Ambient overtemperature | MOSFET overtemperature | — |
| 13 | Ambient undertemperature | Ambient overtemperature | — |
| 14 | MOSFET overtemperature | Ambient undertemperature | — |
| 15 | Low state of charge | — | — |

The driver packs these flags into `problem_code` in four 16-bit groups.
Bits 0–15 retain the inverted word at offset 31 for compatibility. Its
individual meanings are unknown, so a set bit is reported as `UNKNOWN`.
Bits 16–31 hold faults, 32–47 protections and 48–63 warnings. Only the
flags listed above are included from the three new words. In particular,
switch states such as `0x2600` alone never indicate a fault.

The shared decoder keeps the highest severity for each distinct kind and
description.

#### Live readings

Two replies from a 16-cell BMS in Home Assistant contained `0x0000` at
offsets 33 and 35 and `0x2600` at offset 37. Both decoded to
`problem_code = 0` and an empty `problems` list.

#### Simulated alerts

The tests exercise all 34 flags individually. Each test sets one bit in a
copy of a recorded reply and recalculates the CRC. A separate test combines
several flags, then replays the original reply to verify that the alerts clear.

## Protection Thresholds (Limits)

The overvoltage and undervoltage thresholds are part of the settings block (registers `0x3E`..`0x51`) and are exposed through `BaseBMS.limits()` as `PACK_OVP`, `CELL_OVP`, `PACK_UVP` and `CELL_UVP`. The trip point, the release point, and the trip delay are decoded; the alarm values are not part of `BMSLimits` and are not decoded.

| Limit | Key | Start | Length (bytes) | Divisor | Mapped to |
| --- | --- | --- | --- | --- | --- |
| `PACK_OVP` | **pack_ov_protection** | 129 | 4 | 1000 | `trip` [V] |
| `PACK_OVP` | **pack_ov_release** | 133 | 4 | 1000 | `release` [V] |
| `PACK_OVP` | **pack_ov_delay** | 137 | 2 | 10 | `delay` [s] |
| `CELL_OVP` | **cell_ov_protection** | 141 | 2 | 1000 | `trip` [V] |
| `CELL_OVP` | **cell_ov_release** | 143 | 2 | 1000 | `release` [V] |
| `CELL_OVP` | **cell_ov_delay** | 145 | 2 | 10 | `delay` [s] |
| `PACK_UVP` | **pack_uv_protection** | 151 | 4 | 1000 | `trip` [V] |
| `PACK_UVP` | **pack_uv_release** | 155 | 4 | 1000 | `release` [V] |
| `PACK_UVP` | **pack_uv_delay** | 159 | 2 | 10 | `delay` [s] |
| `CELL_UVP` | **cell_uv_protection** | 163 | 2 | 1000 | `trip` [V] |
| `CELL_UVP` | **cell_uv_release** | 165 | 2 | 1000 | `release` [V] |
| `CELL_UVP` | **cell_uv_delay** | 167 | 2 | 10 | `delay` [s] |

The alarm values **pack_ov_alarm** (offset 125), **cell_ov_alarm** (offset 139), **pack_uv_alarm** (offset 147), and **cell_uv_alarm** (offset 161) are documented but not decoded, because `BMSLimits` only models trip, release, and delay.
