"""核心数据模型。

公共字段 + extra 动态扩展列：
- RawRecord / ProtocolFrame 只带跨协议通用的公共字段；
- CAN ID、帧格式、帧类型、长度、基址 ID 等协议特有信息放在 `extra: dict[str, str]`；
- 协议用 `ColumnSpec` 声明 extra 中哪些键要显示成表格列、列名与宽度、顺序；
  界面按「公共列 + 协议声明的 extra 列」动态生成表格。
协议实现可以自由决定时间、通道、组帧与字段，只要最终产出这些模型即可。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ColumnSpec:
    """协议声明的一个动态表格列（对应 RawRecord.extra / ProtocolFrame.extra 中的键）。"""

    key: str
    label: str
    width: int = 120


@dataclass
class RawRecord:
    """日志中的一条原始记录（协议尚未组帧前）。

    公共字段：顺序、时间、可选通道/方向、原始字节；其余协议特有字段放 extra。
    CAN 的 ID/帧格式/帧类型/长度、串口的其它辅助信息都是 extra 中的键。
    """

    seq: int                      # 日志里的序号（展示用）
    timestamp: str                # 日志里的原始时间戳文本
    channel: str = ""             # 可选通道（只有源数据确实提供才填，默认空）
    direction: str = ""           # 接收/发送 等原始方向文本
    payload: bytes = b""          # 原始字节
    row_no: int = 0               # 文件中的顺序（0 起），用于稳定排序
    time_s: Optional[float] = None     # 归一化后的时间（秒），由引擎填充
    extra: Dict[str, str] = field(default_factory=dict)  # 协议扩展列

    @property
    def data_hex(self) -> str:
        return self.payload.hex(" ").upper()

    @property
    def length(self) -> int:
        return len(self.payload)


@dataclass
class ProtocolFrame:
    """协议组帧后的一帧「消息」。"""

    group_name: str
    frames: List[RawRecord]
    complete: bool
    reason: str = ""
    start_ts: str = ""
    end_ts: str = ""
    raw_hex: str = ""             # 供解码使用的原始字节（CAN=各帧数据拼接；串口=帧载荷）
    channel: str = ""
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    extra: Dict[str, str] = field(default_factory=dict)  # 协议扩展列（如 CAN 的基址ID）


@dataclass
class DecodedField:
    """协议解码后的一个字段。"""

    key: str
    name: str
    raw_value: str
    value: Any                    # number / state 为数值；bytes 为 bytes；text 为 str
    display: str                  # 面向用户的物理值文本（枚举会带 (含义)）
    unit: str = ""
    kind: str = "text"            # number | state | bytes | text
    labels: Optional[Dict[int, str]] = None
    changed: bool = False


@dataclass
class FieldInfo:
    """供字段选择器/波形图使用的字段元数据（不依赖具体协议实现）。"""

    group_name: str
    key: str
    name: str
    unit: str = ""
    kind: str = "text"            # number | state | bytes | text
    labels: Dict[int, str] = field(default_factory=dict)

    @property
    def plottable(self) -> bool:
        return self.kind in ("number", "state")


@dataclass
class ParseReport:
    """一次日志文本解析的结果与兜底诊断。"""

    records: List[RawRecord] = field(default_factory=list)
    total_lines: int = 0
    skipped_lines: int = 0
    warnings: List[str] = field(default_factory=list)


@dataclass
class BatchInfo:
    """批次摘要（列表用，不包含大字段 source_text）。"""

    batch_id: int
    import_time: str
    source_file: str
    format_id: str
    format_version: str
    protocol_id: str
    protocol_version: str
    record_count: int
    message_count: int
    skipped_count: int
