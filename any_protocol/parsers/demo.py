"""样例 CAN 协议：按 CAN ID 连续帧组帧。

- 12 个分组，包含两套结构（group_* / group2_*）。两套只是协议分组的不同基址，
  并不代表日志里有“通道”信息——样例日志没有通道列，因此这里**不伪造通道**，
  channel 保持空字符串；界面在无通道信息时会隐藏通道筛选与通道列。
- 修正了原示例中 group_cd 字段区间重叠、多个“保留”字段重名的问题，
  并为样例里实际出现的 group2_state 补充了同构字段表，方便演示波形。
"""
from __future__ import annotations

from typing import List

from .base import BaseProtocol, FieldDef, GroupSpec, MessageSchema


def _state_fields(prefix: str = "") -> List[FieldDef]:
    """状态报文 32 字节字段表（group_state / group2_state 通用）。"""
    return [
        FieldDef(name=f"{prefix}时间", offset=0, length=4, dtype="uint32", endian="big", scale=0.0001, unit="s"),
        FieldDef(name=f"{prefix}类型", offset=4, length=1, dtype="uint8", endian="big",
                 enum_map={0x90: "数据", 0x91: "应答"}),
        FieldDef(name=f"{prefix}ID", offset=5, length=1, dtype="uint8"),
        FieldDef(name=f"{prefix}保留_6", offset=6, length=2, dtype="bytes", unit=""),
        FieldDef(name=f"{prefix}系统周期号", offset=8, length=4, dtype="uint32"),
        FieldDef(name=f"{prefix}系统时钟", offset=12, length=4, dtype="uint32"),
        FieldDef(name=f"{prefix}电源板状态", offset=16, length=2, dtype="bytes"),
        FieldDef(name=f"{prefix}功放板状态", offset=18, length=2, dtype="bytes"),
        FieldDef(name=f"{prefix}接收板状态", offset=20, length=2, dtype="bytes"),
        FieldDef(name=f"{prefix}保留_22", offset=22, length=2, dtype="bytes"),
        FieldDef(name=f"{prefix}处理器板", offset=24, length=4, dtype="bytes"),
        FieldDef(name=f"{prefix}保留_28", offset=28, length=2, dtype="bytes"),
        FieldDef(name=f"{prefix}CRC", offset=30, length=2, dtype="bytes"),
    ]


class Demo200Protocol(BaseProtocol):
    protocol_id = "demo_can"
    name = "Demo CAN（样例）"
    # 1.1: 去掉按 ID 段臆造的通道归属；样例日志无通道信息时 channel 保持为空
    version = "1.1"

    GROUPS = [
        GroupSpec(name="group_cmd",       base_id=0x000, count=4, timeout_ms=50),
        GroupSpec(name="group_cd",        base_id=0x080, count=4, timeout_ms=50),
        GroupSpec(name="group_tele",      base_id=0x100, count=4, timeout_ms=50),
        GroupSpec(name="group_tele_ack",  base_id=0x180, count=4, timeout_ms=50),
        GroupSpec(name="group_state",     base_id=0x200, count=4, timeout_ms=50),
        GroupSpec(name="group_version",   base_id=0x280, count=2, timeout_ms=50),
        GroupSpec(name="group2_cmd",      base_id=0x020, count=4, timeout_ms=50),
        GroupSpec(name="group2_cd",       base_id=0x0a0, count=4, timeout_ms=50),
        GroupSpec(name="group2_tele",     base_id=0x120, count=4, timeout_ms=50),
        GroupSpec(name="group2_tele_ack", base_id=0x1a0, count=4, timeout_ms=50),
        GroupSpec(name="group2_state",    base_id=0x220, count=4, timeout_ms=50),
        GroupSpec(name="group2_version",  base_id=0x2a0, count=2, timeout_ms=50),
    ]

    SCHEMAS = [
        MessageSchema("Demo", "group_cmd", [
            FieldDef(name="时间", offset=0, length=4, dtype="uint32", endian="big", scale=0.0001, unit="s"),
            FieldDef(name="类型", offset=4, length=1, dtype="uint8", endian="big",
                     enum_map={0x92: "命令", 0x93: "应答"}),
            FieldDef(name="帧ID", offset=5, length=1, dtype="uint8"),
            FieldDef(name="系统周期号", offset=6, length=4, dtype="uint32"),
            FieldDef(name="系统时钟", offset=10, length=4, dtype="uint32"),
            FieldDef(name="命令码", offset=14, length=16, dtype="bytes"),
            FieldDef(name="CRC", offset=30, length=2, dtype="uint16", endian="big", unit="crc"),
        ]),
        MessageSchema("Demo", "group_cd", [
            FieldDef(name="时间", offset=0, length=4, dtype="uint32", endian="big", scale=0.0001, unit="s"),
            FieldDef(name="类型", offset=4, length=1, dtype="bytes", endian="big"),
            FieldDef(name="ID", offset=5, length=1, dtype="uint8"),
            FieldDef(name="报文ID", offset=6, length=2, dtype="bytes", endian="big"),
            FieldDef(name="应答器ID", offset=8, length=2, dtype="bytes", endian="big"),
            FieldDef(name="应答器类型", offset=10, length=2, dtype="bytes", endian="big"),
            FieldDef(name="系统时钟", offset=12, length=4, dtype="uint32", endian="big"),
            FieldDef(name="电源板状态", offset=16, length=2, dtype="bytes", endian="big"),
            FieldDef(name="功放板状态", offset=18, length=2, dtype="bytes", endian="big"),
            FieldDef(name="接收板状态", offset=20, length=2, dtype="bytes", endian="big"),
            FieldDef(name="保留_22", offset=22, length=2, dtype="bytes", endian="big"),
            FieldDef(name="处理器板", offset=24, length=4, dtype="bytes", endian="big"),
            FieldDef(name="保留_28", offset=28, length=2, dtype="bytes", endian="big"),
            FieldDef(name="CRC", offset=30, length=2, dtype="bytes", endian="big"),
        ]),
        MessageSchema("Demo", "group_state", _state_fields()),
        MessageSchema("Demo", "group2_state", _state_fields()),
    ]

    def get_groups(self) -> List[GroupSpec]:
        return self.GROUPS

    def get_schemas(self) -> List[MessageSchema]:
        return self.SCHEMAS
