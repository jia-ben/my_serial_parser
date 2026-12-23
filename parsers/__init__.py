import importlib
import pkgutil
from typing import List, Type
from parsers.base import BaseProtocol

def discover_protocols() -> List[Type[BaseProtocol]]:
    protocols = []
    package = __import__("parsers")
    for _, module_name, _ in pkgutil.iter_modules(package.__path__):
        if module_name in ("base", "__init__"):
            continue
        module = importlib.import_module(f"parsers.{module_name}")
        for attr in dir(module):
            obj = getattr(module, attr)
            if isinstance(obj, type) and issubclass(obj, BaseProtocol) and obj is not BaseProtocol:
                protocols.append(obj)
    return protocols