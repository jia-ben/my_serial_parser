"""串口占位协议（假数据示例）。

串口没有 CAN ID，本协议演示「完全由协议代码实现组帧」：
- 自定义流式组帧：AA 55 + 载荷长度 + 载荷 + 校验和；支持字节跨行、粘包、垃圾字节重同步；
- 自定义断帧原因：timeout / eof / bad_checksum / bad_length；
- 自定义字段表（可复用 BaseProtocol 的 decode_by_schema）。

日志文本读取已拆到 logformats/serial_demo_text.py（格式适配器）；本类只负责协议语义。
对应假数据由 scripts/gen_serial_demo.py 生成到 samples/serial_demo.log。
"""
from __future__ import annotations

from typing import Dict, List

from ..models import DecodedField, ProtocolFrame, RawRecord
from .base import BaseProtocol, FieldDef, MessageSchema


class SerialDemoProtocol(BaseProtocol):
    protocol_id = "serial_demo"
    name = "串口 Demo（占位）"
    version = "1.0"

    HEADER = b"\xAA\x55"
    MAX_PAYLOAD = 64
    timeout_ms = 100.0

    # 协议帧表也不使用 CAN 的“基址ID”等扩展列。
    message_columns = []

    SCHEMAS = [
        MessageSchema("串口遥测", "串口遥测", [
            FieldDef(name="命令", offset=0, length=1, dtype="uint8", endian="big",
                     enum_map={1: "遥测数据", 2: "状态数据"}),
            FieldDef(name="序号", offset=1, length=2, dtype="uint16", endian="big"),
            FieldDef(name="温度", offset=3, length=2, dtype="int16", endian="big",
                     scale=0.01, unit="℃"),
            FieldDef(name="电压", offset=5, length=2, dtype="uint16", endian="big",
                     scale=0.001, unit="V"),
            FieldDef(name="模式", offset=7, length=1, dtype="uint8", endian="big",
                     bit_offset=0, bit_length=2,
                     enum_map={0: "待机", 1: "采集", 2: "自检", 3: "故障"}),
            FieldDef(name="告警", offset=7, length=1, dtype="uint8", endian="big",
                     bit_offset=2, bit_length=1, enum_map={0: "正常", 1: "告警"}),
            FieldDef(name="使能", offset=7, length=1, dtype="uint8", endian="big",
                     bit_offset=3, bit_length=1, enum_map={0: "未使能", 1: "已使能"}),
            FieldDef(name="保留位", offset=7, length=1, dtype="uint8", endian="big",
                     bit_offset=4, bit_length=4),
        ]),
    ]

    def get_groups(self):
        return []

    def get_schemas(self):
        return self.SCHEMAS

    # ------------------------------------------------------------------
    # 流式组帧
    # ------------------------------------------------------------------
    def reassemble(self, records: List[RawRecord]) -> List[ProtocolFrame]:
        out: List[ProtocolFrame] = []
        # 每个 (通道, 方向) 一条独立字节流
        streams: Dict[tuple, dict] = {}

        def frame_from_owners(owners: List[RawRecord], complete: bool, reason: str, raw: bytes):
            uniq: List[RawRecord] = []
            seen: set[int] = set()
            for r in owners:
                if id(r) not in seen:
                    seen.add(id(r))
                    uniq.append(r)
            return ProtocolFrame(
                group_name="串口遥测",
                frames=uniq,
                complete=complete,
                reason=reason,
                start_ts=uniq[0].timestamp if uniq else "",
                end_ts=uniq[-1].timestamp if uniq else "",
                raw_hex=raw.hex(" ").upper(),
                channel=uniq[0].channel if uniq else "",
                start_time=uniq[0].time_s if uniq else None,
                end_time=uniq[-1].time_s if uniq else None,
            )

        def drain(stream: dict) -> None:
            buf: List[tuple[int, RawRecord]] = stream["buf"]
            while buf:
                values = bytes(v for v, _ in buf)
                idx = values.find(self.HEADER)
                if idx < 0:
                    # 不把明显不是帧头的孤立 0xAA 当作新帧头
                    if buf and buf[-1][0] == self.HEADER[0]:
                        del buf[:-1]
                    else:
                        buf.clear()
                    return
                if idx > 0:
                    del buf[:idx]
                if len(buf) < 3:
                    return
                length = buf[2][0]
                if length > self.MAX_PAYLOAD:
                    bad = bytes(v for v, _ in buf[:3])
                    out.append(frame_from_owners([o for _, o in buf[:3]], False, "bad_length", bad))
                    # 丢弃这个假帧头，重新搜索同步
                    del buf[:1]
                    continue
                total = 3 + length + 1
                if len(buf) < total:
                    return
                owners = [o for _, o in buf[:total]]
                frame_bytes = bytes(v for v, _ in buf[:total])
                payload = frame_bytes[3:3 + length]
                checksum = frame_bytes[3 + length]
                calc = sum(frame_bytes[:3 + length]) & 0xFF
                if checksum != calc:
                    out.append(frame_from_owners(owners, False, "bad_checksum", frame_bytes))
                    del buf[:total]
                    continue
                out.append(frame_from_owners(owners, True, "", payload))
                del buf[:total]

        for rec in records or []:
            key = (rec.channel, rec.direction)
            stream = streams.get(key)
            if stream is None:
                stream = {"buf": [], "last_ts": None}
                streams[key] = stream
            # 超过超时时间的半包：先作为不完整帧结束，再从新字节重新同步
            if stream["buf"] and rec.time_s is not None and stream["last_ts"] is not None:
                if (rec.time_s - stream["last_ts"]) * 1000 > self.timeout_ms:
                    raw = bytes(v for v, _ in stream["buf"])
                    out.append(frame_from_owners([o for _, o in stream["buf"]], False, "timeout", raw))
                    stream["buf"].clear()
            for byte in rec.payload:
                stream["buf"].append((byte, rec))
            if rec.time_s is not None:
                stream["last_ts"] = rec.time_s
            drain(stream)

        # EOF：残留半包标记为 eof（这里不会再触发 timeout）
        for stream in streams.values():
            buf = stream["buf"]
            if buf:
                raw = bytes(v for v, _ in buf)
                out.append(frame_from_owners([o for _, o in buf], False, "eof", raw))
                buf.clear()
        return out

    def decode(self, protocol_frame: ProtocolFrame):
        # 不完整/校验失败的串口帧不具备可信字段，直接展示原始字节
        if not protocol_frame.complete:
            return [DecodedField(
                key="_raw", name="原始数据", raw_value=protocol_frame.raw_hex,
                value=protocol_frame.raw_hex, display=protocol_frame.raw_hex,
                unit="", kind="text",
            )]
        return super().decode(protocol_frame)
