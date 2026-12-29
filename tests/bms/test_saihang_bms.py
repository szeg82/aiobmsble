"""Test the Saihang BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import (
    BMSConfig,
    BMSProblem,
    BMSSample,
    Limit,
    PrbType as PT,
    Severity as Sv,
    TempSensor as TS,
    Threshold,
    TSKind,
)
from aiobmsble.bms.saihang_bms import BMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import crc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 53.25,
    "battery_charging": True,
    "battery_health": 100,
    "battery_level": 72,
    "cell_count": 16,
    "current": 5.23,
    "cycles": 137,
    "temp_count": 6,
    "temperatures": [
        TS(7.7, TSKind.CELL),
        TS(7.6, TSKind.CELL),
        TS(7.5, TSKind.CELL),
        TS(7.6, TSKind.CELL),
        TS(4.9, TSKind.MOSFET),
        TS(8.6, TSKind.AMBIENT),
    ],
    "cell_voltages": [
        3.328,
        3.328,
        3.329,
        3.328,
        3.329,
        3.329,
        3.329,
        3.329,
        3.329,
        3.329,
        3.329,
        3.328,
        3.329,
        3.329,
        3.328,
        3.326,
    ],
    "cycle_energy": 11619.15,
    "cycle_charge": 218.2,
    "delta_cell_voltage": 0.003,
    "design_capacity": 300,
    "balancing_cells": 0,
    "balancer": False,
    "charge_mosfet": True,
    "discharge_mosfet": True,
    "problem": False,
    "problem_code": 0,
    "problems": [],
    "power": 278.498,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockSaihangBleakClient(MockBleakClient):
    """Emulate a Saihang BMS BleakClient."""

    # Recorded on the same 16-cell Saihang unit, with separate register reads.
    _RESP: Final[bytes] = (
        b"\xa5\xa5\x00\x03\x7c\x00\x00\x02\x0b\x00\x00\x14\xcd\x00\x48\x00\x64\x00\x00\x55\x3c"
        b"\x00\x00\x75\xec\x00\x00\x75\x30\x00\x89\xff\xff\x00\x00\x00\x00\x26\x00\x00\x00\x00"
        b"\x00\x00\x10\x0d\x00\x0d\x00\x0d\x01\x0d\x00\x0d\x01\x0d\x01\x0d\x01\x0d\x01\x0d\x01"
        b"\x0d\x01\x0d\x01\x0d\x00\x0d\x01\x0d\x01\x0d\x00\x0c\xfe\xff\xff\xff\xff\xff\xff\xff"
        b"\xff\x00\x04\x0a\xf7\x0a\xf6\x0a\xf5\x0a\xf6\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff"
        b"\xff\xff\x0a\xdb\x0b\x00\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00"
        b"\x00\xdd\xe0\x31\xde"
    )
    _LIMITS: Final[bytes] = (
        b"\xa5\xa5\x00\x03\x28\x00\x00\xe1\x00\x00\x00\xd3\x40\x00\x0a\x0e\x10\x0e\x42\x0d\x34"
        b"\x00\x0a\x00\x00\xb8\x60\x00\x00\xb2\x20\x00\x00\xbb\x80\x00\x0a\x0b\x54\x0a\xf0\x0b"
        b"\xb8\x00\x0a\xb2\xe7"
    )

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        await super().write_gatt_char(char_specifier, data, response)

        if bytes(data) == b"\xa5\xa5\x00\x03\x00\x00\x00\x3e\xc5\xcb":
            reply = self._RESP
        elif bytes(data) == b"\xa5\xa5\x00\x03\x00\x3e\x00\x14\x25\xd8":
            reply = self._LIMITS
        else:
            pytest.fail(f"Unexpected read command: {bytes(data).hex()}")

        assert self._notify_callback, "write to characteristics but notification not enabled"
        self._notify_callback("MockSaihangBleakClient", bytearray(reply))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Saihang BMS data update."""

    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS
    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


