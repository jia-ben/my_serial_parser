"""CAN / 串口日志协议解析查看器（PyQt6 主窗口）。

核心流程：
  数据管理：选择/自动识别日志格式 + 选择协议解析器导入日志（后台线程、事务、诊断报告）。
  数据浏览：查看原始记录与重组协议帧、字段解析；可改选协议解析器（只用已存原始记录重新组帧，无需重导入）。
  信号波形：独立顶层窗口，可多开；每个窗口查看一个批次+通道的若干字段。
"""
from __future__ import annotations

import logging
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtSql import QSqlDatabase, QSqlQuery, QSqlQueryModel
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QSplitter, QTableView, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
    QWidget,
)

from . import db, engine
from .models import BatchInfo, ProtocolFrame
from .parsers import discover_protocols
from .logformats import discover_formats, detect_format
from .waveform import WaveformWindow


def _json_extract_expr(key: str) -> str:
    """extra_json 中取一个键的 SQLite 表达式（键经 JSON/SQL 双重转义，安全）。"""
    path = '$."' + str(key).replace("\\", "\\\\").replace('"', '\\"') + '"'
    sql_literal = "'" + path.replace("'", "''") + "'"
    return f"json_extract(extra_json, {sql_literal})"


def _build_raw_plan(log_format, has_channel: bool) -> list[dict]:
    """原始记录表的动态列计划：公共列 [+ 日志格式适配器声明的 extra 列]。"""
    cols: list[dict] = []
    if has_channel:
        cols.append({"key": "channel", "label": "通道", "width": 70, "expr": "channel"})
    cols.extend([
        {"key": "timestamp", "label": "时间戳", "width": 150, "expr": "timestamp"},
        {"key": "seq", "label": "序号", "width": 60, "expr": "seq"},
        {"key": "direction", "label": "方向", "width": 55, "expr": "direction"},
    ])
    if log_format is not None:
        for spec in log_format.describe_raw_columns():
            cols.append({
                "key": f"extra:{spec.key}", "label": spec.label,
                "width": spec.width, "expr": _json_extract_expr(spec.key),
            })
    cols.append({"key": "data", "label": "原始字节", "width": 360, "expr": "data"})
    return cols


def _build_protocol_plan(protocol, has_channel: bool) -> list[dict]:
    """协议帧表的动态列计划：公共列 [+ 协议声明的 extra 列]。"""
    cols: list[dict] = []
    if has_channel:
        cols.append({"key": "channel", "label": "通道", "width": 70, "expr": "channel"})
    cols.append({"key": "group_name", "label": "组名", "width": 130, "expr": "group_name"})
    if protocol is not None:
        for spec in protocol.describe_message_columns():
            cols.append({
                "key": f"extra:{spec.key}", "label": spec.label,
                "width": spec.width, "expr": _json_extract_expr(spec.key),
            })
    cols.extend([
        {"key": "start_ts", "label": "起始时间", "width": 150, "expr": "start_ts"},
        {"key": "end_ts", "label": "结束时间", "width": 150, "expr": "end_ts"},
        {"key": "complete", "label": "完整", "width": 55, "expr": "complete"},
        {"key": "reason", "label": "断帧原因", "width": 120, "expr": "reason"},
        {"key": "frame_count", "label": "帧数", "width": 60, "expr": "frame_count"},
        {"key": "raw_hex", "label": "拼接字节", "width": 360, "expr": "raw_hex"},
    ])
    return cols


def _sql_select(plan: list[dict]) -> str:
    return ", ".join(f"{col['expr']} AS c{i}" for i, col in enumerate(plan))


class _BackgroundTask(QThread):
    """把耗时解析/写库放到线程里，避免 GUI 冻结；结果通过 queued signal 回主线程。"""

    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception:
            self.failed.emit(traceback.format_exc())
        else:
            self.succeeded.emit(result)


