from __future__ import annotations

from typing import TypeAlias

Primitive: TypeAlias = str | int | float | bool | None

try:
    # Python 3.12+: retain the recursive alias as a single named type when
    # annotations are resolved, instead of expanding nested ForwardRefs.
    from typing import TypeAliasType
except ImportError:  # Python 3.11
    JsonValue: TypeAlias = Primitive | list["JsonValue"] | dict[str, "JsonValue"]
else:
    JsonValue = TypeAliasType("JsonValue", Primitive | list["JsonValue"] | dict[str, "JsonValue"])
