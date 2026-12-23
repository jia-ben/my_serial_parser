"""执行引擎：把「日志文本 + 日志格式适配器 + 协议解析器」变成可入库的数据。

两层各司其职：
    log_format.parse_text(text) -> RawRecord[]（含格式自己的时间/通道/extra）
    log_format.normalize_times(records) -> time_s
    protocol.reassemble(records) -> ProtocolFrame[]
改选协议时只需要从已存的原始记录重新 reassemble，不再重新解析日志文本。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Type

from . import db
from .models import ParseReport, ProtocolFrame, RawRecord
from .parsers.base import BaseProtocol
from .logformats.base import LogFormat


@dataclass
class PreparedBatch:
    source_text: str
    encoding: str
    format_id: str
    format_version: str
    protocol_id: str
    protocol_version: str
    records: List[RawRecord]
    protocol_frames: List[ProtocolFrame]
    skipped_lines: int = 0
    total_lines: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def record_count(self) -> int:
        return len(self.records)

    @property
    def message_count(self) -> int:
        return len(self.protocol_frames)


def _fill_message_defaults(frames: list[ProtocolFrame]) -> None:
    """协议作者没填 channel/start/end 等便利字段时由引擎尽量补齐。"""
    for pf in frames:
        if not isinstance(pf, ProtocolFrame):
            raise TypeError("reassemble 返回了非 ProtocolFrame 对象")
        if not pf.channel and pf.frames:
            pf.channel = pf.frames[0].channel
        if not pf.start_ts and pf.frames:
            pf.start_ts = pf.frames[0].timestamp
        if not pf.end_ts and pf.frames:
            pf.end_ts = pf.frames[-1].timestamp
        if pf.start_time is None and pf.frames:
            pf.start_time = pf.frames[0].time_s
        if pf.end_time is None and pf.frames:
            pf.end_time = pf.frames[-1].time_s


def prepare_from_text(format_cls: Type[LogFormat], protocol_cls: Type[BaseProtocol],
                      text: str, encoding: str = "") -> PreparedBatch:
    """格式解析 + 时间归一化 + 协议组帧。失败会抛异常，不产生任何派生数据。"""
    log_format = format_cls()
    report = log_format.parse_text(text)
    if not isinstance(report, ParseReport):
        raise TypeError("日志格式适配器的 parse_text 必须返回 ParseReport")
    if not report.records:
        detail = "\n".join(report.warnings[:5])
        raise ValueError(
            "未解析到任何原始记录：可能选错了日志格式/协议，或日志为空。"
            + (f"\n诊断：\n{detail}" if detail else "")
        )

    warnings: List[str] = list(report.warnings)
    warnings.extend(log_format.normalize_times(report.records))

    protocol = protocol_cls()
    frames = protocol.reassemble(report.records)
    if frames is None:
        frames = []
    if not isinstance(frames, list):
        raise TypeError("reassemble 必须返回 list[ProtocolFrame]")
    _fill_message_defaults(frames)

    return PreparedBatch(
        source_text=text,
        encoding=encoding,
        format_id=format_cls.format_id,
        format_version=getattr(format_cls, "version", ""),
        protocol_id=protocol_cls.protocol_id,
        protocol_version=getattr(protocol_cls, "version", ""),
        records=report.records,
        protocol_frames=frames,
        skipped_lines=report.skipped_lines,
        total_lines=report.total_lines,
        warnings=warnings,
    )


def prepare_from_file(format_cls: Type[LogFormat], protocol_cls: Type[BaseProtocol],
                      path: str | Path) -> PreparedBatch:
    text, encoding = format_cls.read_source(path)
    return prepare_from_text(format_cls, protocol_cls, text, encoding)


def save_prepared(prepared: PreparedBatch, source_file: str) -> int:
    """把准备好的结果原子写入数据库，返回 batch_id。"""
    return db.create_batch(
        source_file=source_file,
        source_text=prepared.source_text,
        encoding=prepared.encoding,
        format_id=prepared.format_id,
        format_version=prepared.format_version,
        protocol_id=prepared.protocol_id,
        protocol_version=prepared.protocol_version,
        records=prepared.records,
        proto_frames=prepared.protocol_frames,
        skipped_count=prepared.skipped_lines,
        warnings=prepared.warnings,
    )


def import_file(format_cls: Type[LogFormat], protocol_cls: Type[BaseProtocol],
                path: str | Path, source_file: str) -> tuple[int, PreparedBatch]:
    prepared = prepare_from_file(format_cls, protocol_cls, path)
    batch_id = save_prepared(prepared, source_file)
    return batch_id, prepared


def _fill_record_from_db_fields(records: List[RawRecord]) -> None:
    """从数据库读回的 RawRecord 已带 time_s/channel/extra；这里只确认类型。"""
    for r in records:
        if not isinstance(r, RawRecord):
            raise TypeError("从数据库读回的原始记录类型错误")


def reparse_batch(batch_id: int, protocol_cls: Type[BaseProtocol]) -> PreparedBatch:
    """改选协议：只用数据库中已存的原始记录重新组帧，不重新解析日志文本/不重新导入。

    之前的结果（原始记录）保持不变；失败时保留旧协议帧结果。
    """
    source = db.get_batch_source(batch_id)
    if source is None:
        raise ValueError(f"批次 {batch_id} 不存在")
    records = db.load_batch_frames(batch_id)
    _fill_record_from_db_fields(records)
    if not records:
        raise ValueError("批次没有原始记录，无法重新组帧")
    protocol = protocol_cls()
    frames = protocol.reassemble(records)
    if frames is None:
        frames = []
    if not isinstance(frames, list):
        raise TypeError("reassemble 必须返回 list[ProtocolFrame]")
    _fill_message_defaults(frames)
    db.replace_batch_protocol(
        batch_id,
        protocol_id=protocol_cls.protocol_id,
        protocol_version=getattr(protocol_cls, "version", ""),
        proto_frames=frames,
    )
    return PreparedBatch(
        source_text=source["source_text"],
        encoding=source.get("encoding", ""),
        format_id=source.get("format_id", ""),
        format_version=source.get("format_version", ""),
        protocol_id=protocol_cls.protocol_id,
        protocol_version=getattr(protocol_cls, "version", ""),
        records=records,
        protocol_frames=frames,
        skipped_lines=int(source.get("skipped_count", 0) or 0),
        total_lines=0,
        warnings=[],
    )
