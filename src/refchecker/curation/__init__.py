"""Dataset curator: tables extracted from papers with a checked source for every cell.

The model only points at text. Code finds the quoted string in the source,
reads the number from it and converts units. Shared by the CLI, bulk runs and
the web UI (:mod:`refchecker.curation.run`).
"""
