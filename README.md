# any_protocol — CAN / 串口日志协议解析查看器

本地离线的桌面工具（Python + PyQt6 + SQLite）：

> 日志文件 →（日志格式适配器）原始记录 →（协议解析器）组帧/校验 → 字段解码 → 波形窗口。

## 分层：日志格式适配器 × 协议解析器

日志「文件格式」和「业务协议」是两个正交维度，代码里也严格分开：

```
日志文件（WZL CAN 文本 / Vector ASC / 串口文本 …）
   └─[ logformats 日志格式适配器 ]→ RawRecord（公共字段 + extra）
        └─[ parsers 协议解析器 ]→ ProtocolFrame → decode → DecodedField → 波形
```

- **日志格式适配器**（`any_protocol/logformats/`）：只负责读文件编码、识别格式、解析列、时间列解释、
  通道/方向/载荷/格式特有列（放 `RawRecord.extra`）。当前内置：
  - `wzl_can_txt`：周立功 CAN 文本（样例 `samples/Frame(0-9999).txt`、`samples/sample_can.txt` 同格式）
  - `vector_asc`：Vector ASC 文本（`base hex`，带通道号、秒时间）
  - `serial_demo_text`：串口占位假数据文本
- **协议解析器**（`any_protocol/parsers/`）：只负责业务语义（按 ID 组帧 / 流式组帧、超时/断帧、CRC 校验、
  字段解码、字段/消息扩展列声明）。当前内置 `demo_can`、`serial_demo`。
- 同一个 Demo 协议可以直接消费 WZL 文本与 ASC 读出的 CAN 记录；新增日志格式不需要复制协议，
  新增协议也不需要重写日志读取。

### 日志格式适配器接口（`any_protocol/logformats/base.py`）

```python
from logformats.base import LogFormat
from models import ColumnSpec, ParseReport, RawRecord

class MyLogFormat(LogFormat):
    format_id = "my_format"          # 唯一，持久化到批次
    name = "我的日志格式"
    version = "1.0"
    raw_columns = [ColumnSpec("can_id", "ID", 110), ...]  # 原始记录表动态列声明

    @classmethod
    def sniff(cls, head: list[str]) -> bool: ...   # 自动识别（看文件前 50 行）
    def parse_text(self, text: str) -> ParseReport: ...
    @staticmethod
    def parse_time(ts: str) -> float | None: ...   # 可选：默认 hh:mm:ss.xxx（跨午夜自动归一化）
```

- `read_source(path)` 默认处理 BOM / UTF-8 / GB18030 / UTF-16；特殊编码可覆盖。
- `normalize_times(records)` 由格式层调用 `parse_time` 填充 `RawRecord.time_s` 并处理跨午夜（+86400）。
- 日志格式必须把格式特有列写入 `RawRecord.extra`；是否展示、列名/宽度由 `raw_columns` 声明。
- `any_protocol/logformats/__init__.py` 自动发现并校验（错误隔离）；`detect_format(path)` 可按前 50 行内容自动识别。

### 协议解析器接口（`any_protocol/parsers/base.py`）

```python
from parsers.base import BaseProtocol
from models import ColumnSpec, RawRecord, ProtocolFrame, DecodedField, FieldInfo

class MyProtocol(BaseProtocol):
    protocol_id = "my_protocol"
    name = "我的协议"
    version = "1.0"
    message_columns = [ColumnSpec("base_id", "基址ID", 80)]  # 协议帧表动态列声明

    def get_groups(self): ...            # GroupSpec 列表（按 CAN ID 连续帧组帧的默认实现用）
    def get_schemas(self): ...           # MessageSchema 列表（字段解码默认实现用）
    def reassemble(self, records: list[RawRecord]) -> list[ProtocolFrame]: ...
    def decode(self, frame: ProtocolFrame) -> list[DecodedField]: ...
    def describe_fields(self) -> list[FieldInfo]: ...          # 波形字段选择器用
    def describe_message_columns(self): ...                    # 默认返回 message_columns
```

- 默认 `reassemble_by_groups` 按 `GroupSpec(base_id,count,timeout_ms)` 进行 CAN 连续 ID 组帧，
  断帧原因：`timeout / out_of_order / overwritten_by_first / eof / ungrouped`。
- 串口协议可完全重写 `reassemble()` 做流式拆帧（占位协议原因：`bad_checksum / bad_length / timeout / eof`）。
- 使用 `GroupSpec/MessageSchema/FieldDef` 时加载自动校验：分组名/ID 区间、字段 key/名称唯一、
  按位区间不重叠、偏移不越界、dtype 与 length 匹配、位域合法、timeout>0 等。
- `DecodedField.key` 在组内必须稳定唯一；`kind = number | state | bytes | text`，`number/state` 可绘波形。
- 扩展列校验：`message_columns` 的 key 不重复、有显示名、宽度正确。
- 协议加载失败/定义错误会被隔离，不影响其它协议；错误显示在主窗口「加载警告」。