def _with_flags(*flags: tuple[int, int]) -> bytes:
    """Toggle selected bits in a copy of the recorded telemetry and update its CRC."""
    frame = bytearray(MockSaihangBleakClient._RESP)
    for offset, bit in flags:
        # The device sends each 16-bit word most significant byte first.
        frame[offset + 1 - bit // 8] ^= 1 << (bit % 8)
    frame[-2:] = crc_modbus(frame[2:-2]).to_bytes(2, "little")
    return bytes(frame)


@pytest.mark.parametrize(
    ("offset", "bit", "kind", "level"),
    [
        (31, 15, PT.UNKNOWN, Sv.WARN),
        (33, 0, PT.CELL_OV, Sv.WARN),
        (33, 1, PT.CELL_UV, Sv.WARN),
        (33, 2, PT.PACK_OV, Sv.WARN),
        (33, 3, PT.PACK_UV, Sv.WARN),
        (33, 4, PT.CHARGE_OC, Sv.WARN),
        (33, 5, PT.DISCHARGE_OC, Sv.WARN),
        (33, 8, PT.CHARGE_OT, Sv.WARN),
        (33, 9, PT.DISCHARGE_OT, Sv.WARN),
        (33, 10, PT.CHARGE_UT, Sv.WARN),
        (33, 11, PT.DISCHARGE_UT, Sv.WARN),
        (33, 12, PT.SYSTEM_OT, Sv.WARN),
        (33, 13, PT.SYSTEM_UT, Sv.WARN),
        (33, 14, PT.FET_OT, Sv.WARN),
        (33, 15, PT.LOW_SOC, Sv.WARN),
        (35, 0, PT.CELL_OV, Sv.PROTECT),
        (35, 1, PT.CELL_UV, Sv.PROTECT),
        (35, 2, PT.PACK_OV, Sv.PROTECT),
        (35, 3, PT.PACK_UV, Sv.PROTECT),
        (35, 4, PT.CHARGE_OC, Sv.PROTECT),
        (35, 5, PT.DISCHARGE_OC, Sv.PROTECT),
        (35, 6, PT.SHORT_CIRCUIT, Sv.PROTECT),
        (35, 7, PT.OTHER, Sv.PROTECT),
        (35, 8, PT.CHARGE_OT, Sv.PROTECT),
        (35, 9, PT.DISCHARGE_OT, Sv.PROTECT),
        (35, 10, PT.CHARGE_UT, Sv.PROTECT),
        (35, 11, PT.DISCHARGE_UT, Sv.PROTECT),
        (35, 12, PT.FET_OT, Sv.PROTECT),
        (35, 13, PT.SYSTEM_OT, Sv.PROTECT),
        (35, 14, PT.SYSTEM_UT, Sv.PROTECT),
        (37, 0, PT.FET_FAILURE, Sv.FAULT),
        (37, 1, PT.FET_FAILURE, Sv.FAULT),
        (37, 2, PT.SENSOR_FAILURE, Sv.FAULT),
        (37, 4, PT.CELL_FAILURE, Sv.FAULT),
        (37, 5, PT.COMM_FAILURE, Sv.FAULT),
    ],
)
async def test_problem_flag(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, offset: int, bit: int, kind: PT, level: Sv
) -> None:
    """Check individual wire bits independently of the driver's combined code."""
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", _with_flags((offset, bit)))
    patch_bleak_client(MockSaihangBleakClient)
    async with BMS(generate_ble_device()) as bms:
        result = await bms.update()
    code_bit = {31: 0, 33: 48, 35: 32, 37: 16}[offset] + bit
    assert result.get("problem_code") == 1 << code_bit
    assert result.get("problem") is True
    assert [(p.kind, p.level) for p in result.get("problems", [])] == [(kind, level)]


async def test_combined_problems(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Keep distinct faults and the highest severity for overlapping alerts until cleared."""
    original = MockSaihangBleakClient._RESP
    flags = _with_flags((33, 12), (33, 15), (35, 13), (37, 0), (37, 1))
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", flags)
    patch_bleak_client(MockSaihangBleakClient)
    async with BMS(generate_ble_device()) as bms:
        raw = await bms.update(raw=True)
        code = raw.get("problem_code")
        assert code == 0x9000_2000_0003_0000
        assert "problems" not in raw
        assert await bms.update() == _RESULT_DEFS | {
            "problem": True,
            "problem_code": code,
            "problems": [
                BMSProblem(PT.SYSTEM_OT, Sv.PROTECT, "Ambient overtemperature"),
                BMSProblem(PT.LOW_SOC),
                BMSProblem(PT.FET_FAILURE, text="Charging MOSFET"),
                BMSProblem(PT.FET_FAILURE, text="Discharging MOSFET"),
            ],
        }
        monkeypatch.setattr(MockSaihangBleakClient, "_RESP", original)
        assert await bms.update() == _RESULT_DEFS


async def test_non_problem_bits(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Ignore reserved bits and operating states in the fault/switch word."""
    flags = _with_flags((33, 6), (33, 7), (35, 15), (37, 8), (37, 11), (37, 12), (37, 15))
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", flags)
    patch_bleak_client(MockSaihangBleakClient)
    async with BMS(generate_ble_device()) as bms:
        assert await bms.update() == _RESULT_DEFS


async def test_limits(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Check all four protection thresholds and the following telemetry read."""

    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.limits() == {
        Limit.PACK_OVP: Threshold(trip=57.6, release=54.08, delay=1.0),
        Limit.CELL_OVP: Threshold(trip=3.65, release=3.38, delay=1.0),
        Limit.PACK_UVP: Threshold(trip=45.6, release=48.0, delay=1.0),
        Limit.CELL_UVP: Threshold(trip=2.8, release=3.0, delay=1.0),
    }
    assert bms.is_connected is keep_alive_fixture
    assert await bms.update() == _RESULT_DEFS
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_limits_truncated(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """Test that a valid but truncated reply without the threshold block raises an error."""

    # valid frame (SOF, length and CRC correct), but shorter than the threshold block
    short: bytes = b"\xa5\xa5\x01\x03\x10" + bytes(16) + b"\xe4\x59"
    monkeypatch.setattr(MockSaihangBleakClient, "_LIMITS", short)
    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device())
    with pytest.raises(BMSDataError):
        await bms.limits()
    await bms.disconnect()


async def test_mismatched_replies(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """A late reply to one read must not be decoded as the other register block."""
    telemetry, limits = MockSaihangBleakClient._RESP, MockSaihangBleakClient._LIMITS
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", limits)
    monkeypatch.setattr(MockSaihangBleakClient, "_LIMITS", telemetry)
    patch_bleak_client(MockSaihangBleakClient)

    async with BMS(generate_ble_device(), config=BMSConfig(keep_alive=True)) as bms:
        with pytest.raises(BMSDataError):
            await bms.limits()
        with pytest.raises(BMSDataError):
            await bms.update()


def test_gatt_tx() -> None:
    """Check the write characteristic used for register reads."""
    assert BMS.GATT.tx == "fffb"


@pytest.mark.parametrize(
    ("wrong_response"),
    [
        b"",
        b"\xa5\xa5\x00\x03\x90\x71\x5c",
        b"\xa5\xa6" + MockSaihangBleakClient._RESP[2:],
        MockSaihangBleakClient._RESP[:3] + b"\x04" + MockSaihangBleakClient._RESP[4:],
        MockSaihangBleakClient._RESP[:-2] + b"\x00\x00",
        b"\xa5\xa5\x00\x03\x89" + MockSaihangBleakClient._RESP[5:-2] + b"\xfc\x79",
    ],
    ids=[
        "empty",
        "minimal",
        "wrong_SOF",
        "wrong_function",
        "wrong_CRC",
        "wrong_length",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
) -> None:
    """Test data up date with BMS returning invalid data."""

    patch_bms_timeout()
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", wrong_response)
    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()
