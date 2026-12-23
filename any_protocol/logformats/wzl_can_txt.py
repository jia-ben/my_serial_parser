"""周立功 CAN 文本日志格式。

与当前样例 Frame(0-9999).txt / 外部工程 can_txt.py 为同一格式：
    序号  传输方向  时间戳(HH:MM:SS.mmm[.x])  ID(0x...)  帧格式  帧类型  长度  数据...

- 该格式没有“通道”列 → channel 保持为空，绝不伪造通道；
- 时间戳自带于日志，默认 hh:mm:ss.xxx（按天秒数 + 跨午夜归一化）；
- CAN 特有列（can_id / frame_fmt / frame_type / length）进入 RawRecord.extra，
  由本格式通过 ColumnSpec 声明为原始记录表动态列。
"""
from __future__ import annotations

import re
from typing import List

from ..models import ColumnSpec, ParseReport, RawRecord
from .base import LogFormat


class WzlCanTxtFormat(LogFormat):
    format_id = "wzl_can_txt"
    name = "周立功 CAN 文本"
    version = "1.0"

    raw_columns: List[ColumnSpec] = [
        ColumnSpec("can_id", "ID", 110),
        ColumnSpec("frame_fmt", "帧格式", 80),
        ColumnSpec("frame_type", "帧类型", 80),
        ColumnSpec("length", "长度", 55),
    ]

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

    @classmethod
    def sniff(cls, head: List[str]) -> bool:
        for line in head:
            text = line.rstrip("\r\n")
            if text.strip().startswith("序号"):
                return True
            if cls.LINE_RE.match(text):
                return True
        return False

    @staticmethod
    def _parse_id(s: str):
        try:
            return int(s, 16) if str(s).lower().startswith("0x") else int(s)
        except (ValueError, TypeError):
            return None

    def _parse_line(self, line: str) -> RawRecord:
        m = self.LINE_RE.match(line)
        if not m:
            raise ValueError("格式不符合“序号 方向 时间戳 ID 帧格式 帧类型 长度 数据”")
        data_text = " ".join(m.group("data").split()).upper()
        try:
            payload = bytes.fromhex(data_text)
        except ValueError:
            raise ValueError(f"数据字段不是合法的十六进制字节：{m.group('data')!r}")
        declared_len = int(m.group("len"))
        if declared_len != len(payload):
            raise ValueError(f"声明长度 {declared_len} 与数据字节数 {len(payload)} 不一致")
        can_id = self._parse_id(m.group("id"))
        if can_id is None:
            raise ValueError(f"无法解析 CAN ID：{m.group('id')!r}")
        if can_id > 0x7FF:
            raise ValueError(f"仅支持标准 CAN 帧（ID {m.group('id')} 超出 11 位）")
        return RawRecord(
            seq=int(m.group("seq")),
            timestamp=m.group("ts"),
            direction=m.group("dir"),
            payload=payload,
            extra={
                "can_id": m.group("id").strip(),
                "frame_fmt": m.group("fmt"),
                "frame_type": m.group("type"),
                "length": str(declared_len),
            },
        )

    def parse_text(self, text: str) -> ParseReport:
        report = ParseReport()
        lines = text.splitlines()
        report.total_lines = len(lines)
        parsed_index = 0
        for line_no, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("序号"):
                continue
            try:
                record = self._parse_line(line)
            except ValueError as exc:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：{exc}")
                continue
            record.row_no = parsed_index
            parsed_index += 1
            report.records.append(record)
        return report
