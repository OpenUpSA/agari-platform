"""FASTA parsing and per-isolate sequence extraction.

Replaces ``check_for_sequence_data`` / ``save_sequence_data`` and the BioPython
``SeqIO`` loop they used. BioPython was pulled in for exactly two things: reading
records out of a FASTA file, and splitting a header into an id and a description.
Both are a dozen lines of standard library code, and doing it here removes a
heavy dependency (and the Biopython version pin that came with it).

Header matching is copied from the legacy loop, including its fallbacks:
``record.id == header``, the full description, or a description that starts with
the header followed by a space or a tab.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

__all__ = ["FastaError", "FastaRecord", "extract_sequence", "find_record", "parse_fasta", "render"]


class FastaError(ValueError):
    """The file is not valid FASTA (or the record is missing/empty)."""


@dataclass(frozen=True)
class FastaRecord:
    """One FASTA entry: ``id`` is the first token of the header line."""

    id: str
    description: str
    sequence: str

    def render(self) -> str:
        """The record as it is stored back into the bucket."""
        return f">{self.description}\n{self.sequence}"


def parse_fasta(content: str) -> list[FastaRecord]:
    """Parse FASTA text. Whitespace inside a sequence is ignored."""
    records: list[FastaRecord] = []
    header: str | None = None
    chunks: list[str] = []

    def flush() -> None:
        if header is None:
            return
        sequence = "".join(chunks)
        records.append(
            FastaRecord(
                id=header.split()[0] if header.split() else header,
                description=header,
                sequence=sequence,
            )
        )

    for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith(">"):
            flush()
            header = line[1:].strip()
            chunks = []
        elif line.strip():
            if header is None:
                raise FastaError("Invalid FASTA format: sequence data before the first header")
            chunks.append("".join(line.split()))
    flush()

    if not records:
        raise FastaError("Invalid FASTA format: no sequence records found")
    return records


def find_record(content: str, header: str) -> FastaRecord | None:
    """Find the record whose header matches ``header``, legacy-style."""
    for record in parse_fasta(content):
        if (
            record.id == header
            or record.description == header
            or record.description.startswith(header + " ")
            or record.description.startswith(header + "\t")
        ):
            return record
    return None


def extract_sequence(
    content: str, header: str, *, isolate_id: str = "", file_name: str = ""
) -> str:
    """Return the FASTA text for one record, or raise :class:`FastaError`."""
    record = find_record(content, header)
    if record is None:
        where = f" in {file_name}" if file_name else ""
        raise FastaError(f"Header '{header}' not found{where} for isolate '{isolate_id}'")
    if not record.sequence:
        raise FastaError(f"Empty sequence found for header: {header}")
    return record.render()


def render(record: FastaRecord) -> str:
    return record.render()
