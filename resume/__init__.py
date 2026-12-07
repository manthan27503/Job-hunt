"""Resume matching and tailoring, grounded in a verified fact bank."""

from resume.bank import Bullet, FactBank
from resume.picker import Recommendation, classify, pick
from resume.tailor import InventionError, ResumeBuildError, TailoredResume, tailor, write

__all__ = [
    "FactBank", "Bullet", "pick", "classify", "Recommendation",
    "tailor", "write", "TailoredResume", "InventionError", "ResumeBuildError",
]
