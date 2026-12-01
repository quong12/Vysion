from dataclasses import dataclass
from enum import Enum


class MemoryType(str, Enum):
    """Origine intellectuelle d'une information."""

    DECLARATION = "declaration"
    DOCUMENT = "document"
    OBSERVATION = "observation"
    HYPOTHESIS = "hypothesis"
    LEGACY = "legacy"


class MemoryStatus(str, Enum):
    """État de vérification d'une information."""

    UNVERIFIED = "unverified"
    SUPPORTED = "supported"
    DISPUTED = "disputed"


@dataclass
class MemoryRecord:
    """Représentation structurée d'un souvenir."""

    content: str
    source: str
    memory_type: MemoryType
    status: MemoryStatus = MemoryStatus.UNVERIFIED
    event_date: str | None = None
    privacy: str = "private"


class RelationType(str, Enum):
    """Types de relations entre deux souvenirs."""

    RELATED = "related"
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    EVOLUTION = "evolution"
    POSSIBLE_CAUSE = "possible_cause"
