"""串口占位假数据文本格式（仅用于演示/测试）。

每行是一段带时间戳、通道、方向的十六进制字节块：
    时间戳<TAB>通道<TAB>方向<TAB>HEX 字节块
以 # 开头的行和“时间戳”表头行被视为注释/表头；通道、方向是文件自带信息。
日志由 scripts/gen_serial_demo.py 确定性生成到 samples/serial_demo.log。
"""
from __future__ import annotations

import re
from typing import List

from ..models import ParseReport, RawRecord
from .base import LogFormat

_DATA_RE = re.compile(
    r"^\s*\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\t[^\t]+\t[^\t]+\t[0-9A-Fa-f ]+\s*$"
)


class SerialDemoTextFormat(LogFormat):
    format_id = "serial_demo_text"
    name = "串口占位文本（假数据）"
    version = "1.0"

    raw_columns = []

    @classmethod
    def sniff(cls, head: List[str]) -> bool:
        for line in head:
            text = line.rstrip("\r\n")
            if "串口占位日志" in text or _DATA_RE.match(text):
                return True
        return False

    def parse_text(self, text: str) -> ParseReport:
        report = ParseReport()
        lines = text.splitlines()
        report.total_lines = len(lines)
        parsed_index = 0
        for line_no, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 4:
                parts = line.split()
                if len(parts) < 4:
                    report.skipped_lines += 1
                    if len(report.warnings) < 50:
                        report.warnings.append(f"第 {line_no} 行已跳过：需要 时间戳/通道/方向/数据 四列")
                    continue
                parts = [parts[0], parts[1], parts[2], " ".join(parts[3:])]
            ts, channel, direction, data_text = [p.strip() for p in parts]
            if ts == "时间戳":
                continue
            try:
                payload = bytes.fromhex("".join(data_text.split()))
            except ValueError:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：数据不是合法十六进制")
                continue
            if not payload:
                report.skipped_lines += 1
                if len(report.warnings) < 50:
                    report.warnings.append(f"第 {line_no} 行已跳过：数据为空")
                continue
            report.records.append(RawRecord(
                seq=parsed_index,
                timestamp=ts,
                channel=channel,
                direction=direction,
                payload=payload,
                row_no=parsed_index,
            ))
            parsed_index += 1
        return report
