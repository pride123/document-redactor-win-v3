from dataclasses import dataclass
from math import ceil, floor


@dataclass(frozen=True)
class Box:
    """Rectangle in the displayed page orientation, with coordinates in [0, 1]."""

    left: float
    top: float
    right: float
    bottom: float

    @classmethod
    def from_pixels(cls, rect, size, padding=0):
        left, top, right, bottom = rect
        width, height = size
        return cls(
            max(0, min(1, (left - padding) / width)),
            max(0, min(1, (top - padding) / height)),
            max(0, min(1, (right + padding) / width)),
            max(0, min(1, (bottom + padding) / height)),
        )

    def pixels(self, size):
        width, height = size
        return (
            floor(self.left * width), floor(self.top * height),
            ceil(self.right * width), ceil(self.bottom * height),
        )

    @property
    def area(self):
        return max(0, self.right - self.left) * max(0, self.bottom - self.top)

    def contains(self, x, y):
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def overlap(self, other):
        intersection = Box(
            max(self.left, other.left), max(self.top, other.top),
            min(self.right, other.right), min(self.bottom, other.bottom),
        )
        return intersection.area / min(self.area, other.area) if self.area and other.area else 0

    def union(self, other):
        return Box(
            min(self.left, other.left), min(self.top, other.top),
            max(self.right, other.right), max(self.bottom, other.bottom),
        )

    def undo_quarter_turn(self, ccw):
        x1, y1, x2, y2 = self.left, self.top, self.right, self.bottom
        return {
            0: self,
            1: Box(1 - y2, x1, 1 - y1, x2),
            2: Box(1 - x2, 1 - y2, 1 - x1, 1 - y1),
            3: Box(y1, 1 - x2, y2, 1 - x1),
        }[ccw]