## 公共列 + extra 动态列

- `RawRecord` 公共字段：`seq, timestamp, channel, direction, payload(bytes), row_no, time_s`；
  格式特有列放 `extra`，例如 CAN 的 `{"can_id": "0x00000200", "frame_fmt": "数据帧", "frame_type": "标准帧", "length": "8"}`。
- `ProtocolFrame` 公共字段：`group_name, frames, complete, reason, start_ts, end_ts,
  raw_hex, channel, start_time, end_time`；协议特有列放 `extra`（Demo CAN 的 `base_id`）。
- `ColumnSpec(key, label, width=120)` 声明 extra 中哪些键作为表格列、顺序与宽度。
  表格 SQL 用 `json_extract(extra_json, ...)` 取值，表头/列宽/显示列完全由声明生成。
- 公共列展示顺序：
  - 原始记录：通道(仅在日志格式真实提供通道时出现)、时间戳、序号、方向、[格式 extra 列…]、原始字节
  - 协议帧：通道(可选)、组名、[协议 extra 列…]、起始时间、结束时间、完整、断帧原因、帧数、拼接字节
- 没有通道信息时不出现通道列/筛选（例如 WZL 文本）；ASC 的通道号是日志真实列 → `can1` 等，
  通道筛选出现；串口占位文本的 `SERIAL1/SERIAL2` 同理。
- 通道归属在格式解析阶段解决，协议不应伪造通道。

## 功能

- **导入**：选择日志格式（默认「自动识别」，也可手动指定）+ 协议解析器；导入在后台线程执行。
  自动识别失败会提示手动选择格式；不合法行、DLC/长度不符、时间戳异常等会报告跳过行数和诊断，不静默丢数据；
  空日志/格式或协议选错不创建空批次，导入事务原子。
- **历史批次**：保存原始日志文本、格式 id/版本、协议 id/版本、统计；按导入顺序倒序，重复查看/确认删除。
- **数据浏览**：批次(+可选通道) 筛选；原始记录表/协议帧表/字段解析表；字段变化高亮（按稳定 key）。
- **改选协议**：导入后可换协议并点击「按所选协议重新组帧」；此时**只用数据库里已存的原始记录重新组帧**，
  不重新解析日志文本、不需要重新导入；原始记录与日志格式不变；失败回滚旧结果。
- **信号波形窗口**（独立顶层窗口，可多开）：
  - 每窗一个数据源（批次，有通道信息时为批次+通道），可看不同数据源/同一数据源不同字段；
  - 数字量默认阶梯保持 + 采样点；枚举/状态分色阶梯 + Y 轴状态标签；
  - 缺口：不完整/失败消息或超过断线阈值 → 断开并标浅红；阈值默认按完整消息间隔中位数×3 自动，可手动；
  - 全泳道共享时间轴 + 联动光标读数（原始值/物理值/单位/采样时刻）；缩放/平移/全览、可见区自动 Y 量程；
  - 字段搜索、勾选；多窗口互不干扰。

## 快速开始

```powershell
python -m pip install -r requirements.txt
python main.py
python -m any_protocol                       # 等价入口
python -m unittest discover -s tests -v     # 51 个单元测试
```

样例：

- `samples/Frame(0-9999).txt`：WZL CAN 文本（GB18030），`wzl_can_txt` → 90 原始记录、24 协议帧（23 完整 + 1 EOF）；
  无通道列 → 不显示通道筛选/通道列。
- `samples/sample_can.txt`：另一份同格式 WZL CAN 文本（10 条，ID 0x210…/0x450）；仅用于格式测试，
  其 ID 不在 Demo 分组里的会成 `未分组`（字段语义需另加协议定义）。
- `samples/sample.asc`：Vector ASC 文本（10 条，通道 `can1`，秒时间）；自动识别为 `vector_asc`。
  该样例的 0x210… 同样多数不属于 Demo 分组，所以主要验证格式层；也可以在同一 Demo 协议下
  喂入 0x200-0x203 的 ASC 数据直接解出完整报文（见测试）。
- `samples/serial_demo.log`：串口占位假数据，由 `python scripts/gen_serial_demo.py` 确定性生成；
  两条通道 `SERIAL1/SERIAL2`，包含跨行分包、粘两帧、垃圾字节、坏校验、超时半包、EOF 半包。
- 可多开窗口；在「数据浏览」页选批次/通道，点「打开波形窗口」，左侧勾选字段。

## 目录结构

