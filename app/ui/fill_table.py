"""A table whose columns always fill its width.

Every column has a *base* width: the saved width, or the width the user
gave it by hand. When the bases need less than the viewport, the extra
width goes to the stretch columns (Name and Status: 40 % / 60 % by
default); every other column stays at its base. When the bases need more
(a scaled Windows screen), the columns shrink to fit, each
in proportion to what it has above its floor (its title's width, or a floor
set with `set_column_floor`); only when even the floors do not fit does the
table scroll sideways. Shrinking never changes the bases.

Resizing a column by hand:
- a non-stretch column: its new width becomes its base; the stretch
  columns take what is left (while the columns are shrunk to fit, the
  dragged column keeps the dragged width and the others give way);
- a stretch column while there is extra width: it keeps exactly the width
  it was dragged to and the other stretch column takes the difference (the
  split of the extra width follows the drag); dragged below its base, the
  new width becomes its base and the other stretch column takes all the
  extra; dragged past all the extra, the new width becomes its base and
  the table scrolls.

The bases and the split are what the window saves, so a restart at another
window size still fills the table without scrolling it needlessly.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QTableView

MIN_COLUMN = 40
DEFAULT_SHARE = 0.4     # of the extra width for the first stretch column


class FillTableView(QTableView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._bases: list[int] = []
        self._stretch: tuple[int, int] | None = None
        self._share = DEFAULT_SHARE
        self._fitting = 0       # a depth: a fit inside a fit keeps the guard on
        self._width = -1        # the viewport width the pins were made at
        self._floors: dict[int, int] = {}
        self._pinned: set[int] = set()     # dragged while shrunk: not shrunk again
        self.horizontalHeader().sectionResized.connect(self._section_resized)

    # ---- set up and saved state ------------------------------------------

    def set_stretch_columns(self, first: int, second: int) -> None:
        """Logical columns that take the extra width (`first` gets the
        share, `second` the rest)."""
        self._stretch = (first, second)
        self.fit()

    def set_base_widths(self, widths: list[int], share: float | None = None) -> None:
        self._bases = [max(MIN_COLUMN, int(w)) for w in widths]
        if share is not None and 0.0 <= share <= 1.0:
            self._share = float(share)
        self.fit()

    def set_column_floor(self, logical: int, width: int) -> None:
        """The narrowest `logical` is shrunk to (its widest text)."""
        self._floors[logical] = int(width)
        self.fit()

    def base_widths(self) -> list[int]:
        self._sync_bases()
        return list(self._bases)

    def share(self) -> float:
        return self._share

    # ---- fitting ---------------------------------------------------------

    def viewportEvent(self, event) -> bool:  # noqa: N802 - Qt API
        result = super().viewportEvent(event)
        if event.type() == QEvent.Resize:
            if self.viewport().width() != self._width:     # not on a height change
                self._width = self.viewport().width()
                self._pinned.clear()
            self.fit()
        return result

    def _sync_bases(self) -> None:
        n = self.horizontalHeader().count()
        if len(self._bases) != n:
            self._bases = [max(MIN_COLUMN, self.columnWidth(i)) for i in range(n)]

    def _shown(self) -> list[int]:
        header = self.horizontalHeader()
        return [i for i in range(header.count()) if not header.isSectionHidden(i)]

    def _extra(self) -> int:
        return self.viewport().width() - sum(self._bases[i] for i in self._shown())

    def _floor(self, i: int) -> int:
        title = self.horizontalHeader().sectionSizeHint(i)
        return min(self._bases[i], max(MIN_COLUMN, title, self._floors.get(i, 0)))

    def _shrunk(self, widths: list[int], short: int) -> list[int]:
        """Take `short` px off the shown, unpinned columns, each in proportion
        to its width above its floor; all at their floors when that is not enough."""
        give = {i: widths[i] - self._floor(i) for i in self._shown() if i not in self._pinned}
        give = {i: room for i, room in give.items() if room > 0}
        total = sum(give.values())
        if short >= total:
            cuts = dict(give)
        else:       # whole pixels in proportion; the leftover pixels go to the largest remainders
            cuts = {i: short * room // total for i, room in give.items()}
            left = short - sum(cuts.values())
            for i in sorted(give, key=lambda i: -(short * give[i] % total))[:left]:
                cuts[i] += 1
        for i, cut in cuts.items():
            widths[i] -= cut
        return widths

    def _targets(self) -> list[int]:
        widths = list(self._bases)
        extra = self._extra()
        if extra < 0:
            return self._shrunk(widths, -extra)
        if self._stretch is None or extra == 0:
            return widths
        first, second = self._stretch
        hidden = self.horizontalHeader().isSectionHidden
        if hidden(first) and hidden(second):
            return widths
        if hidden(second):
            widths[first] += extra
        elif hidden(first):
            widths[second] += extra
        else:
            to_first = int(round(extra * self._share))
            widths[first] += to_first
            widths[second] += extra - to_first   # the right edge is exact
        return widths

    def fit(self) -> None:
        self._sync_bases()
        if not self._bases:
            return
        header = self.horizontalHeader()
        self._fitting += 1
        try:
            for i, w in enumerate(self._targets()):
                if header.sectionSize(i) != w:
                    header.resizeSection(i, w)
        finally:
            self._fitting -= 1

    def _section_resized(self, logical: int, old: int, new: int) -> None:
        if self._fitting:
            return
        self._sync_bases()
        if logical >= len(self._bases):
            return
        extra = self._extra()
        if self._stretch is None or logical not in self._stretch or extra <= 0:
            self._bases[logical] = max(MIN_COLUMN, new)
            if self._extra() < 0:
                self._pinned.add(logical)
        else:
            first, second = self._stretch
            mine = self._share if logical == first else 1.0 - self._share
            base = self._bases[logical]
            if new < base:
                self._bases[logical] = max(MIN_COLUMN, new)
                mine = 0.0
            elif new - base > extra:
                self._bases[logical] = new
                mine = 1.0
            else:
                mine = (new - base) / extra
            self._share = mine if logical == first else 1.0 - mine
        self.fit()