class MainWindow(QMainWindow):
    data_changed = pyqtSignal(int)   # 批次被重新组帧/删除，通知已打开的波形窗口

    def __init__(self):
        super().__init__()
        self.setWindowTitle("CAN / 串口 日志协议解析查看器")
        self.resize(1440, 860)

        self._protocols, self._protocol_errors = discover_protocols()
        self._protocols_by_id = {cls.protocol_id: cls for cls in self._protocols}
        self._formats, self._format_errors = discover_formats()
        self._formats_by_id = {cls.format_id: cls for cls in self._formats}
        self._batches: List[BatchInfo] = []
        self._current_batch: Optional[BatchInfo] = None
        self._current_protocol = None      # 当前批次所用解析器的实例（用于解码显示）
        self._current_format = None        # 当前批次所用日志格式适配器的实例（原始记录动态列）
        self._last_field_values: dict[str, str] = {}
        self._last_field_group: Optional[str] = None
        self._raw_plan: list[dict] = []
        self._proto_plan: list[dict] = []
        self._proto_col_index: dict[str, int] = {}
        self._proto_extra_keys: list[str] = []
        self._task: Optional[_BackgroundTask] = None
        self._busy = False
        self._wave_windows: List[WaveformWindow] = []
        self._conn_name = f"any_protocol_read_{id(self)}"

        self._init_ui()
        self._init_db()
        self._populate_protocol_combos()
        self._refresh_batch_list()
        self._sync_buttons()

    # ------------------------------------------------------------------ UI
    def _init_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_manage_page(), "数据管理")
        self.tabs.addTab(self._build_browse_page(), "数据浏览")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs)
        self.setCentralWidget(central)

    def _build_manage_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("日志格式:"))
        self.import_format_combo = QComboBox()
        self.import_format_combo.setMinimumWidth(210)
        bar.addWidget(self.import_format_combo)
        bar.addWidget(QLabel("协议解析器:"))
        self.import_proto_combo = QComboBox()
        self.import_proto_combo.setMinimumWidth(240)
        bar.addWidget(self.import_proto_combo)
        self.btn_import = QPushButton("导入日志")
        self.btn_import.clicked.connect(self.on_import)
        bar.addWidget(self.btn_import)
        self.btn_delete = QPushButton("删除选中记录")
        self.btn_delete.clicked.connect(self.on_delete_current)
        bar.addWidget(self.btn_delete)
        bar.addStretch()
        layout.addLayout(bar)

        self.manage_info_label = QLabel(
            "导入时选择日志格式（可自动识别）与协议解析器；导入在后台线程执行，结束后报告跳过行等诊断信息。"
        )
        self.manage_info_label.setWordWrap(True)
        self.manage_info_label.setStyleSheet("color:#555;")
        layout.addWidget(self.manage_info_label)

        layout.addWidget(QLabel("导入记录（按导入顺序倒序）："))
        self.batch_list = QListWidget()
        self.batch_list.currentItemChanged.connect(lambda *_: self._sync_buttons())
        layout.addWidget(self.batch_list, 1)

        self.protocol_error_label = QLabel("")
        self.protocol_error_label.setWordWrap(True)
        self.protocol_error_label.setStyleSheet("color:#a33;")
        self.protocol_error_label.setVisible(False)
        layout.addWidget(self.protocol_error_label)
        return page

    def _build_browse_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("数据源(批次):"))
        self.batch_combo = QComboBox()
        self.batch_combo.setMinimumWidth(380)
        self.batch_combo.currentIndexChanged.connect(lambda _: self._on_batch_changed())
        bar.addWidget(self.batch_combo)

        self.channel_label = QLabel("通道:")
        bar.addWidget(self.channel_label)
        self.channel_combo = QComboBox()
        self.channel_combo.setMinimumWidth(110)
        self.channel_combo.currentIndexChanged.connect(self._on_channel_changed)
        bar.addWidget(self.channel_combo)
        self.channel_label.setVisible(False)
        self.channel_combo.setVisible(False)

        bar.addWidget(QLabel("协议解析器:"))
        self.proto_combo = QComboBox()
        self.proto_combo.setMinimumWidth(220)
        self.proto_combo.currentIndexChanged.connect(lambda _: self._update_reparse_hint())
        bar.addWidget(self.proto_combo)

        self.btn_reparse = QPushButton("按所选协议重新组帧")
        self.btn_reparse.clicked.connect(self.on_reparse)
        bar.addWidget(self.btn_reparse)

        self.btn_waveform = QPushButton("打开波形窗口")
        self.btn_waveform.clicked.connect(self.on_open_waveform)
        bar.addWidget(self.btn_waveform)
        bar.addStretch()
        layout.addLayout(bar)

        self.browse_info_label = QLabel("")
        self.browse_info_label.setWordWrap(True)
        self.browse_info_label.setStyleSheet("color:#555;")
        layout.addWidget(self.browse_info_label)

        self.browse_tabs = QTabWidget()

        # 原始记录
        self.raw_table = QTableView()
        self.raw_model = QSqlQueryModel(self)
        self.raw_table.setModel(self.raw_model)
        self._setup_header_menu(self.raw_table)

        # 重组协议帧 + 字段解析
        proto_page = QWidget()
        proto_layout = QVBoxLayout(proto_page)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.proto_table = QTableView()
        self.proto_model = QSqlQueryModel(self)
        self.proto_table.setModel(self.proto_model)
        self.proto_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.proto_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self._setup_header_menu(self.proto_table)
        left_layout.addWidget(self.proto_table)

        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(6, 0, 0, 0)
        self.field_header = QLabel("字段解析：请选择左侧协议帧")
        self.field_header.setWordWrap(True)
        self.field_table = QTableWidget(0, 4)
        self.field_table.setHorizontalHeaderLabels(["字段名", "原始值", "物理值", "单位"])
        self.field_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.field_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.field_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        right_layout.addWidget(self.field_header)
        right_layout.addWidget(self.field_table)

        splitter.addWidget(left_widget)
        splitter.addWidget(right_widget)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        proto_layout.addWidget(splitter)

        self.browse_tabs.addTab(self.raw_table, "原始 CAN 帧")
        self.browse_tabs.addTab(proto_page, "重组协议帧")
        self.proto_table.selectionModel().currentRowChanged.connect(self._on_proto_row_selected)

        layout.addWidget(self.browse_tabs, 1)
        return page

    def _setup_header_menu(self, table: QTableView) -> None:
        header = table.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(lambda pos, t=table: self._show_header_menu(t, pos))

    def _show_header_menu(self, table: QTableView, pos) -> None:
        model = table.model()
        if model is None:
            return
        menu = QMenu(self)
        for col in range(model.columnCount()):
            name = model.headerData(col, Qt.Orientation.Horizontal)
            action = menu.addAction(str(name))
            action.setCheckable(True)
            action.setChecked(not table.isColumnHidden(col))
            action.toggled.connect(lambda checked, c=col, t=table: t.setColumnHidden(c, not checked))
        menu.exec(table.horizontalHeader().mapToGlobal(pos))

    def _populate_protocol_combos(self) -> None:
        self.import_format_combo.blockSignals(True)
        self.import_format_combo.clear()
        if self._formats:
            self.import_format_combo.addItem("自动识别", None)
            for cls in self._formats:
                self.import_format_combo.addItem(f"{cls.name} v{cls.version}", cls.format_id)
        else:
            self.import_format_combo.addItem("（未发现可用日志格式）", None)
        self.import_format_combo.blockSignals(False)
        for combo in (self.import_proto_combo, self.proto_combo):
            combo.blockSignals(True)
            combo.clear()
            if not self._protocols:
                combo.addItem("（未发现可用协议）", None)
            for cls in self._protocols:
                combo.addItem(f"{cls.name} v{cls.version}", cls.protocol_id)
            combo.blockSignals(False)
        all_errors = list(self._format_errors) + list(self._protocol_errors)
        if all_errors:
            self.protocol_error_label.setText(
                "加载警告：\n" + "\n".join(all_errors)
            )
            self.protocol_error_label.setVisible(True)
        self.manage_info_label.setText(
            "导入时选择日志格式（可自动识别）与协议解析器；导入在后台线程执行，不会阻塞界面。"
            + f" 可用日志格式 {len(self._formats)} 个，协议 {len(self._protocols)} 个。"
        )

    # ------------------------------------------------------------------ DB
    def _init_db(self) -> None:
        db.init_db()
        self.db = QSqlDatabase.addDatabase("QSQLITE", self._conn_name)
        self.db.setDatabaseName(db.DB_PATH)
        self.db.setConnectOptions("QSQLITE_BUSY_TIMEOUT=30000")
        if not self.db.open():
            QMessageBox.critical(self, "数据库错误", self.db.lastError().text())
            return
        QSqlQuery(self.db).exec("PRAGMA busy_timeout=30000")

    def _close_read_db(self) -> None:
        self.raw_model.clear()
        self.proto_model.clear()
        self.field_table.setRowCount(0)
        self.field_header.setText("字段解析：请选择左侧协议帧")
        self._last_field_values = {}
        self._last_field_group = None
        if self.db.isOpen():
            self.db.close()

    def _ensure_read_db(self) -> None:
        if not self.db.isOpen():
            if not self.db.open():
                logging.error("无法重新打开数据库: %s", self.db.lastError().text())

    def closeEvent(self, event) -> None:  # noqa: N802
        for win in list(self._wave_windows):
            try:
                win.close()
            except Exception:
                pass
        if self._task is not None and self._task.isRunning():
            self._task.wait(3000)
        self._close_read_db()
        super().closeEvent(event)

    # ------------------------------------------------------------------ 批次列表 / 数据源
    def _refresh_batch_list(self, select_batch_id: Optional[int] = None) -> None:
        current = select_batch_id
        if current is None and self.batch_combo.count() > 0:
            current = self.batch_combo.currentData()
        self._batches = db.list_batches()

        self.batch_list.blockSignals(True)
        self.batch_list.clear()
        for b in self._batches:
            fcls = self._formats_by_id.get(b.format_id)
            fmt_label = f"{fcls.name} v{b.format_version}" if fcls else f"{b.format_id} v{b.format_version}"
            cls = self._protocols_by_id.get(b.protocol_id)
            parser_label = f"{cls.name} v{b.protocol_version}" if cls else f"{b.protocol_id} v{b.protocol_version} (不可用)"
            item = QListWidgetItem(
                f"#{b.batch_id}  [{b.import_time}]  {b.source_file}\n"
                f"    格式: {fmt_label} · 协议: {parser_label} · 原始记录 {b.record_count} · 协议帧 {b.message_count}"
                + (f" · 跳过行 {b.skipped_count}" if b.skipped_count else "")
            )
            item.setData(Qt.ItemDataRole.UserRole, b.batch_id)
            item.setToolTip(
                f"来源文件: {b.source_file}\n导入时间: {b.import_time}\n批次: {b.batch_id}\n"
                f"日志格式: {b.format_id} v{b.format_version}\n协议: {b.protocol_id} v{b.protocol_version}"
            )
            self.batch_list.addItem(item)
        self.batch_list.blockSignals(False)

        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        for b in self._batches:
            self.batch_combo.addItem(f"#{b.batch_id}  [{b.import_time}]  {b.source_file}", b.batch_id)
        idx = self.batch_combo.findData(current) if current is not None else -1
        if idx < 0 and self.batch_combo.count() > 0:
            idx = 0
        if idx >= 0:
            self.batch_combo.setCurrentIndex(idx)
        self.batch_combo.blockSignals(False)

        # 同步管理页列表的选中项
        self.batch_list.blockSignals(True)
        sel = self.batch_list.currentItem()
        if sel is None or self.batch_list.row(sel) < 0:
            chosen_id = self.batch_combo.currentData()
            for row in range(self.batch_list.count()):
                if self.batch_list.item(row).data(Qt.ItemDataRole.UserRole) == chosen_id:
                    self.batch_list.setCurrentRow(row)
                    break
            if self.batch_list.currentRow() < 0 and self.batch_list.count() > 0:
                self.batch_list.setCurrentRow(0)
        self.batch_list.blockSignals(False)

        self._on_batch_changed()

    def _on_batch_changed(self) -> None:
        bid = self.batch_combo.currentData()
        self._current_batch = next((b for b in self._batches if b.batch_id == bid), None)
        prev_channel = self.channel_combo.currentData()
        self._last_field_values = {}
        self._last_field_group = None

        if self._current_batch is None:
            self._current_protocol = None
            self._current_format = None
            self.channel_label.setVisible(False)
            self.channel_combo.setVisible(False)
            self.channel_combo.blockSignals(True)
            self.channel_combo.clear()
            self.channel_combo.blockSignals(False)
            self.browse_info_label.setText("暂无数据：请先在“数据管理”页导入日志。")
            self.proto_combo.blockSignals(True)
            if self.proto_combo.count() > 0:
                self.proto_combo.setCurrentIndex(0)
            self.proto_combo.blockSignals(False)
            self._load_tables()
            self._sync_buttons()
            return

        b = self._current_batch
        # 通道：来自该批次派生记录的 DISTINCT channel
        try:
            channels = db.list_channels(b.batch_id)
        except Exception:
            channels = []
        # 通道是可选信息：源日志/协议没有提供时（channels 为空）不伪造、不显示筛选，
        # 界面把通道列与通道下拉框一起隐藏，数据作为单一数据源。
        has_channel_info = bool(channels)
        self.channel_label.setVisible(has_channel_info)
        self.channel_combo.setVisible(has_channel_info)
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        if has_channel_info:
            self.channel_combo.addItem("全部通道", "")
            for c in channels:
                self.channel_combo.addItem(str(c), c)
            cidx = self.channel_combo.findData(prev_channel) if prev_channel is not None else -1
            if cidx < 0:
                cidx = 0
            self.channel_combo.setCurrentIndex(cidx)
        self.channel_combo.blockSignals(False)

        # 下拉框回到该批次当前使用的协议解析器
        self.proto_combo.blockSignals(True)
        pidx = self.proto_combo.findData(b.protocol_id)
        if pidx >= 0:
            self.proto_combo.setCurrentIndex(pidx)
        elif self.proto_combo.count() > 0:
            self.proto_combo.setCurrentIndex(0)
        self.proto_combo.blockSignals(False)

        fcls = self._formats_by_id.get(b.format_id)
        try:
            self._current_format = fcls() if fcls is not None else None
        except Exception:
            self._current_format = None
        format_text = (f"{fcls.name} v{b.format_version}" if fcls
                       else f"{b.format_id} v{b.format_version}（不可用）")
        cls = self._protocols_by_id.get(b.protocol_id)
        try:
            self._current_protocol = cls() if cls is not None else None
        except Exception:
            self._current_protocol = None
        parser_text = (f"{cls.name} v{b.protocol_version}" if cls
                       else f"{b.protocol_id} v{b.protocol_version}（不可用，可改选其它协议后重新组帧）")
        self.browse_info_label.setText(
            f"批次 #{b.batch_id} · {b.source_file} · 日志格式: {format_text} · 协议: {parser_text} · "
            f"原始记录 {b.record_count} · 协议帧 {b.message_count}"
            + (f" · 导入跳过 {b.skipped_count} 行" if b.skipped_count else "")
        )
        self._load_tables()
        self._update_reparse_hint()
        self._sync_buttons()

    def _on_channel_changed(self, *args) -> None:
        self._load_tables()

    def _on_tab_changed(self, index: int) -> None:
        # 进入浏览页时刷新一次（导入/删除/重解析后各回调也会主动刷新）
        if index == 1:
            self._ensure_read_db()
            self._refresh_batch_list(select_batch_id=self.batch_combo.currentData())
            self._sync_buttons()

    def _on_proto_combo_changed(self) -> None:
        self._update_reparse_hint()

    def _update_reparse_hint(self) -> None:
        if self._current_batch is None:
            self.btn_reparse.setText("按所选协议重新组帧")
            return
        b = self._current_batch
        selected_id = self.proto_combo.currentData()
        cls = self._protocols_by_id.get(selected_id) if selected_id else None
        diff_parser = selected_id != b.protocol_id
        stale_version = (not diff_parser and cls is not None
                         and getattr(cls, "version", "") != b.protocol_version)
        changed = diff_parser or stale_version
        self.btn_reparse.setText("按所选协议重新组帧 ●" if changed else "按所选协议重新组帧")
        hint = "将只用已保存的原始记录重新组帧并替换协议帧结果（无需重新解析日志文本/重新导入）"
        if diff_parser:
            hint += "；当前所选协议与批次当前协议不同，点击应用"
        elif stale_version:
            hint += f"；当前代码版本 v{cls.version} 与批次存的结果 v{b.protocol_version} 不同，点击升级"
        self.btn_reparse.setToolTip(hint)

    def _sync_buttons(self) -> None:
        busy = self._busy
        has_protocols = bool(self._protocols)
        has_formats = bool(self._formats)
        can_import = has_protocols and has_formats
        self.btn_import.setEnabled((not busy) and can_import)
        self.import_proto_combo.setEnabled((not busy) and has_protocols)
        self.import_format_combo.setEnabled((not busy) and has_formats)
        self.btn_delete.setEnabled((not busy) and self.batch_list.currentItem() is not None)
        has_batch = self._current_batch is not None
        self.btn_reparse.setEnabled((not busy) and has_batch and self.proto_combo.currentData() is not None)
        self.btn_waveform.setEnabled((not busy) and has_batch)
        self.batch_combo.setEnabled(not busy)
        self.proto_combo.setEnabled(not busy)
        self.channel_combo.setEnabled(not busy)

    # ------------------------------------------------------------------ 表格加载
    def _clear_tables(self) -> None:
        self.raw_model.clear()
        self.proto_model.clear()
        self._raw_plan = []
        self._proto_plan = []
        self._proto_col_index = {}
        self._proto_extra_keys = []
        self.field_table.setRowCount(0)
        self.field_header.setText("字段解析：请选择左侧协议帧")
        self._last_field_values = {}
        self._last_field_group = None

    def _load_tables(self) -> None:
        if not self.db.isOpen():
            return
        batch_id = self.batch_combo.currentData()
        if batch_id is None:
            self._clear_tables()
            return
        channel = self.channel_combo.currentData() or ""
        has_channel = self.channel_combo.count() > 0
        protocol = self._current_protocol
        log_format = self._current_format
        try:
            self._raw_plan = _build_raw_plan(log_format, has_channel)
            self._proto_plan = _build_protocol_plan(protocol, has_channel)
        except Exception:
            logging.exception("动态列声明解析失败，退回只有公共列")
            self._raw_plan = _build_raw_plan(None, has_channel)
            self._proto_plan = _build_protocol_plan(None, has_channel)
        self._proto_col_index = {c["key"]: i for i, c in enumerate(self._proto_plan)}
        self._proto_extra_keys = [
            c["key"][len("extra:"):] for c in self._proto_plan if c["key"].startswith("extra:")
        ]

        self.raw_table.setUpdatesEnabled(False)
        self.proto_table.setUpdatesEnabled(False)
        try:
            raw_sql = "SELECT " + _sql_select(self._raw_plan) + " FROM frames WHERE batch_id = ?"
            raw_params: list[Any] = [batch_id]
            if channel:
                raw_sql += " AND channel = ?"
                raw_params.append(channel)
            raw_sql += " ORDER BY row_no"
            q1 = QSqlQuery(self.db)
            q1.prepare(raw_sql)
            for p in raw_params:
                q1.addBindValue(p)
            if q1.exec():
                self.raw_model.setQuery(q1)
                self._apply_plan(self.raw_table, self.raw_model, self._raw_plan)
            else:
                logging.error("raw query failed: %s", q1.lastError().text())

            proto_sql = "SELECT " + _sql_select(self._proto_plan) + " FROM protocol_frames WHERE batch_id = ?"
            proto_params: list[Any] = [batch_id]
            if channel:
                proto_sql += " AND channel = ?"
                proto_params.append(channel)
            proto_sql += " ORDER BY COALESCE(start_time, 0.0), id"
            q2 = QSqlQuery(self.db)
            q2.prepare(proto_sql)
            for p in proto_params:
                q2.addBindValue(p)
            if q2.exec():
                self.proto_model.setQuery(q2)
                self._apply_plan(self.proto_table, self.proto_model, self._proto_plan)
            else:
                logging.error("proto query failed: %s", q2.lastError().text())

            self.field_table.setRowCount(0)
            self.field_header.setText("字段解析：请选择左侧协议帧")
            self._last_field_values = {}
            self._last_field_group = None
        finally:
            self.raw_table.setUpdatesEnabled(True)
            self.proto_table.setUpdatesEnabled(True)

    @staticmethod
    def _apply_plan(table: QTableView, model: QSqlQueryModel, plan: list[dict]) -> None:
        """按动态列计划设置表头、宽度并显示全部计划列。"""
        for i, col in enumerate(plan):
            model.setHeaderData(i, Qt.Orientation.Horizontal, col["label"])
            table.setColumnHidden(i, False)
            table.setColumnWidth(i, col["width"])

    def _on_proto_row_selected(self, current, previous) -> None:
        if not current.isValid() or self._current_protocol is None:
            return
        row = current.row()

        def cell(key: str) -> Any:
            col = self._proto_col_index.get(key)
            if col is None:
                return None
            return self.proto_model.data(self.proto_model.index(row, col))

        channel = str(cell("channel") or "")
        group_name = str(cell("group_name") or "")
        try:
            complete = bool(int(cell("complete") or 0))
        except (TypeError, ValueError):
            complete = False
        reason = str(cell("reason") or "")
        raw_hex = str(cell("raw_hex") or "")
        start_ts = str(cell("start_ts") or "")
        end_ts = str(cell("end_ts") or "")
        extra: dict[str, str] = {}
        for key in self._proto_extra_keys:
            value = cell("extra:" + key)
            if value is not None:
                extra[key] = str(value)

        pf = ProtocolFrame(
            group_name=group_name,
            frames=[],
            complete=complete,
            reason=reason,
            start_ts=start_ts,
            end_ts=end_ts,
            raw_hex=raw_hex,
            channel=channel,
            extra=extra,
        )

        try:
            fields = self._current_protocol.decode(pf)
        except Exception as exc:
            self.field_header.setText(f"字段解析失败：{exc}")
            self.field_table.setRowCount(0)
            return
        if fields is None:
            fields = []
        if not isinstance(fields, list):
            self.field_header.setText("字段解析失败：decode 返回值不是列表")
            self.field_table.setRowCount(0)
            return

        prefix = f"[{channel}] " if channel else ""
        self.field_header.setText(
            f"{prefix}{group_name} | {'完整' if complete else '不完整'}"
            + (f" | 原因: {reason}" if not complete and reason else "")
        )

        self.field_table.setRowCount(len(fields))
        prev = self._last_field_values
        prev_group = self._last_field_group
        new_map: dict[str, str] = {}

        for i, f in enumerate(fields):
            changed = (prev_group == group_name and f.key in prev and prev[f.key] != f.display)
            for c, txt in enumerate([f.name, f.raw_value, f.display, f.unit]):
                item = QTableWidgetItem(str(txt))
                if changed:
                    item.setBackground(QColor("#FFF2CC"))
                self.field_table.setItem(i, c, item)
            new_map[f.key] = f.display

        self._last_field_values = new_map
        self._last_field_group = group_name

    # ------------------------------------------------------------------ 后台任务
    def _set_busy(self, busy: bool, message: str = "") -> None:
        if busy and not self._busy:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        elif not busy and self._busy:
            QApplication.restoreOverrideCursor()
        self._busy = busy
        if message:
            self.statusBar().showMessage(message)
        else:
            self.statusBar().clearMessage()
        self._sync_buttons()

    def _start_task(self, label: str, fn: Callable[[], Any],
                    on_success: Callable[[Any], None]) -> None:
        if self._task is not None and self._task.isRunning():
            QMessageBox.information(self, "提示", "当前有任务正在执行，请稍候。")
            return
        self._close_read_db()
        self._set_busy(True, label)
        task = _BackgroundTask(fn, self)
        self._task = task
        task.succeeded.connect(lambda result: self._on_task_succeeded(task, result, on_success))
        task.failed.connect(lambda message: self._on_task_failed(task, message))
        task.finished.connect(lambda: self._on_task_finished(task))
        task.start()

    def _on_task_finished(self, task: _BackgroundTask) -> None:
        if self._task is task:
            self._task = None
        task.deleteLater()

    def _on_task_succeeded(self, task: _BackgroundTask, result: Any,
                           on_success: Callable[[Any], None]) -> None:
        self._set_busy(False)
        self._ensure_read_db()
        try:
            on_success(result)
        except Exception:
            logging.exception("task success handler failed")
            self._show_error("操作失败", traceback.format_exc())

    def _on_task_failed(self, task: _BackgroundTask, message: str) -> None:
        self._set_busy(False)
        logging.error("background task failed:\n%s", message)
        self._ensure_read_db()
        # 恢复显示（失败时旧结果仍在库中）
        try:
            bid = self.batch_combo.currentData() if self.batch_combo.count() else None
            self._refresh_batch_list(select_batch_id=bid)
        except Exception:
            pass
        self._show_error("操作失败", message)

    def _show_error(self, title: str, message: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        lines = [ln for ln in message.strip().splitlines() if ln.strip()]
        if lines and lines[0].startswith("Traceback (most recent call last)"):
            # 后台任务把完整 traceback 传回来：主文案用最后一行异常，细节放展开项
            box.setText(lines[-1][:400])
            if len(lines) > 1:
                box.setInformativeText("\n".join(lines[1:4])[:500])
        else:
            box.setText(lines[0] if lines else "未知错误")
            if len(lines) > 1:
                box.setInformativeText("\n".join(lines[1:6])[:600])
        box.setDetailedText(message)
        box.exec()

    # ------------------------------------------------------------------ 操作
    def on_import(self) -> None:
        protocol_id = self.import_proto_combo.currentData()
        protocol_cls = self._protocols_by_id.get(protocol_id) if protocol_id else None
        if protocol_cls is None:
            QMessageBox.information(self, "提示", "没有可用的协议解析器")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择日志文件", "", "Log Files (*.txt *.log *.asc);;All Files (*)"
        )
        if not path:
            return
        format_id = self.import_format_combo.currentData()
        if format_id is not None:
            format_cls = self._formats_by_id.get(format_id)
            if format_cls is None:
                QMessageBox.information(self, "提示", "所选日志格式不可用")
                return
        else:
            # 自动识别：失败时提示手动选择日志格式
            try:
                format_cls = detect_format(path, self._formats)
            except Exception as exc:
                QMessageBox.warning(
                    self, "无法自动识别日志格式",
                    f"{exc}\n\n请在「日志格式」下拉框中手动选择后重试。",
                )
                return
        source_file = Path(path).name

        def work():
            return engine.import_file(format_cls, protocol_cls, path, source_file)

        self._start_task(f"正在导入 {source_file} …（后台解析中，界面可继续操作）", work, self._on_import_succeeded)

    def _on_import_succeeded(self, result) -> None:
        batch_id, prepared = result
        self._refresh_batch_list(select_batch_id=batch_id)
        batch = db.get_batch(batch_id)
        source = batch.source_file if batch else ""
        summary = (
            f"[{source}] 导入完成\n"
            f"原始记录: {prepared.record_count}\n"
            f"协议帧: {prepared.message_count}\n"
            f"跳过行: {prepared.skipped_lines} / 总行数 {prepared.total_lines}\n"
            f"日志格式: {prepared.format_id} v{prepared.format_version}    编码: {prepared.encoding}\n"
            f"协议解析器: {prepared.protocol_id} v{prepared.protocol_version}\n"
            "提示: 如协议选错，可在“数据浏览”页改选后按所选协议重新组帧，无需重新导入。"
        )
        if prepared.warnings:
            detail = prepared.warnings[:12]
            more = len(prepared.warnings) - len(detail)
            summary += "\n\n诊断信息:\n" + "\n".join(detail) + (f"\n……另有 {more} 条" if more > 0 else "")
            QMessageBox.warning(self, "导入完成（有警告）", summary)
        elif prepared.skipped_lines:
            QMessageBox.warning(self, "导入完成（有跳过行）", summary)
        else:
            QMessageBox.information(self, "导入完成", summary)
        self._sync_buttons()

    def on_delete_current(self) -> None:
        item = self.batch_list.currentItem()
        if item is None:
            QMessageBox.information(self, "提示", "请先选择要删除的导入记录")
            return
        batch_id = item.data(Qt.ItemDataRole.UserRole)
        batch = db.get_batch(batch_id)
        label = f"#{batch_id} [{batch.import_time}] {batch.source_file}" if batch else f"#{batch_id}"
        ret = QMessageBox.question(
            self, "确认删除",
            f"确定删除导入记录 {label} 吗？\n\n该批次的原始记录与协议帧结果都会被删除，且无法恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._close_read_db()
        try:
            db.delete_batch(batch_id)
        except Exception as exc:
            logging.exception("delete batch failed")
            self._ensure_read_db()
            self._show_error("删除失败", f"{type(exc).__name__}: {exc}")
            return
        self._ensure_read_db()
        self._refresh_batch_list()
        self.data_changed.emit(batch_id)
        self.statusBar().showMessage(f"已删除批次 #{batch_id}")

    def on_reparse(self) -> None:
        batch_id = self.batch_combo.currentData()
        if batch_id is None:
            QMessageBox.information(self, "提示", "请先选择批次")
            return
        protocol_id = self.proto_combo.currentData()
        cls = self._protocols_by_id.get(protocol_id) if protocol_id else None
        if cls is None:
            QMessageBox.information(self, "提示", "请选择可用的协议解析器")
            return
        batch_id = int(batch_id)

        def work():
            return engine.reparse_batch(batch_id, cls)

        self._start_task(
            f"正在用 {cls.name} 重新组帧批次 #{batch_id} …",
            work,
            lambda prepared: self._on_reparse_succeeded(batch_id, cls, prepared),
        )

    def _on_reparse_succeeded(self, batch_id: int, cls, prepared: engine.PreparedBatch) -> None:
        self._refresh_batch_list(select_batch_id=batch_id)
        self.data_changed.emit(batch_id)
        summary = (
            f"批次 #{batch_id} 协议重新组帧完成\n"
            f"协议: {cls.name} v{prepared.protocol_version} ({prepared.protocol_id})\n"
            f"原始记录: {prepared.record_count}\n协议帧: {prepared.message_count}\n"
            f"日志格式: {prepared.format_id} v{prepared.format_version}（原始记录保持不变）"
        )
        if prepared.warnings:
            summary += "\n\n诊断信息:\n" + "\n".join(prepared.warnings[:12])
            QMessageBox.warning(self, "重新组帧完成（有警告）", summary)
        else:
            QMessageBox.information(self, "重新组帧完成", summary)

    def on_open_waveform(self) -> None:
        batch_id = self.batch_combo.currentData()
        if batch_id is None:
            QMessageBox.information(self, "提示", "请先选择批次")
            return
        channel = self.channel_combo.currentData() if self.channel_combo.count() > 0 else None
        channel = channel or None
        win = WaveformWindow(
            self, self._protocols_by_id,
            initial_batch_id=int(batch_id), initial_channel=channel,
        )
        self.data_changed.connect(win.on_data_changed)
        self._wave_windows = [w for w in self._wave_windows if w.isVisible()]
        self._wave_windows.append(win)
        win.show()
        win.raise_()
        win.activateWindow()


def main() -> int:
    log_path = Path(db.DB_PATH).with_name("any_protocol.log")
    try:
        logging.basicConfig(
            filename=str(log_path), level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8",
        )
    except Exception:
        pass
    db.init_db()
    app = QApplication(sys.argv)
    app.setApplicationName("any_protocol")
    app.setOrganizationName("any_protocol")
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