| 文件 | 作用 |
|---|---|
| `main.py` | 根目录开发入口（调用 `any_protocol.main_window.main`；`python -m any_protocol` 等价） |
| `any_protocol/main_window.py` | PyQt6 主窗口：数据管理、数据浏览、动态列、后台任务、改选协议 |
| `any_protocol/waveform.py` | 波形窗口（pyqtgraph）：多泳道、阶梯保持、缺口、联动光标 |
| `any_protocol/waveform_data.py` | 纯 Python 波形数据模型：信号目录、序列构建、缺口判定、光标取值 |
| `any_protocol/engine.py` | 编排：格式适配器 → RawRecord → 协议组帧；导入 / 改协议重新组帧 |
| `any_protocol/db.py` | SQLite schema v4：批次(格式+协议)+原始记录+协议帧、extra_json、WAL/外键、原子事务 |
| `any_protocol/models.py` | 数据模型：`RawRecord` / `ProtocolFrame` / `DecodedField` / `FieldInfo` / `ParseReport` / `ColumnSpec` / `BatchInfo` |
| `any_protocol/__main__.py` | `python -m any_protocol` 入口 |
| `any_protocol/logformats/base.py` | 日志格式适配器基类 + 编码读取 + 时间归一化 |
| `any_protocol/logformats/wzl_can_txt.py` | 周立功 CAN 文本格式适配器（异常行诊断、长度校验、extra 列） |
| `any_protocol/logformats/vector_asc.py` | Vector ASC 格式适配器（header 忽略、通道、秒时间、标准帧/DLC 校验） |
| `any_protocol/logformats/serial_demo_text.py` | 串口占位文本格式适配器 |
| `any_protocol/parsers/base.py` | 协议基类 + 默认 CAN 组帧/字段解码 + 校验 |
| `any_protocol/parsers/demo.py` | Demo CAN 协议（12 分组、字段表、message extra 基址ID） |
| `any_protocol/parsers/serial_demo.py` | 串口占位协议（流式组帧/校验/位域解码） |
| `scripts/gen_serial_demo.py` | 生成串口假数据 |
| `samples/` | 样例日志（Frame(0-9999).txt 原样例 + 外部 sample.asc / sample_can.txt 副本 + serial_demo.log） |
| `tests/` | `unittest` 测试（格式、解析、组帧、解码、DB 事务、波形语义） |
| `tests/gui_smoke.py` | 离屏 GUI 冒烟脚本（手动运行） |

运行时生成（`.gitignore` 忽略）：`can_frames.db`（及 -wal/-shm）、`any_protocol.log`。

> 工具尚未发布：数据库不做旧 schema 迁移。启动时如发现旧版本数据库（`PRAGMA user_version` 不同），
> 会丢弃旧表并按 schema v4 重建（旧数据会丢失）。

## 数据与事务

- 批次表保存原始日志文本（唯一不可变来源）、`format_id/format_version`、`protocol_id/protocol_version`、统计。
- `frames` 是格式适配器产出的原始记录（公共列 + extra_json）；`protocol_frames` 是协议解析器产出的组帧结果。
- 导入：一个 `BEGIN IMMEDIATE` 事务内写入批次 + 全部原始记录 + 全部协议帧；任何异常回滚，不留空批次。
- 改协议：一个事务内删除旧协议帧 + 写入新协议帧 + 更新 protocol id/version/message_count；
  原始记录 `frames` 原样保留；失败回滚保留旧协议帧。
- `PRAGMA foreign_keys=ON`、`ON DELETE CASCADE`、WAL、`UNIQUE(batch_id,row_no)`。
- 原始记录 `time_s` 是格式层归一化后的秒数（支持跨午夜 +86400）；ASC 秒时间按 float 处理。

## 波形语义（重要）

- 横轴是时间（不是序号）；点来自**完整且成功解码**的协议帧，`x = 消息时间`（默认 start_time），
  `y = 协议解码后的物理值/状态码`。
- 数字量默认**阶梯保持**：值保持到下一条完整消息；不默认线性插值、不跨缺口连线。
- 枚举/状态：`kind="state"`，按状态码阶梯绘制并设置 Y 轴标签（`FieldInfo.labels`）。
- 缺口定义：
  1. 该组存在不完整消息（超时/乱序/覆盖/EOF/校验失败/长度错误等），或某条完整消息该字段缺失/解码失败；
  2. 相邻两个有效点的时间间隔 > 断线阈值（默认该组**完整消息间隔中位数×3**；窗口内可改手动毫秒值）。
- 缺口不连线；有记录的不完整消息画浅红竖带；光标落在缺口/序列外时读数为「—」。
- 性能：窗口打开时才读取该批次+通道的协议帧；首次勾选某组字段才解码该组并缓存；
  多窗口各自独立；5MB/数万行量级无需额外信号表。

## 测试

```powershell
python -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM='offscreen'; python tests/gui_smoke.py
```

覆盖：格式发现/嗅探、WZL/ASC 解析、同一协议跨格式组装、extra/动态列、v4 schema（旧库重建）、
协议改选（只用原始记录）与回滚、波形缺口/阶梯/光标、GUI 通道筛选/多窗口/手动阈值等。
