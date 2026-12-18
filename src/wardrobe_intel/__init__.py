"""Wardrobe Intelligence: evidence-backed garment profiles and a queryable wardrobe.

Garments are photographed once, analysed by a multimodal model into a strict,
reviewable profile (objective attributes, care and temperature rules, and
neutral aesthetic coordinates), approved by a person, and stored in a
PostgreSQL schema that can be searched. Development runs on an embedded PGlite
database; production attaches to a Wardrowbe instance.
"""

__version__ = "0.3.0"

__all__ = ["__version__"]
