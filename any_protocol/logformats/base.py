"""日志格式适配器基类。

职责边界：
- `logformats` 层只负责「日志文本 -> RawRecord」：读文件编码、识别格式、解析列、时间列解释、
  通道/方向/载荷/CAN 等格式特有列（放进 extra）。
- `parsers` 层（协议解析器）只负责「RawRecord -> 协议帧 -> 字段」：组帧、超时、CRC、字段解码。
两者正交：一个协议可消费多种日志格式读出的记录；一种日志格式也可供多个协议使用。

新日志格式：继承 LogFormat，声明 format_id/name/version/raw_columns，实现 sniff / parse_text
（必要时覆盖 parse_time / normalize_times），放到 logformats 目录即可自动发现。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import List, Optional

from ..models import ColumnSpec, ParseReport, RawRecord


class LogFormatDefinitionError(ValueError):
    """日志格式定义校验失败。"""


class LogFormat:
    format_id: str = "base"
    name: str = "未命名日志格式"
    version: str = "1.0"

    # 原始记录表的协议/格式扩展列声明（公共列之外的表格列；对应 RawRecord.extra 的键）
    raw_columns: List[ColumnSpec] = []

    def __init__(self) -> None:
        pass

    # ------------------------------------------------------------------
    # 文件读取（所有文本格式共用；特殊编码/二进制格式可覆盖）
    # ------------------------------------------------------------------
    @classmethod
    def read_source(cls, path: Path | str) -> tuple[str, str]:
        """读取日志文本并自动识别编码，返回 (text, encoding)。

        顺序：BOM 检测 -> utf-8 strict -> gb18030 strict -> gb18030(errors=replace)。
        """
        raw = Path(path).read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            return raw.decode("utf-8-sig"), "utf-8-sig"
        if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
            return raw.decode("utf-16"), "utf-16"
        try:
            return raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            pass
        try:
            return raw.decode("gb18030"), "gb18030"
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace"), "gb18030(replace)"

    @classmethod
    def read_text_auto(cls, path: Path | str) -> str:
        return cls.read_source(path)[0]

    # ------------------------------------------------------------------
    # 格式嗅探 / 解析
    # ------------------------------------------------------------------
    @classmethod
    def sniff(cls, head: List[str]) -> bool:
        """根据文件前若干行判断是否为本格式（自动识别用）。"""
        return False

    def parse_text(self, text: str) -> ParseReport:
        raise NotImplementedError

    # ------------------------------------------------------------------
    # 时间解释与跨午夜归一化（默认实现支持 hh:mm:ss.xxx；ASC 等可覆盖 parse_time）
    # ------------------------------------------------------------------
    @staticmethod
    def parse_time(ts_str: str) -> Optional[float]:
        """返回当日秒数（或相对秒）；无法解析返回 None。"""
        try:
            h, m, s = ts_str.strip().split(":")
            parts = s.split(".")
            seconds = int(parts[0])
            frac = parts[1] if len(parts) > 1 else "0"
            return int(h) * 3600 + int(m) * 60 + seconds + float("0." + frac)
        except (ValueError, TypeError, IndexError):
            return None

    def normalize_times(self, records: List[RawRecord]) -> List[str]:
        """用本格式的 parse_time 解释时间戳，并在整批数据上处理跨午夜回绕。

        - 每个记录写入归一化时间 `time_s`（秒，可超过 86400 表示次日）；
        - 无法解析的时间戳不会崩溃，记录警告并置 None；
        - 12 小时以上的时间回退按跨午夜加 86400。
        """
        warnings: List[str] = []
        day_offset = 0.0
        prev_abs: float | None = None
        bad_times = 0
        for rec in records:
            try:
                t = self.parse_time(rec.timestamp)
            except Exception:
                t = None
            if t is None or not math.isfinite(t):
                rec.time_s = None
                bad_times += 1
                if len(warnings) < 20:
                    warnings.append(f"序号 {rec.seq} 的时间戳无法解析：{rec.timestamp!r}")
                continue
            if prev_abs is not None and t + day_offset < prev_abs - 43200.0:
                day_offset += 86400.0
            abs_t = t + day_offset
            if prev_abs is not None and abs_t < prev_abs - 1e-9:
                if len(warnings) < 20:
                    warnings.append(
                        f"序号 {rec.seq} 的时间戳出现回退：{rec.timestamp}（已按文件顺序保留）"
                    )
            rec.time_s = abs_t
            prev_abs = abs_t
        if bad_times > 20:
            warnings.append(f"另有 {bad_times - 20} 条时间戳无法解析")
        return warnings

    # ------------------------------------------------------------------
    # 扩展列声明与定义校验
    # ------------------------------------------------------------------
    def describe_raw_columns(self) -> List[ColumnSpec]:
        return list(self.raw_columns)

    def validate_definition(self) -> None:
        errors: List[str] = []
        if not getattr(self, "format_id", "") or self.format_id == "base":
            errors.append("缺少唯一 format_id")
        cols = self.describe_raw_columns()
        keys: set[str] = set()
        for spec in cols:
            if not isinstance(spec, ColumnSpec):
                errors.append(f"raw_columns 必须是 ColumnSpec：{spec!r}")
                continue
            if not spec.key or not str(spec.key).strip():
                errors.append("动态列存在空 key")
                continue
            if spec.key in keys:
                errors.append(f"动态列 key 重复：{spec.key}")
            keys.add(spec.key)
            if not spec.label:
                errors.append(f"动态列 {spec.key} 缺少显示名")
            if not isinstance(spec.width, int) or spec.width <= 0:
                errors.append(f"动态列 {spec.key} 的 width 必须为正整数")
        if errors:
            raise LogFormatDefinitionError(
                f"日志格式 {getattr(self, 'format_id', '?')} 定义有误：\n"
                + "\n".join(f"- {e}" for e in errors)
            )
