from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import List, Dict, Optional, Any
import re
import struct

from models import CanFrame, ProtocolFrame, DecodedField

from dataclasses import dataclass
from typing import List, Dict, Optional, Any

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

@dataclass
class MessageSchema:
    name: str
    group_name: str
    fields: List[FieldDef]


class BaseProtocol(ABC):
    name: str = "未命名协议"

    # 子类可选覆盖：标准日志正则和默认分组
    LINE_RE = re.compile(
        r"^\s*(?P<seq>\d+)\s+"
        r"(?P<dir>\S+)\s+"
        r"(?P<ts>\d{1,2}:\d{2}:\d{2}(?:\.\d+)*)\s+"
        r"(?P<id>0x[0-9A-Fa-f]+|\d+)\s+"
        r"(?P<fmt>\S+)\s+"
        r"(?P<type>\S+)\s+"
        r"(?P<len>\d+)\s*"
        r"(?P<data>(?:[0-9A-Fa-f]{2}\s*)*)\s*$"
    )
    groups: List[GroupSpec] = []
    schemas: List[MessageSchema] = []

    @abstractmethod
    def get_groups(self) -> List[GroupSpec]:
        raise NotImplementedError

    @abstractmethod
    def get_schemas(self) -> List[MessageSchema]:
        raise NotImplementedError

    # ---------- 1. 日志 -> CAN 帧 ----------

    def parse_log(self, file_path: str) -> List[CanFrame]:
        text = self.read_text_auto(Path(file_path))
        if not text:
            return []
        frames: List[CanFrame] = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("序号"):
                continue
            frame = self.parse_line(line)
            if frame is not None:
                frames.append(frame)
        return frames

    def parse_line(self, line: str) -> Optional[CanFrame]:
        m = self.LINE_RE.match(line)
        if not m:
            return None
        return CanFrame(
            timestamp=m.group("ts"),
            seq=int(m.group("seq")),
            direction=m.group("dir"),
            can_id=m.group("id"),
            frame_fmt=m.group("fmt"),
            frame_type=m.group("type"),
            length=int(m.group("len")),
            data=" ".join(m.group("data").upper().split()),
        )

    @staticmethod
    def read_text_auto(path: Path) -> str:
        for enc in ("gb18030", "utf-8-sig", "utf-8", "utf-16"):
            try:
                text = path.read_text(encoding=enc, errors="strict")
                head = "\n".join(text.splitlines()[:10])
                if any(k in head for k in ("序号", "时间戳", "接收", "发送")):
                    return text
            except (UnicodeDecodeError, OSError):
                continue
        try:
            return path.read_text(encoding="gb18030", errors="ignore")
        except OSError:
            return ""

    # ---------- 2. CAN 帧 -> 协议帧 ----------

    def reassemble(self, frames: List[CanFrame]) -> List[ProtocolFrame]:
        return self.reassemble_by_groups(frames, self.get_groups())

    def reassemble_by_groups(self, frames: List[CanFrame],
                             groups: List[GroupSpec]) -> List[ProtocolFrame]:
        id_map: Dict[int, tuple[GroupSpec, int]] = {}
        for g in groups:
            for idx, cid in enumerate(g.ids()):
                if cid in id_map:
                    raise ValueError(f"ID {hex(cid)} 重复出现在多个组")
                id_map[cid] = (g, idx)

        active: Dict[str, dict] = {}
        out: List[ProtocolFrame] = []

        def finalize(g: GroupSpec, state: dict, complete: bool, reason: str):
            fs = state["frames"]
            raw_hex = " ".join(f.data for f in fs)
            return ProtocolFrame(
                group_name=g.name,
                base_id=g.base_id,
                frames=fs,
                complete=complete,
                reason=reason,
                start_ts=state["start_ts"],
                end_ts=fs[-1].timestamp,
                raw_hex=raw_hex,
            )

        for f in frames or []:
            cid = self._parse_id(f.can_id)
            ts = self.ts_to_seconds(f.timestamp)
            if cid is None:
                continue
            item = id_map.get(cid)
            if item is None:
                out.append(ProtocolFrame(
                    "未分组", cid, [f], False, "ungrouped",
                    f.timestamp, f.timestamp, f.data
                ))
                continue

            g, idx = item
            state = active.get(g.name)

            if idx == 0:
                if state is not None:
                    out.append(finalize(g, state, False, "overwritten_by_first"))
                active[g.name] = {
                    "frames": [f], "next_idx": 1,
                    "last_ts": ts, "start_ts": f.timestamp
                }
                if g.count == 1:
                    out.append(finalize(g, active.pop(g.name), True, ""))
                continue

            if state is None:
                continue

            if (ts - state["last_ts"]) * 1000 > g.timeout_ms:
                out.append(finalize(g, state, False, "timeout"))
                del active[g.name]
                continue

            if idx != state["next_idx"]:
                out.append(finalize(g, state, False, "out_of_order"))
                del active[g.name]
                continue

            state["frames"].append(f)
            state["next_idx"] += 1
            state["last_ts"] = ts

            if state["next_idx"] == g.count:
                out.append(finalize(g, state, True, ""))
                del active[g.name]

        for name, state in list(active.items()):
            g = next(x for x in groups if x.name == name)
            out.append(finalize(g, state, False, "eof"))

        return out

    # ---------- 3. 协议帧 -> 字段 ----------

    def decode(self, protocol_frame: ProtocolFrame) -> List[DecodedField]:
        schema = self.schema_for_group(protocol_frame.group_name)
        if schema is None:
            return [DecodedField(
                "原始数据", protocol_frame.raw_hex,
                protocol_frame.raw_hex, protocol_frame.raw_hex, ""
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
            return [DecodedField("_error", raw_hex, None, "原始字节格式错误", "")]

        out: List[DecodedField] = []
        for f in schema.fields:
            raw_slice = raw[f.offset:f.offset + f.length]
            raw_value = raw_slice.hex(" ").upper()
            if len(raw_slice) < f.length:
                out.append(DecodedField(f.name, raw_value, None, "—", f.unit))
                continue
            try:
                val = self._decode_value(raw_slice, f)
                out.append(DecodedField(
                    f.name, raw_value, val,
                    self._format_value(val, f), f.unit
                ))
            except Exception as e:
                out.append(DecodedField(f.name, raw_value, None, f"<解析失败: {e}>", f.unit))
        return out

    @staticmethod
    def _decode_value(raw_slice: bytes, f: FieldDef) -> Any:
        endian = ">" if f.endian == "big" else "<"
        fmt_map = {
            "uint8": "B", "int8": "b",
            "uint16": "H", "int16": "h",
            "uint32": "I", "int32": "i",
            "float32": "f", "float64": "d",
        }
        if f.dtype == "bytes":
            val = raw_slice
        elif f.dtype == "ascii":
            val = raw_slice.decode("ascii", errors="replace").rstrip("\x00")
        else:
            fmt = fmt_map.get(f.dtype)
            if not fmt:
                raise ValueError(f"未知 dtype: {f.dtype}")
            val = struct.unpack(endian + fmt, raw_slice)[0]
        if f.bit_offset is not None and isinstance(val, int):
            val = (val >> f.bit_offset) & ((1 << f.bit_length) - 1)
        if isinstance(val, (int, float)) and f.scale != 1.0:
            val = val * f.scale
        if f.enum_map and val in f.enum_map:
            return f"{val} ({f.enum_map[val]})"
        return val

    @staticmethod
    def _format_value(val: Any, f: FieldDef) -> str:
        if isinstance(val, (bytes, bytearray)):
            return val.hex(" ").upper()
        if isinstance(val, float):
            return f"{val:.3f}"
        return str(val)
    # ---------- 工具 ----------

    @staticmethod
    def _parse_id(s: str) -> Optional[int]:
        try:
            return int(s, 16) if str(s).lower().startswith("0x") else int(s)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def ts_to_seconds(ts_str: str) -> float:
        try:
            h, m, s = ts_str.split(":")
            s_main = s.split(".")[0]
            frac = s.split(".")[1] if "." in s else "0"
            return int(h) * 3600 + int(m) * 60 + int(s_main) + float("0." + frac)
        except Exception:
            return 0.0