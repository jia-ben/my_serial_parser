"""协议基类与默认解码工具。

分层：日志文件如何变成 RawRecord 由 logformats 的「日志格式适配器」负责；
本模块只负责应用层协议语义：分组定义 / 重新组帧 / 校验 / 字段解码 / 消息扩展列声明。
GroupSpec / FieldDef / MessageSchema 是默认实现工具，协议也可以完全重写 reassemble / decode。
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ..models import (
    ColumnSpec,
    DecodedField,
    FieldInfo,
    ProtocolFrame,
    RawRecord,
)


class ProtocolDefinitionError(ValueError):
    """协议定义（分组/字段表）校验失败。"""


@dataclass
class GroupSpec:
    name: str
    base_id: int
    count: int = 1
    timeout_ms: float = 50.0

    def ids(self) -> List[int]:
        return [self.base_id + i for i in range(self.count)]


@dataclass
class FieldDef:
    name: str
    offset: int
    length: int
    dtype: str
    endian: str = "big"
    scale: float = 1.0
    unit: str = ""
    enum_map: Optional[Dict[int, str]] = None
    bit_offset: Optional[int] = None
    bit_length: Optional[int] = None
    key: str = ""

    def stable_key(self) -> str:
        return self.key or self.name


@dataclass
class MessageSchema:
    name: str
    group_name: str
    fields: List[FieldDef]


_DTYPE_FMT = {
    "uint8": "B", "int8": "b",
    "uint16": "H", "int16": "h",
    "uint32": "I", "int32": "i",
    "float32": "f", "float64": "d",
}
_DTYPE_SIZE = {
    "uint8": 1, "int8": 1,
    "uint16": 2, "int16": 2,
    "uint32": 4, "int32": 4,
    "float32": 4, "float64": 8,
}


class BaseProtocol:
    """协议基类。协议子类通过类属性声明协议身份，并覆盖需要定制的钩子。"""

    protocol_id: str = "base"
    name: str = "未命名协议"
    version: str = "1.0"

    # 协议帧扩展列声明（公共列之外的表格列；对应 ProtocolFrame.extra 的键）
    message_columns: List[ColumnSpec] = [
        ColumnSpec("base_id", "基址ID", 80),
    ]

    def __init__(self) -> None:
        # 便于子类在实例上放临时配置；无状态协议不需要覆盖。
        pass

    # ------------------------------------------------------------------
    # 协议定义（默认使用 GroupSpec / MessageSchema，可完全绕开）
    # ------------------------------------------------------------------
    def get_groups(self) -> List[GroupSpec]:
        return []

    def get_schemas(self) -> List[MessageSchema]:
        return []

    def describe_message_columns(self) -> List[ColumnSpec]:
        """协议帧表的协议扩展列；不需要扩展列时覆盖为空列表。"""
        return list(self.message_columns)

    @staticmethod
    def _parse_id(s: str) -> Optional[int]:
        try:
            return int(s, 16) if str(s).lower().startswith("0x") else int(s)
        except (ValueError, TypeError):
            return None

    # ------------------------------------------------------------------
    # 原始记录 -> 协议帧（默认：CAN 按 ID 连续帧分组）
    # ------------------------------------------------------------------
    def reassemble(self, records: List[RawRecord]) -> List[ProtocolFrame]:
        return self.reassemble_by_groups(records, self.get_groups())

    def _record_can_id(self, record: RawRecord) -> Optional[int]:
        raw = record.extra.get("can_id")
        return self._parse_id(raw) if raw else None

    def reassemble_by_groups(
        self, frames: List[RawRecord], groups: List[GroupSpec]
    ) -> List[ProtocolFrame]:
        self.validate_groups(groups)
        id_map: Dict[int, tuple[GroupSpec, int]] = {}
        for g in groups:
            for idx, cid in enumerate(g.ids()):
                if cid in id_map:
                    raise ValueError(f"ID {hex(cid)} 重复出现在多个组")
                id_map[cid] = (g, idx)

        # 组帧状态按 (通道, 组名) 隔离：不同通道的同名组不会互相污染。
        active: Dict[tuple[str, str], dict] = {}
        out: List[ProtocolFrame] = []

        def finalize(g: GroupSpec, state: dict, complete: bool, reason: str) -> ProtocolFrame:
            fs = state["frames"]
            raw_hex = " ".join(f.data_hex for f in fs)
            return ProtocolFrame(
                group_name=g.name,
                frames=fs,
                complete=complete,
                reason=reason,
                start_ts=fs[0].timestamp,
                end_ts=fs[-1].timestamp,
                raw_hex=raw_hex,
                channel=state["channel"],
                start_time=fs[0].time_s,
                end_time=fs[-1].time_s,
                extra={"base_id": f"0x{g.base_id:X}"},
            )

        for f in frames or []:
            cid = self._record_can_id(f)
            if cid is None:
                continue
            ts = f.time_s
            item = id_map.get(cid)
            if item is None:
                out.append(ProtocolFrame(
                    group_name="未分组",
                    frames=[f],
                    complete=False,
                    reason="ungrouped",
                    start_ts=f.timestamp,
                    end_ts=f.timestamp,
                    raw_hex=f.data_hex,
                    channel=f.channel,
                    start_time=ts,
                    end_time=ts,
                    extra={"base_id": f"0x{cid:X}"},
                ))
                continue

            g, idx = item
            key = (f.channel, g.name)
            state = active.get(key)

            if idx == 0:
                if state is not None:
                    out.append(finalize(g, state, False, "overwritten_by_first"))
                if g.count == 1:
                    single_state = {
                        "frames": [f], "next_idx": 1, "last_ts": ts,
                        "channel": f.channel, "group": g,
                    }
                    out.append(finalize(g, single_state, True, ""))
                    active.pop(key, None)
                    continue
                active[key] = {
                    "frames": [f], "next_idx": 1, "last_ts": ts,
                    "channel": f.channel, "group": g,
                }
                continue

            if state is None:
                continue

            if ts is not None and state["last_ts"] is not None:
                if (ts - state["last_ts"]) * 1000 > g.timeout_ms:
                    out.append(finalize(g, state, False, "timeout"))
                    del active[key]
                    continue

            if idx != state["next_idx"]:
                out.append(finalize(g, state, False, "out_of_order"))
                del active[key]
                continue

            state["frames"].append(f)
            state["next_idx"] += 1
            if ts is not None:
                state["last_ts"] = ts

            if state["next_idx"] == g.count:
                out.append(finalize(g, state, True, ""))
                del active[key]

        for state in list(active.values()):
            out.append(finalize(state["group"], state, False, "eof"))

        return out

    # ------------------------------------------------------------------
    # 4. 协议帧 -> 字段
    # ------------------------------------------------------------------
    def decode(self, protocol_frame: ProtocolFrame) -> List[DecodedField]:
        schema = self.schema_for_group(protocol_frame.group_name)
        if schema is None:
            return [DecodedField(
                key="_raw",
                name="原始数据",
                raw_value=protocol_frame.raw_hex,
                value=protocol_frame.raw_hex,
                display=protocol_frame.raw_hex,
                unit="",
                kind="text",
            )]
        return self.decode_by_schema(protocol_frame.raw_hex, schema)

    def schema_for_group(self, group_name: str) -> Optional[MessageSchema]:
        for s in self.get_schemas() or []:
            if s.group_name == group_name:
                return s
        return None

    def decode_by_schema(self, raw_hex: str, schema: MessageSchema) -> List[DecodedField]:
        try:
            raw = bytes.fromhex(raw_hex.replace(" ", ""))
        except ValueError:
            return [DecodedField(
                key="_error", name="_error", raw_value=raw_hex, value=None,
                display="原始字节格式错误", unit="", kind="text",
            )]

        out: List[DecodedField] = []
        for f in schema.fields:
            key = f.stable_key()
            raw_slice = raw[f.offset:f.offset + f.length]
            raw_value = raw_slice.hex(" ").upper()
            labels = dict(f.enum_map) if f.enum_map else None
            kind = self._field_kind(f)
            if len(raw_slice) < f.length:
                out.append(DecodedField(
                    key=key, name=f.name, raw_value=raw_value, value=None,
                    display="—", unit=f.unit, kind=kind, labels=labels,
                ))
                continue
            try:
                value, display, out_kind = self._decode_field(raw_slice, f)
                out.append(DecodedField(
                    key=key, name=f.name, raw_value=raw_value, value=value,
                    display=display, unit=f.unit, kind=out_kind, labels=labels,
                ))
            except Exception as exc:  # 单个字段失败不影响同帧其它字段
                out.append(DecodedField(
                    key=key, name=f.name, raw_value=raw_value, value=None,
                    display=f"<解析失败: {exc}>", unit=f.unit, kind=kind, labels=labels,
                ))
        return out

    @staticmethod
    def _field_kind(f: FieldDef) -> str:
        if f.dtype == "bytes":
            return "bytes"
        if f.dtype == "ascii":
            return "text"
        return "state" if f.enum_map else "number"

    @staticmethod
    def _format_number(val: Any) -> str:
        if isinstance(val, float):
            return f"{val:.3f}"
        return str(val)

    def _decode_field(self, raw_slice: bytes, f: FieldDef) -> tuple[Any, str, str]:
        """返回 (value, display, kind)。"""
        if f.dtype == "bytes":
            return raw_slice, raw_slice.hex(" ").upper(), "bytes"
        if f.dtype == "ascii":
            val = raw_slice.decode("ascii", errors="replace").rstrip("\x00")
            return val, val, "text"

        fmt = _DTYPE_FMT.get(f.dtype)
        if fmt is None:
            raise ValueError(f"未知 dtype: {f.dtype}")
        size = struct.calcsize(fmt)
        if len(raw_slice) != size:
            raise ValueError(f"dtype {f.dtype} 需要 {size} 字节，实际 {len(raw_slice)}")
        endian = ">" if f.endian == "big" else "<"
        val = struct.unpack(endian + fmt, raw_slice)[0]

        if f.bit_offset is not None and f.bit_length is not None:
            if not isinstance(val, int):
                raise ValueError("位域只能用于整数类型")
            val = (val >> f.bit_offset) & ((1 << f.bit_length) - 1)
            # 有符号位域做符号扩展（此前实现会丢失符号）
            if f.dtype.startswith("int") and f.bit_length > 0:
                if val & (1 << (f.bit_length - 1)):
                    val -= 1 << f.bit_length

        if isinstance(val, (int, float)) and not isinstance(val, bool) and f.scale != 1.0:
            val = val * f.scale

        labels = dict(f.enum_map) if f.enum_map else {}
        if labels:
            label = labels.get(val)
            display = f"{self._format_number(val)} ({label})" if label is not None else self._format_number(val)
            return val, display, "state"

        if f.dtype in ("float32", "float64") or isinstance(val, float):
            return val, self._format_number(val), "number"
        return val, str(val), "number"

    def describe_fields(self) -> List[FieldInfo]:
        """字段选择器/波形窗口使用的字段清单（带稳定 key、类型、单位、枚举标签）。"""
        out: List[FieldInfo] = []
        for schema in self.get_schemas() or []:
            for f in schema.fields:
                labels: Dict[int, str] = {}
                if f.enum_map:
                    try:
                        labels = {int(k): str(v) for k, v in f.enum_map.items()}
                    except (TypeError, ValueError):
                        labels = {}
                out.append(FieldInfo(
                    group_name=schema.group_name,
                    key=f.stable_key(),
                    name=f.name,
                    unit=f.unit,
                    kind=self._field_kind(f),
                    labels=labels,
                ))
        return out

    # ------------------------------------------------------------------
    # 5. 协议定义校验（注册/加载时调用，尽量早暴露错误）
    # ------------------------------------------------------------------
    def validate_definition(self) -> None:
        errors: List[str] = []
        groups = self.get_groups() or []
        schemas = self.get_schemas() or []
        errors.extend(self._validate_groups(groups))
        errors.extend(self._validate_schemas(schemas, groups))
        errors.extend(self._validate_columns(self.describe_message_columns(), "协议帧"))
        if errors:
            raise ProtocolDefinitionError(
                f"协议 {self.protocol_id} 定义有误：\n" + "\n".join(f"- {e}" for e in errors)
            )

    @staticmethod
    def validate_groups(groups: List[GroupSpec]) -> None:
        errors = BaseProtocol._validate_groups(groups)
        if errors:
            raise ProtocolDefinitionError("分组定义有误：\n" + "\n".join(f"- {e}" for e in errors))

    @staticmethod
    def _validate_columns(specs, kind: str) -> List[str]:
        errors: List[str] = []
        if specs is None:
            return [f"{kind}动态列声明不能为 None"]
        keys: set[str] = set()
        for spec in specs:
            if not isinstance(spec, ColumnSpec):
                errors.append(f"{kind}动态列声明必须是 ColumnSpec：{spec!r}")
                continue
            if not spec.key or not str(spec.key).strip():
                errors.append(f"{kind}动态列存在空 key")
                continue
            if spec.key in keys:
                errors.append(f"{kind}动态列 key 重复：{spec.key}")
            keys.add(spec.key)
            if not spec.label:
                errors.append(f"{kind}动态列 {spec.key} 缺少显示名")
            if not isinstance(spec.width, int) or spec.width <= 0:
                errors.append(f"{kind}动态列 {spec.key} 的 width 必须为正整数")
        return errors

    @staticmethod
    def _validate_groups(groups: List[GroupSpec]) -> List[str]:
        errors: List[str] = []
        names: set[str] = set()
        seen_ids: Dict[int, str] = {}
        for g in groups:
            if not g.name:
                errors.append("存在空的分组名")
            elif g.name in names:
                errors.append(f"分组名重复：{g.name}")
            names.add(g.name)
            if not isinstance(g.base_id, int) or g.base_id < 0:
                errors.append(f"分组 {g.name} 的 base_id 非法：{g.base_id!r}")
                continue
            if g.base_id > 0x7FF:
                errors.append(f"分组 {g.name} 的 base_id 超出标准 CAN 11 位范围：{hex(g.base_id)}")
            if not isinstance(g.count, int) or g.count < 1:
                errors.append(f"分组 {g.name} 的帧数必须 >= 1")
                continue
            if g.count > 1 and not (g.timeout_ms > 0):
                errors.append(f"分组 {g.name} 的 timeout_ms 必须 > 0")
            for cid in g.ids():
                if cid in seen_ids:
                    errors.append(f"CAN ID {hex(cid)} 同时属于分组 {seen_ids[cid]} 和 {g.name}")
                else:
                    seen_ids[cid] = g.name
        return errors

    @staticmethod
    def _validate_schemas(schemas: List[MessageSchema], groups: List[GroupSpec]) -> List[str]:
        errors: List[str] = []
        group_len = {g.name: g.count * 8 for g in groups}
        seen_groups: set[str] = set()
        for s in schemas:
            if not s.group_name:
                errors.append("存在空的 schema group_name")
            if s.group_name in seen_groups:
                errors.append(f"分组 {s.group_name} 定义了多个 schema")
            seen_groups.add(s.group_name)
            if not s.fields:
                errors.append(f"分组 {s.group_name} 的 schema 没有字段")
                continue
            seen_keys: set[str] = set()
            seen_names: set[str] = set()
            bit_ranges: list[tuple[int, int, str]] = []
            expected_bytes = group_len.get(s.group_name)
            for f in s.fields:
                key = f.stable_key()
                if not key:
                    errors.append(f"分组 {s.group_name} 存在空字段 key")
                if key in seen_keys or f.name in seen_names:
                    errors.append(f"分组 {s.group_name} 字段重名/重复 key：{f.name} ({key})")
                seen_keys.add(key)
                seen_names.add(f.name)
                if not isinstance(f.offset, int) or f.offset < 0:
                    errors.append(f"字段 {s.group_name}.{f.name} 的 offset 非法")
                    continue
                if not isinstance(f.length, int) or f.length <= 0:
                    errors.append(f"字段 {s.group_name}.{f.name} 的 length 必须 > 0")
                    continue
                if f.dtype != "bytes" and f.dtype != "ascii":
                    size = _DTYPE_SIZE.get(f.dtype)
                    if size is None:
                        errors.append(f"字段 {s.group_name}.{f.name} dtype 未知：{f.dtype}")
                        continue
                    if f.length != size:
                        errors.append(
                            f"字段 {s.group_name}.{f.name} dtype={f.dtype} 需要 length={size}，实际 {f.length}"
                        )
                    if f.endian not in ("big", "little"):
                        errors.append(f"字段 {s.group_name}.{f.name} endian 非法：{f.endian}")
                elif f.endian not in ("big", "little"):
                    errors.append(f"字段 {s.group_name}.{f.name} endian 非法：{f.endian}")
                has_bit_offset = f.bit_offset is not None
                has_bit_length = f.bit_length is not None
                if has_bit_offset != has_bit_length:
                    errors.append(f"字段 {s.group_name}.{f.name} 的 bit_offset 与 bit_length 必须同时设置")
                    continue
                field_bits = f.length * 8
                if has_bit_offset:
                    if f.dtype not in ("uint8", "int8", "uint16", "int16", "uint32", "int32"):
                        errors.append(f"字段 {s.group_name}.{f.name} 位域只能用于整数 dtype")
                    if not (0 <= f.bit_offset < field_bits):
                        errors.append(f"字段 {s.group_name}.{f.name} bit_offset 越界")
                        continue
                    if not (1 <= f.bit_length <= field_bits - f.bit_offset):
                        errors.append(f"字段 {s.group_name}.{f.name} bit_length 越界")
                        continue
                    bit_start = f.offset * 8 + f.bit_offset
                    bit_end = bit_start + f.bit_length
                else:
                    bit_start = f.offset * 8
                    bit_end = bit_start + field_bits
                if expected_bytes is not None and bit_end > expected_bytes * 8:
                    errors.append(
                        f"字段 {s.group_name}.{f.name} 越过该组报文长度 {expected_bytes} 字节"
                    )
                for prev_start, prev_end, prev_name in bit_ranges:
                    if bit_start < prev_end and prev_start < bit_end:
                        errors.append(
                            f"分组 {s.group_name} 字段区间重叠：{prev_name} 与 {f.name}"
                        )
                bit_ranges.append((bit_start, bit_end, f.name))
        return errors
