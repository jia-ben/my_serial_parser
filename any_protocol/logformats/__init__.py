"""日志格式适配器发现、自动识别与编码读取。"""
from __future__ import annotations

import importlib
import inspect
import pkgutil
from pathlib import Path
from typing import List, Optional, Tuple, Type

from .base import LogFormat, LogFormatDefinitionError


def discover_formats() -> Tuple[List[Type[LogFormat]], List[str]]:
    """扫描 logformats 包，返回 (可用格式类, 错误信息列表)。

    与协议发现一样做错误隔离：某个格式定义/导入失败只记录错误，不影响其它格式。
    """
    formats: List[Type[LogFormat]] = []
    errors: List[str] = []
    seen_ids: dict[str, str] = {}
    package = importlib.import_module(__name__)
    for _, module_name, _ in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m[1]):
        if module_name in ("base", "__init__") or module_name.startswith("_"):
            continue
        full_name = f"{__name__}.{module_name}"
        try:
            module = importlib.import_module(full_name)
        except Exception as exc:
            errors.append(f"加载日志格式模块 {full_name} 失败：{type(exc).__name__}: {exc}")
            continue
        for attr in sorted(dir(module)):
            obj = getattr(module, attr)
            if not inspect.isclass(obj) or obj is LogFormat or not issubclass(obj, LogFormat):
                continue
            if obj.__module__ != module.__name__ or inspect.isabstract(obj):
                continue
            try:
                obj().validate_definition()
            except Exception as exc:
                errors.append(f"日志格式 {full_name}.{attr} 定义无效：{exc}")
                continue
            fid = getattr(obj, "format_id", "")
            if not fid or fid == "base":
                errors.append(f"日志格式 {full_name}.{attr} 缺少唯一 format_id")
                continue
            if fid in seen_ids:
                errors.append(f"日志格式 id 重复：{fid}（{seen_ids[fid]} 与 {full_name}.{attr}）")
                continue
            seen_ids[fid] = f"{full_name}.{attr}"
            formats.append(obj)
    formats.sort(key=lambda cls: (getattr(cls, "name", cls.__name__), cls.format_id))
    return formats, errors


def detect_format_text(text: str, formats: Optional[List[Type[LogFormat]]] = None):
    """根据文本前 50 行嗅探格式；识别不到返回 None。"""
    if formats is None:
        formats = discover_formats()[0]
    head = text.splitlines()[:50]
    for cls in formats:
        try:
            if cls.sniff(head):
                return cls
        except Exception:
            continue
    return None


def detect_format(path: Path | str, formats: Optional[List[Type[LogFormat]]] = None):
    """读取文件并自动识别日志格式；识别不到抛 ValueError。"""
    if formats is None:
        formats = discover_formats()[0]
    text, _encoding = LogFormat.read_source(path)
    cls = detect_format_text(text, formats)
    if cls is None:
        raise ValueError(
            f"无法识别日志格式：{Path(path).name}。请手动选择日志格式后再导入。"
        )
    return cls
