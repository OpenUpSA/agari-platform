"""FASTA parsing and per-isolate sequence extraction.

Parsing is Biopython's ``SimpleFastaParser`` — the fast path under ``SeqIO``.
It is fed a file handle, so a FASTA file is read once, front to back, however
many isolates point into it, and only the record being looked at is held in
memory.

Header matching is copied from the legacy loop, including its fallbacks: an
isolate's ``fasta_header_name`` matches a record when it equals the record id
(the first word of the header line), the full header line, or the start of the
header line followed by a space or a tab. When several records match, the first
one in the file wins, as it did when the legacy loop broke out early.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import TextIO

from Bio.SeqIO.FastaIO import SimpleFastaParser

__all__ = ["FastaRecord", "find_record", "iter_records", "match_keys"]


@dataclass(frozen=True)
class FastaRecord:
    """One FASTA entry: ``id`` is the first token of the header line."""

    id: str
    description: str
    sequence: str

    def render(self) -> str:
        """The record as it is stored back into the bucket."""
        return f">{self.description}\n{self.sequence}"


def iter_records(handle: TextIO) -> Iterator[FastaRecord]:
    """Stream the records of an open FASTA text handle.

    Whitespace inside a sequence is dropped. Text before the first header is
    skipped, as ``SeqIO`` skipped it.
    """
    for title, sequence in SimpleFastaParser(handle):
        description = title.strip()
        words = description.split()
        yield FastaRecord(
            id=words[0] if words else description,
            description=description,
            sequence="".join(sequence.split()),
        )


def match_keys(record: FastaRecord) -> set[str]:
    """Every ``fasta_header_name`` that selects ``record``.

    The id, the whole header line, and each prefix of the header line that is
    followed by a space or a tab. Looking a header up in this set is the legacy
    test turned around, so one pass serves any number of isolates.
    """
    description = record.description
    keys = {record.id, description}
    for position, char in enumerate(description):
        if char in " \t":
            keys.add(description[:position])
    return keys


def find_record(records: Iterable[FastaRecord], header: str) -> FastaRecord | None:
    """The first record ``header`` selects, legacy-style."""
    for record in records:
        if header in match_keys(record):
            return record
    return None
