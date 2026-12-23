import sys
from pathlib import Path

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableView, QFileDialog, QMessageBox, QMenu, QComboBox,
    QLabel, QTabWidget, QListWidget, QListWidgetItem, QSplitter,
    QTableWidget, QTableWidgetItem, QHeaderView
)
from PyQt6.QtSql import QSqlDatabase, QSqlQuery, QSqlQueryModel
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from db import (
    DB_PATH, init_db, add_batch,
    replace_file_frames_only, replace_batch_protocol_frames,
    load_batch_frames, list_batches, delete_batch
)
from models import ProtocolFrame
from parsers import discover_protocols

COLUMN_LABELS_RAW = {
    "timestamp": "时间戳",
    "seq": "序号",
    "direction": "方向",
    "can_id": "ID",
    "frame_fmt": "帧格式",
    "frame_type": "帧类型",
    "length": "长度",
    "data": "原始字节",
}

COLUMN_LABELS_PROTO = {
    "group_name": "组名",
    "base_id": "基址ID",
    "start_ts": "起始时间",
    "end_ts": "结束时间",
    "complete": "完整",
    "reason": "断帧原因",
    "frame_count": "帧数",
    "raw_hex": "拼接字节",
}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CAN 帧解析查看器")
        self.resize(1400, 800)

        self._batches = []
        self._protocol_classes = discover_protocols()
        self._current_protocol = None
        self._last_field_values = {}

        self._init_ui()
        self._init_db()
        self._refresh_batch_list()
        self._init_protocol_combo()

    # ---------- UI ----------

    def _init_ui(self):
        central = QWidget()
        layout = QVBoxLayout(central)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_manage_page(), "数据管理")
        self.tabs.addTab(self._build_browse_page(), "数据浏览")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        layout.addWidget(self.tabs)
        self.setCentralWidget(central)

    def _build_manage_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        self.btn_import = QPushButton("导入日志")
        self.btn_delete = QPushButton("删除选中记录")
        self.btn_import.clicked.connect(self.on_import)
        self.btn_delete.clicked.connect(self.on_delete_current)
        bar.addWidget(self.btn_import)
        bar.addWidget(self.btn_delete)
        bar.addStretch()

        self.batch_list = QListWidget()
        layout.addLayout(bar)
        layout.addWidget(QLabel("导入记录（按导入时间倒序）："))
        layout.addWidget(self.batch_list)
        return page

    def _build_browse_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("选择数据源:"))
        self.batch_combo = QComboBox()
        self.batch_combo.setMinimumWidth(360)
        self.batch_combo.currentIndexChanged.connect(lambda _: self._load_tables())
        bar.addWidget(self.batch_combo)

        bar.addWidget(QLabel("协议解析器:"))
        self.proto_combo = QComboBox()
        self.proto_combo.setMinimumWidth(240)
        self.proto_combo.currentIndexChanged.connect(self._on_protocol_changed)
        bar.addWidget(self.proto_combo)

        self.btn_reassemble = QPushButton("按当前协议重组")
        self.btn_reassemble.clicked.connect(self.on_reassemble_current)
        bar.addWidget(self.btn_reassemble)
        bar.addStretch()

        self.browse_tabs = QTabWidget()

        # 原始 CAN 帧
        self.raw_table = QTableView()
        self.raw_model = QSqlQueryModel()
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
        self.proto_model = QSqlQueryModel()
        self.proto_table.setModel(self.proto_model)
        self.proto_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.proto_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self._setup_header_menu(self.proto_table)
        left_layout.addWidget(self.proto_table)

        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(6, 0, 0, 0)

        self.field_header = QLabel("字段解析：请选择左侧协议帧")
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

        self.proto_table.selectionModel().currentRowChanged.connect(
            self._on_proto_row_selected
        )

        layout.addLayout(bar)
        layout.addWidget(self.browse_tabs)
        return page

    def _setup_header_menu(self, table: QTableView):
        header = table.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda pos, t=table: self._show_header_menu(t, pos)
        )

    def _show_header_menu(self, table: QTableView, pos):
        model = table.model()
        if model is None:
            return
        menu = QMenu(self)
        for col in range(model.columnCount()):
            name = model.headerData(col, Qt.Orientation.Horizontal)
            action = menu.addAction(str(name))
            action.setCheckable(True)
            action.setChecked(not table.isColumnHidden(col))
            action.toggled.connect(
                lambda checked, c=col, t=table: t.setColumnHidden(c, not checked)
            )
        menu.exec(table.horizontalHeader().mapToGlobal(pos))

    # ---------- DB ----------

    def _init_db(self):
        init_db()
        self.db = QSqlDatabase.addDatabase("QSQLITE")
        self.db.setDatabaseName(DB_PATH)
        self.db.setConnectOptions("QSQLITE_BUSY_TIMEOUT=30000")
        if not self.db.open():
            QMessageBox.critical(self, "数据库错误", self.db.lastError().text())
            return
        QSqlQuery(self.db).exec("PRAGMA busy_timeout=30000")

    def _close_read_db(self):
        self.raw_model.clear()
        self.proto_model.clear()
        self.field_table.setRowCount(0)
        if self.db.isOpen():
            self.db.close()

    def _ensure_read_db(self):
        if not self.db.isOpen():
            self.db.open()

    # ---------- 协议插件 ----------

    def _init_protocol_combo(self):
        self.proto_combo.blockSignals(True)
        self.proto_combo.clear()
        for cls in self._protocol_classes:
            self.proto_combo.addItem(getattr(cls, "name", cls.__name__), cls)
        if self.proto_combo.count() > 0:
            self.proto_combo.setCurrentIndex(0)
        self.proto_combo.blockSignals(False)
        self._on_protocol_changed(0)

    def _on_protocol_changed(self, _index):
        cls = self.proto_combo.currentData()
        if cls is None:
            self._current_protocol = None
            self._last_field_values = {}
            return
        self._current_protocol = cls()
        self._last_field_values = {}

    # ---------- 批次列表 ----------

    def _refresh_batch_list(self, select_batch_id: int = None):
        self._batches = list_batches()

        self.batch_list.clear()
        for bid, t, fn in self._batches:
            item = QListWidgetItem(f"[{t}] {fn}")
            item.setData(Qt.ItemDataRole.UserRole, bid)
            self.batch_list.addItem(item)

        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        for bid, t, fn in self._batches:
            self.batch_combo.addItem(f"[{t}] {fn}", bid)
        if select_batch_id is not None:
            idx = self.batch_combo.findData(select_batch_id)
            if idx >= 0:
                self.batch_combo.setCurrentIndex(idx)
        elif self.batch_combo.count() > 0:
            self.batch_combo.setCurrentIndex(0)
        self.batch_combo.blockSignals(False)

    def _on_tab_changed(self, index):
        if self.tabs.tabText(index) == "数据管理":
            self._close_read_db()
        else:
            self._refresh_batch_list()
            self._ensure_read_db()
            self._load_tables()

    # ---------- 表格加载 ----------

    def _load_tables(self):
        if not self.db.isOpen():
            return
        batch_id = self.batch_combo.currentData()
        self.raw_table.setUpdatesEnabled(False)
        self.proto_table.setUpdatesEnabled(False)
        try:
            if batch_id is None:
                self.raw_model.clear()
                self.proto_model.clear()
                self.field_table.setRowCount(0)
                self.field_header.setText("字段解析：请选择左侧协议帧")
                return

            q1 = QSqlQuery(self.db)
            q1.prepare(
                "SELECT timestamp, seq, direction, can_id, frame_fmt, frame_type, length, data "
                "FROM frames WHERE batch_id = ? ORDER BY seq"
            )
            q1.addBindValue(batch_id)
            q1.exec()
            self.raw_model.setQuery(q1)
            self._apply_headers(self.raw_model, COLUMN_LABELS_RAW)

            q2 = QSqlQuery(self.db)
            q2.prepare(
                "SELECT group_name, base_id, start_ts, end_ts, complete, reason, frame_count, raw_hex "
                "FROM protocol_frames WHERE batch_id = ? ORDER BY start_ts"
            )
            q2.addBindValue(batch_id)
            q2.exec()
            self.proto_model.setQuery(q2)
            self._apply_headers(self.proto_model, COLUMN_LABELS_PROTO)

            self.field_table.setRowCount(0)
            self.field_header.setText("字段解析：请选择左侧协议帧")
            self._last_field_values = {}
        finally:
            self.raw_table.setUpdatesEnabled(True)
            self.proto_table.setUpdatesEnabled(True)

    @staticmethod
    def _apply_headers(model: QSqlQueryModel, labels: dict):
        for col in range(model.columnCount()):
            name = model.headerData(col, Qt.Orientation.Horizontal)
            model.setHeaderData(col, Qt.Orientation.Horizontal, labels.get(name, name))

    def _on_proto_row_selected(self, current, previous):
        if not current.isValid() or self._current_protocol is None:
            return

        row = current.row()
        group_name = str(self.proto_model.data(self.proto_model.index(row, 0)) or "")
        base_id_text = str(self.proto_model.data(self.proto_model.index(row, 1)) or "0")
        start_ts = str(self.proto_model.data(self.proto_model.index(row, 2)) or "")
        end_ts = str(self.proto_model.data(self.proto_model.index(row, 3)) or "")
        complete = bool(int(self.proto_model.data(self.proto_model.index(row, 4)) or 0))
        reason = str(self.proto_model.data(self.proto_model.index(row, 5)) or "")
        raw_hex = str(self.proto_model.data(self.proto_model.index(row, 7)) or "")

        try:
            base_id = int(base_id_text, 16)
        except ValueError:
            base_id = 0

        pf = ProtocolFrame(
            group_name=group_name,
            base_id=base_id,
            frames=[],
            complete=complete,
            reason=reason,
            start_ts=start_ts,
            end_ts=end_ts,
            raw_hex=raw_hex,
        )

        try:
            fields = self._current_protocol.decode(pf)
        except Exception as e:
            self.field_header.setText(f"字段解析失败: {e}")
            self.field_table.setRowCount(0)
            return
        if fields is None:
            fields = []
        if not isinstance(fields, list):
            self.field_header.setText("字段解析失败: decode 返回值不是列表")
            self.field_table.setRowCount(0)
            return

        self.field_header.setText(
            f"字段解析：{group_name} | {'完整' if complete else '不完整'}"
            + (f" | 原因: {reason}" if not complete and reason else "")
        )

        self.field_table.setRowCount(len(fields))
        prev = getattr(self, "_last_field_values", {})
        new_map = {}

        for i, f in enumerate(fields):
            changed = f.name in prev and prev[f.name] != f.display

            for c, txt in enumerate([f.name, f.raw_value, f.display, f.unit]):
                item = QTableWidgetItem(str(txt))
                if changed:
                    item.setBackground(QColor("#FFF2CC"))
                self.field_table.setItem(i, c, item)

            new_map[f.name] = f.display

        self._last_field_values = new_map

    # ---------- 操作 ----------

    def on_import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 CAN 日志", "", "Log Files (*.txt *.log);;All Files (*)"
        )
        if not path:
            return
        if self._current_protocol is None:
            QMessageBox.information(self, "提示", "请先选择协议解析器")
            return

        source_file = Path(path).name
        self._close_read_db()

        batch_id = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            frames = self._current_protocol.parse_log(path)
            if frames is None:
                frames = []
            if not isinstance(frames, list):
                raise TypeError("parse_log 必须返回 list")

            batch_id = add_batch(source_file)
            replace_file_frames_only(batch_id, frames)
        except Exception as e:
            QMessageBox.critical(self, "解析失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()

        # 只有成功拿到 batch_id 才刷新
        if batch_id is None:
            QMessageBox.critical(self, "解析失败", "未能创建导入批次")
            return

        self._refresh_batch_list(select_batch_id=batch_id)
        QMessageBox.information(
            self, "完成",
            f"[{source_file}]\n已导入原始帧: {len(frames)}\n请到浏览页选择协议并执行重组"
        )

    def on_delete_current(self):
        item = self.batch_list.currentItem()
        if not item:
            QMessageBox.information(self, "提示", "请先选择要删除的导入记录")
            return
        batch_id = item.data(Qt.ItemDataRole.UserRole)
        self._close_read_db()

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            delete_batch(batch_id)
        except Exception as e:
            QMessageBox.critical(self, "删除失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()

        self._refresh_batch_list()

    def on_reassemble_current(self):
        batch_id = self.batch_combo.currentData()
        if batch_id is None:
            QMessageBox.information(self, "提示", "请先选择批次")
            return
        if self._current_protocol is None:
            QMessageBox.information(self, "提示", "请先选择协议解析器")
            return

        self._close_read_db()
        proto_frames = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            frames = load_batch_frames(batch_id) or []
            proto_frames = self._current_protocol.reassemble(frames)
            if proto_frames is None:
                proto_frames = []
            if not isinstance(proto_frames, list):
                raise TypeError("reassemble 必须返回 list")
            replace_batch_protocol_frames(batch_id, proto_frames)
        except Exception as e:
            QMessageBox.critical(self, "重组失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()

        self._ensure_read_db()
        self._load_tables()
        QMessageBox.information(self, "完成", f"重组完成，共 {len(proto_frames)} 条协议帧")


if __name__ == "__main__":
    init_db()
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())