from dataclasses import dataclass, field


@dataclass
class Note:
    key: str
    title: str
    body: str = ""
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)  # keys of other notes
