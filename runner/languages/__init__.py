"""Реестр языковых адаптеров песочницы.

Добавление языка = новый модуль-адаптер + строка в ADAPTERS ниже;
оркестратор (execute.py) и HTTP-сервис (runner_service.py) менять не нужно.
"""

from .cpp import CppAdapter
from .csharp import CSharpAdapter
from .java import JavaAdapter
from .javascript import JavaScriptAdapter
from .python import PythonAdapter
from .rust import RustAdapter

ADAPTERS = {
    adapter.name: adapter
    for adapter in (
        PythonAdapter(),
        JavaScriptAdapter(),
        JavaAdapter(),
        CSharpAdapter(),
        CppAdapter(),
        RustAdapter(),
    )
}

SUPPORTED = frozenset(ADAPTERS)


def get_adapter(language):
    """Возвращает адаптер языка; KeyError означает неподдерживаемый язык."""
    return ADAPTERS[language]
