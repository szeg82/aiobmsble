"""Module to support Saihang BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSLimits, BMSSample, Limit, PrbType as PT, Severity as Sv, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    UINT16_MAX,
    BMSDp,
    BMSPrbDef,
    BMSValue,
    CellDp,
    GattDef,
    LimitDp,
    MatcherPattern,
    TempDp,
    crc_modbus,
)


class BMS(BaseBMS):
    """Saihang BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Saihang Technology", "model": "intelligent BMS"}
    GATT: ClassVar[GattDef] = GattDef(services=("fffa",), rx="fffc", tx="fffb")
    _HEAD: Final[bytes] = b"\xa5\xa5"  # beginning of frame
    _MIN_FRAME_LEN: Final[int] = 7  # min frame length, including SOF and CRC
    _READ_HOLDING: Final[int] = 0x03
    _MAX_TEMP: Final[int] = 10
    _MAX_CELLS: Final[int] = 20
    # threshold registers 0x3E..0x51 (frame offsets 129..168)
    _LIMIT_ADDR: Final[int] = 0x3E
    _LIMIT_CNT: Final[int] = 0x14
    # protection thresholds, positions include the five-byte header of the limits reply
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.PACK_OVP, "trip", 5, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "release", 9, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "delay", 13, scale=0.1),
        LimitDp(Limit.CELL_OVP, "trip", 17, scale=0.001),
        LimitDp(Limit.CELL_OVP, "release", 19, scale=0.001),
        LimitDp(Limit.CELL_OVP, "delay", 21, scale=0.1),
        LimitDp(Limit.PACK_UVP, "trip", 27, size=4, scale=0.001),
        LimitDp(Limit.PACK_UVP, "release", 31, size=4, scale=0.001),
        LimitDp(Limit.PACK_UVP, "delay", 35, scale=0.1),
        LimitDp(Limit.CELL_UVP, "trip", 39, scale=0.001),
        LimitDp(Limit.CELL_UVP, "release", 41, scale=0.001),
        LimitDp(Limit.CELL_UVP, "delay", 43, scale=0.1),
    )
    # telemetry registers 0x00..0x3D (frame offsets 5..128)
    _TELEMETRY_CNT: Final[int] = _LIMIT_ADDR
    # Normalized words: warnings, protection trips, faults only, legacy code.
    _PRB_MASK: Final[int] = 0xFF3F_7FFF_0037_FFFF
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 5, 4, True, lambda x: x / 100),
        BMSDp("voltage", 9, 4, False, lambda x: x / 100),
        BMSDp("battery_level", 13, 2, False),
        BMSDp("battery_health", 15, 2, False),
        BMSDp("cycle_charge", 17, 4, False, lambda x: x / 100),
        BMSDp("design_capacity", 25, 4, False, lambda x: x // 100),
        BMSDp("cycles", 29, 2, False),
        BMSDp(
            "problem_code",
            31,
            8,
            False,
            # Move the first (active-low) word back to bits 0..15 for compatibility.
            lambda x: ((x << 16) | ((x >> 48) ^ UINT16_MAX)) & BMS._PRB_MASK,
        ),
        BMSDp("charge_mosfet", 37, 2, False, lambda x: bool(x & 0x0200)),
        BMSDp("discharge_mosfet", 37, 2, False, lambda x: bool(x & 0x0400)),
        BMSDp("balancing_cells", 41, 2, False),
        BMSDp("cell_count", 43, 2, False, lambda x: min(x, BMS._MAX_CELLS)),
        BMSDp("temp_count", 85, 2, False, lambda x: min(x, BMS._MAX_TEMP)),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        # Warnings (offset 33). The temperature bits differ from the protection word.
        BMSPrbDef(1 << 48, PT.CELL_OV, Sv.WARN),
        BMSPrbDef(1 << 49, PT.CELL_UV, Sv.WARN),
        BMSPrbDef(1 << 50, PT.PACK_OV, Sv.WARN),
        BMSPrbDef(1 << 51, PT.PACK_UV, Sv.WARN),
        BMSPrbDef(1 << 52, PT.CHARGE_OC, Sv.WARN),
        BMSPrbDef(1 << 53, PT.DISCHARGE_OC, Sv.WARN),
        BMSPrbDef(1 << 56, PT.CHARGE_OT, Sv.WARN),
        BMSPrbDef(1 << 57, PT.DISCHARGE_OT, Sv.WARN),
        BMSPrbDef(1 << 58, PT.CHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 59, PT.DISCHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 60, PT.SYSTEM_OT, Sv.WARN, text="Ambient overtemperature"),
        BMSPrbDef(1 << 61, PT.SYSTEM_UT, Sv.WARN, text="Ambient undertemperature"),
        BMSPrbDef(1 << 62, PT.FET_OT, Sv.WARN),
        BMSPrbDef(1 << 63, PT.LOW_SOC),
        # Protection trips (offset 35).
        BMSPrbDef(1 << 32, PT.CELL_OV),
        BMSPrbDef(1 << 33, PT.CELL_UV),
        BMSPrbDef(1 << 34, PT.PACK_OV),
        BMSPrbDef(1 << 35, PT.PACK_UV),
        BMSPrbDef(1 << 36, PT.CHARGE_OC),
        BMSPrbDef(1 << 37, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 38, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 39, PT.OTHER, Sv.PROTECT, text="Charger overvoltage"),
        BMSPrbDef(1 << 40, PT.CHARGE_OT),
        BMSPrbDef(1 << 41, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 42, PT.CHARGE_UT),
        BMSPrbDef(1 << 43, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 44, PT.FET_OT),
        BMSPrbDef(1 << 45, PT.SYSTEM_OT, text="Ambient overtemperature"),
        BMSPrbDef(1 << 46, PT.SYSTEM_UT, text="Ambient undertemperature"),
        # Faults share the word at offset 37 with operating states such as MOSFETs.
        BMSPrbDef(1 << 16, PT.FET_FAILURE, text="Charging MOSFET"),
        BMSPrbDef(1 << 17, PT.FET_FAILURE, text="Discharging MOSFET"),
        BMSPrbDef(1 << 18, PT.SENSOR_FAILURE, text="Temperature sensor"),
        BMSPrbDef(1 << 20, PT.CELL_FAILURE),
        BMSPrbDef(1 << 21, PT.COMM_FAILURE, text="Analog front-end communication"),
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "service_uuid": BMS.GATT.services[0],
                "connectable": True,
            }
            for pattern in ("HL*", "SH*")
        )

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the protection thresholds from the threshold register block."""
        await self._await_msg(
            BMS._HEAD + BMS._cmd_modbus(addr=BMS._LIMIT_ADDR, count=BMS._LIMIT_CNT)
        )
        if len(self._msg) != BMS._MIN_FRAME_LEN + 2 * BMS._LIMIT_CNT:
            raise BMSDataError
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD):
            self._log.debug("incorrect SOF")
            return

        if len(data) < BMS._MIN_FRAME_LEN or len(data) != BMS._MIN_FRAME_LEN + data[4]:
            self._log.debug("incorrect frame length %d", len(data))
            return

        if data[3] != BMS._READ_HOLDING:
            self._log.debug("unexpected Modbus function %02x", data[3])
            return

        if not self._check_integrity(
            data,
            crc_modbus,
            slice(2, -2),
            slice(-2, None),
            "little",
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(BMS._HEAD + BMS._cmd_modbus(count=BMS._TELEMETRY_CNT))
        if len(self._msg) != BMS._MIN_FRAME_LEN + 2 * BMS._TELEMETRY_CNT:
            raise BMSDataError

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=result.get("cell_count", 0), start=45)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=87,
                values=result.get("temp_count", 0),
                offset=2730,
                divider=10,
                types=(TSKind.CELL,) * result.get("temp_count", 0),
            ),
        ) + BMS._decode_temp(
            self._msg,
            TempDp(
                start=107,
                values=2,
                offset=2730,
                divider=10,
                types=(TSKind.MOSFET, TSKind.AMBIENT),
            ),
        )
        result["temp_count"] = len(result["temperatures"])

        return result
