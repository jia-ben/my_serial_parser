from dataclasses import dataclass, field
from typing import List, Any

@dataclass
class CanFrame:
    timestamp: str
    seq: int
    direction: str
    can_id: str
    frame_fmt: str
    frame_type: str
    length: int
    data: str

@dataclass
class ProtocolFrame:
    group_name: str
    base_id: int
    frames: List[CanFrame]
    complete: bool
    reason: str = ""
    start_ts: str = ""
    end_ts: str = ""
    raw_hex: str = ""

@dataclass
class DecodedField:
    name: str
    raw_value: str
    value: Any
    display: str
    unit: str = ""
    changed: bool = False