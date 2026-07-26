from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolResult:
    name: str
    filters: dict[str, Any]
    data: Any
    sources: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class JarvisResponse:
    answer: str
    sources: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)