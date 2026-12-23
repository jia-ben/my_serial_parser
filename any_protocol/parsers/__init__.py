"""协议发现：explicit、容错的插件加载。

- 自动导入 parsers 包内所有非私有模块；
- 只收集本模块中定义的 BaseProtocol 子类（避免重导出导致重复）；
- 每个模块/协议单独隔离错误：某个协议坏了只记录错误、不阻止其它协议加载；
- 加载后立即做定义校验（分组/字段区间/重名等），错误协议不会出现在下拉框中；
- 结果按显示名排序，保证界面顺序稳定。
"""
from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import List, Tuple, Type

from .base import BaseProtocol


def discover_protocols() -> Tuple[List[Type[BaseProtocol]], List[str]]:
    protocols: List[Type[BaseProtocol]] = []
    errors: List[str] = []
    seen_ids: dict[str, str] = {}
    package = importlib.import_module(__name__)
    for _, module_name, _ in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m[1]):
        if module_name in ("base", "__init__") or module_name.startswith("_"):
            continue
        full_name = f"{__name__}.{module_name}"
        try:
            module = importlib.import_module(full_name)
        except Exception as exc:  # 一个坏模块不能影响其它协议
            errors.append(f"加载模块 {full_name} 失败：{type(exc).__name__}: {exc}")
            continue
        for attr in sorted(dir(module)):
            obj = getattr(module, attr)
            if not inspect.isclass(obj):
                continue
            if obj is BaseProtocol or not issubclass(obj, BaseProtocol):
                continue
            if obj.__module__ != module.__name__ or inspect.isabstract(obj):
                continue
            try:
                obj().validate_definition()
            except Exception as exc:
                errors.append(f"协议 {full_name}.{attr} 定义无效：{exc}")
                continue
            protocol_id = getattr(obj, "protocol_id", "")
            if not protocol_id or protocol_id == "base":
                errors.append(f"协议 {full_name}.{attr} 缺少唯一 protocol_id")
                continue
            if protocol_id in seen_ids:
                errors.append(
                    f"协议 id 重复：{protocol_id}（{seen_ids[protocol_id]} 与 {full_name}.{attr}）"
                )
                continue
            seen_ids[protocol_id] = f"{full_name}.{attr}"
            protocols.append(obj)
    protocols.sort(key=lambda cls: (getattr(cls, "name", cls.__name__), cls.protocol_id))
    return protocols, errors
