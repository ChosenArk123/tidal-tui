"""Responsive library and queue tables."""
from rich.text import Text
from textual.geometry import Size
from textual.widgets import DataTable


def clock(seconds):
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


class TrackTable(DataTable):
    def __init__(self, *, id, queue=False):
        super().__init__(id=id, cursor_type="row", zebra_stripes=not queue, show_header=not queue)
        self.queue = queue
        self.items = []
        self.playing = None
        self._last_width = 0
        self.accent_color = "#58efd0"
        self.accent2_color = "#b5a3ff"
        self.soft_color = "#8a9dbb"
        self.album_color = "#a2b3cd"
        self.favorite_ids: set[str] = set()

    def set_palette(self, palette, *, fast: bool = False):
        changed = (palette.accent != self.accent_color) or (palette.accent2 != self.accent2_color)
        self.accent_color = palette.accent
        self.accent2_color = palette.accent2
        self.soft_color = palette.soft
        self.album_color = palette.album_fg
        if not changed or not self.items:
            return
        if self.playing is not None and 0 <= self.playing < self.row_count and "#" in self.columns:
            self.update_cell(str(self.playing), "#", self._marker(self.playing))
        if not fast and self.favorite_ids and self.row_count <= 250:
            kind = self.items[0].kind
            col_key = kind.title()
            if col_key in self.columns:
                for i, item in enumerate(self.items):
                    if item.kind == "track" and item.id in self.favorite_ids:
                        self.update_cell(str(i), col_key, self._title_cell(item))

    def _title_cell(self, item):
        title = Text(item.title, no_wrap=True, overflow="ellipsis")
        if item.kind == "track" and item.id in self.favorite_ids:
            title.append(" ♥", style=f"bold {self.accent2_color}")
        if self.queue and item.artist:
            title.append("\n" + item.artist, style="dim")
        return title

    def set_favorites(self, favorite_ids: set[str]):
        new_favs = set(favorite_ids)
        changed = self.favorite_ids ^ new_favs
        self.favorite_ids = new_favs
        if not changed or not self.items:
            return
        kind = self.items[0].kind
        col_key = kind.title()
        if col_key not in self.columns:
            return
        for i, item in enumerate(self.items):
            if item.kind == "track" and item.id in changed and 0 <= i < self.row_count:
                self.update_cell(str(i), col_key, self._title_cell(item))

    def _widths(self):
        """Reserve a scrollbar cell, then give the title any spare width."""
        width = self.size.width or 60
        kind = self.items[0].kind if self.items else "track"
        number = max(2, len(str(len(self.items))))
        widths = {"#": number, kind.title(): 0}
        artist = not self.queue and kind in ("album", "track") and width >= 39
        album = not self.queue and kind == "track" and width >= 66
        if artist:
            widths["Artist"] = 0
        if album:
            widths["Album"] = 0
        if not self.queue and kind == "track" and width >= 29:
            widths["Time"] = 5
        available = width - 1 - 2 * self.cell_padding * len(widths) - sum(widths.values())
        if artist:
            widths["Artist"] = int(available * (0.31 if album else 0.46))
        if album:
            widths["Album"] = int(available * 0.32)
        widths[kind.title()] = max(1, available - widths.get("Artist", 0) - widths.get("Album", 0))
        return widths

    def on_resize(self, event):
        if not event.size.width or self._last_width == event.size.width:
            return
        self._last_width = event.size.width
        widths = self._widths()
        if list(self.columns) != list(widths):
            self.populate(self.items, self.playing, self.cursor_row)
        else:
            # The set of columns hasn't changed. No need to rebuild thousands
            # of rows on every single terminal resize.
            for column in self.ordered_columns:
                column.width = widths[column.key.value]
            self.virtual_size = Size(event.size.width - 1, self.virtual_size.height)

    def _marker(self, row):
        return (
            Text("▶", style=f"bold {self.accent_color}")
            if row == self.playing
            else Text(str(row + 1), style="dim")
        )

    def mark(self, row):
        old = self.playing
        if row != old:
            self.playing = row
            for index in (old, row):
                if index is not None and 0 <= index < self.row_count:
                    self.update_cell(str(index), "#", self._marker(index))

    def populate(self, items, playing=None, cursor=0):
        self.items = items
        self.playing = playing
        self.clear(columns=True)
        widths = self._widths()
        for name, width in widths.items():
            self.add_column(name, key=name, width=width)
        for i, item in enumerate(items):
            title = self._title_cell(item)
            cells = [self._marker(i), title]
            if "Artist" in widths and item.kind != "artist":
                cells.append(Text(item.artist, no_wrap=True, overflow="ellipsis"))
            if "Album" in widths and item.kind != "album":
                cells.append(Text(item.album, no_wrap=True, overflow="ellipsis", style="dim"))
            if "Time" in widths:
                cells.append(Text(clock(item.duration), justify="right"))
            self.add_row(*cells, key=str(i), height=2 if self.queue else 1)
        if items:
            self.move_cursor(row=max(0, min(cursor, len(items) - 1)), animate=False)
