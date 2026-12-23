"""Vector ASC 文本日志格式（base hex）。

样例（tests/data/sample.asc）：
    date Wed Dec 16 03:26:21 PM 2026
    base hex timestamps absolute
    // version 7.0.0
    0.000000 1 210 Rx d 8 00 6d 69 62 dd c9 10 00

列：时间(秒 float)  通道号  ID(十六进制)  Rx|Tx  帧类型(d=数据)  DLC  数据...
- 通道号是日志真实提供的通道信息 → channel = "can{通道号}"；
- 时间戳是秒（相对/绝对由文件自身决定，本适配器按数值时间轴处理）；
- 仅支持标准数据帧；扩展帧(x 标记) / 非数据帧跳过并给出诊断；
- DLC 与实际数据字节数不一致时跳过并诊断，不静默截断。
"""
from __future__ import annotations

import math
import re
from typing import List, Optional

from ..models import ColumnSpec, ParseReport, RawRecord
from .base import LogFormat

_BASE_RE = re.compile(r"^\s*base\s+hex\b", re.I)
_LINE_RE = re.compile(
    r"^\s*(?P<ts>\d+(?:\.\d+)?)\s+(?P<ch>\d+)\s+(?P<id>[0-9A-Fa-f]+)(?P<ext>[xX]?)\s+"
    r"(?P<dir>Rx|Tx)\s+(?P<kind>[A-Za-z])\s+(?P<dlc>\d+)\s*"
    r"(?P<data>(?:[0-9A-Fa-f]{2}\s*)*)$",
    re.I,
)
_HEADER_PREFIXES = (
    "date ", "base ", "//", "begin ", "end ", "internal events",
    "start of measurement", "end of measurement", ";",
)


class VectorAscFormat(LogFormat):
    format_id = "vector_asc"
    name = "Vector ASC"
    version = "1.0"

    raw_columns: List[ColumnSpec] = [
        ColumnSpec("can_id", "ID", 110),
        ColumnSpec("frame_fmt", "帧格式", 80),
        ColumnSpec("frame_type", "帧类型", 80),
        ColumnSpec("length", "长度", 55),
    ]

    @classmethod
    def sniff(cls, head: List[str]) -> bool:
        for line in head:
            text = line.rstrip("\r\n")
            if _BASE_RE.match(text):
                return True
            if _LINE_RE.match(text):
                return True
        return False

    @staticmethod
    def parse_time(ts_str: str) -> Optional[float]:
        try:
            value = float(ts_str.strip())
            return value if math.isfinite(value) else None
        except (ValueError, TypeError):
            return None

    def parse_text(self, text: str) -> ParseReport:
        report = ParseReport()
        lines = text.splitlines()
        report.total_lines = len(lines)
        parsed_index = 0
        for line_no, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith(_HEADER_PREFIXES):
                continue
            m = _LINE_RE.match(line)
            if not m:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：格式不符合 Vector ASC 数据行")
                continue
            ts, ch, cid_text, ext, direction, kind, dlc_text, data_text = m.groups()
            if kind.lower() != "d":
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：仅支持数据帧(d)，实际为 {kind}")
                continue
            cid = int(cid_text, 16)
            if ext or cid > 0x7FF:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：仅支持标准 CAN 帧（11 位 ID）")
                continue
            dlc = int(dlc_text)
            try:
                payload = bytes.fromhex("".join(data_text.split()))
            except ValueError:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：数据不是合法十六进制")
                continue
            if dlc != len(payload):
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(
                        f"第 {line_no} 行已跳过：DLC {dlc} 与数据字节数 {len(payload)} 不一致"
                    )
                continue
            report.records.append(RawRecord(
                seq=parsed_index,
                timestamp=ts,
                channel=f"can{ch}",
                direction=direction.lower(),
                payload=payload,
                row_no=parsed_index,
                extra={
                    "can_id": f"0x{cid:X}",
                    "frame_fmt": "数据帧",
                    "frame_type": "标准帧",
                    "length": str(dlc),
                },
            ))
            parsed_index += 1
        return report
