"""Draft generation. There is no sender in this package, by design."""

from outreach.composer import compose, signature
from outreach.drafts import draft_for, write_index

__all__ = ["compose", "signature", "draft_for", "write_index"]
