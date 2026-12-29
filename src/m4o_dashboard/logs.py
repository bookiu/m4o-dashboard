"""Bounded log table with stable selection, scroll pause and raw detail."""

from itertools import islice

from textual import events, on
from textual._two_way_dict import TwoWayDict
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, Static
from textual.widgets._data_table import CellKey, RowDoesNotExist, RowKey

from .components import fields, literal, stat_card
from .models import DashboardState, LogEntry
from .theme import CYAN, GREEN
from .ui import Information, TableText, VimTable, add_columns, selected_key

LEVEL_STYLES = {"warning": "yellow", "error": "red", "info": GREEN}


def _row_cells(key: str, entry: LogEntry) -> tuple[TableText, TableText, TableText]:
    level_label = literal(
        "WARN" if entry.level == "warning" else entry.level.upper(),
        LEVEL_STYLES.get(entry.level, "dim"),
    )
    return (
        TableText(entry.time, key),
        TableText(level_label.plain, key, str(level_label.style)),
        TableText(entry.message.replace("\n", " ↵ "), key),
    )


class LogTable(VimTable):
    """Pause before navigation, so arriving logs cannot move the row under the user."""

    BINDINGS = [Binding("end", "resume", show=False)]

    def on_key(self, event: events.Key) -> None:
        if event.key in {"up", "down", "k", "j", "pageup", "pagedown", "home", "g", "G"}:
            self.app.query_one(Logs).pause()

    def on_mouse_scroll_up(self) -> None:
        self.app.query_one(Logs).pause()

    def on_mouse_down(self) -> None:
        self.app.query_one(Logs).pause()

    def action_resume(self) -> None:
        panel = self.app.query_one(Logs)
        panel.set_paused(False)

    def remove_row(self, row_key: RowKey | str) -> None:
        if not hasattr(self._row_locations, "_forward"):
            super().remove_row(row_key)
            return
        if row_key not in self._row_locations:
            raise RowDoesNotExist(f"Row key {row_key!r} is not valid.")
        self._require_update_dimensions = True
        self.check_idle()
        index_to_delete = self._row_locations.get(row_key)
        assert index_to_delete is not None
        forward = self._row_locations._forward
        if index_to_delete == 0:
            shifted = {key: idx - 1 for key, idx in forward.items() if idx}
        else:
            shifted = {
                key: idx - 1 if idx > index_to_delete else idx
                for key, idx in forward.items()
                if idx != index_to_delete
            }
        self._row_locations = TwoWayDict(shifted)
        for column_key in self._data.get(row_key, ()):
            self._updated_cells.discard(CellKey(row_key, column_key))
        del self.rows[row_key]
        del self._data[row_key]
        self.cursor_coordinate = self.cursor_coordinate
        self.hover_coordinate = self.hover_coordinate
        self._update_count += 1
        self.refresh(layout=True)


class Logs(VerticalScroll):
    BINDINGS = [
        Binding("ctrl+l", "clear", show=False),
        Binding("y", "copy", show=False),
        Binding("l", "level", show=False),
    ]

    def __init__(self, state: DashboardState, **kwargs) -> None:
        self.state = state
        self.paused = False
        self.last_seen = 0
        self.rebuild = True
        self.skipped = 0
        self.displayed = {}
        self._rendered_filter = None
        self._rendered_stats: tuple[int, int, int, int] | None = None
        self._rendered_count_text: str | None = None
        self._rendered_paused_state: tuple[bool, int] | None = None
        super().__init__(**kwargs)

    def compose(self) -> ComposeResult:
        with Horizontal(classes="stat-strip"):
            for title, identifier in (
                ("缓存日志", "logs-total"),
                ("INFO", "logs-info"),
                ("WARN", "logs-warn"),
                ("ERROR", "logs-error"),
            ):
                yield stat_card(title, identifier)
        with Horizontal(classes="compact-toolbar page-panel", id="log-toolbar"):
            yield Select(
                [
                    ("DEBUG 及以上", "debug"),
                    ("INFO 及以上", "info"),
                    ("WARN 及以上", "warning"),
                    ("ERROR", "error"),
                ],
                value="info",
                allow_blank=False,
                id="log-level",
                compact=True,
            )
            yield Input(placeholder="/ 搜索日志内容", id="log-search")
            yield Checkbox("自动滚动", value=True, id="log-autoscroll")
            yield Button("暂停 (Space)", id="pause-logs", classes="panel-action")
            yield Button("清空", id="clear-logs", classes="panel-action")
        with Horizontal(id="log-layout"):
            with Vertical(id="log-list-panel", classes="page-panel"):
                yield Label("日志流", classes="panel-heading")
                yield LogTable(id="log-output", cursor_type="row")
                yield Static(id="log-count", classes="panel-hint")
            with Vertical(id="log-sidebar"):
                with VerticalScroll(id="log-detail-panel", classes="page-panel"):
                    yield Label("日志详情", classes="panel-heading")
                    yield Static(id="log-details")
                    yield Label("原始内容", classes="panel-heading")
                    yield Static(id="log-message")
                    yield Button("Enter 展开原文", id="expand-log", classes="wide-action")
                    yield Button("y 复制内容", id="copy-log", classes="wide-action")
                with Vertical(id="log-controls", classes="page-panel"):
                    yield Label("显示控制", classes="panel-heading")
                    yield Static("Space 暂停 / 恢复滚动\nCtrl+L 清空本地显示\nEnd 回到最新日志")
                    yield Static(id="log-paused-status")

    def on_mount(self) -> None:
        add_columns(self.query_one(DataTable), [("接收时间", 10), ("级别", 8), ("日志内容", None)])

    def _update_stats(self) -> None:
        counts = self.state.log_counts
        stats = (
            len(self.state.logs),
            counts["info"],
            counts["warning"],
            counts["error"],
        )
        if stats == self._rendered_stats:
            return
        previous = self._rendered_stats
        for index, (identifier, value, color) in enumerate(
            (
                ("total", stats[0], CYAN),
                ("info", stats[1], GREEN),
                ("warn", stats[2], "yellow"),
                ("error", stats[3], "red"),
            )
        ):
            if previous is None or previous[index] != value:
                self.query_one(f"#logs-{identifier}", Static).update(literal(f"{value:,}", color))
        self._rendered_stats = stats

    def render_state(self) -> None:
        if not self.is_mounted:
            return
        query = self.query_one(Input).value
        level = str(self.query_one(Select).value)
        filters = (query, level)
        if (
            self.last_seen == self.state.logs_seen
            and not self.rebuild
            and filters == self._rendered_filter
        ):
            self._update_stats()
            self.update_status()
            return
        self._update_stats()
        if self.paused and not self.rebuild:
            self.update_status()
            return
        table = self.query_one(DataTable)
        buf_len = len(self.state.logs)
        start = self.state.logs_seen - buf_len
        delta = self.state.logs_seen - self.last_seen
        can_append = (
            not self.rebuild
            and filters == self._rendered_filter
            and 0 < delta <= buf_len
            and (not self.displayed or int(next(reversed(self.displayed))) < self.last_seen)
        )
        if can_append:
            if delta == 1:
                new_entries: tuple[LogEntry, ...] | list[LogEntry] = (self.state.logs[-1],)
            else:
                new_entries = list(islice(reversed(self.state.logs), delta))
                new_entries.reverse()
            expired: list[str] = []
            for key in self.displayed:
                if int(key) < start:
                    expired.append(key)
                else:
                    break
            appended = False
            base = self.state.logs_seen - delta
            for offset, entry in enumerate(new_entries):
                if entry.matches(query, level):
                    key = str(base + offset)
                    self.displayed[key] = entry
                    table.add_row(*_row_cells(key, entry), key=key)
                    appended = True
            for key in expired:
                del self.displayed[key]
                if key in table.rows:
                    table.remove_row(key)
            if appended or expired:
                if not self.paused and table.row_count:
                    if table.cursor_row != table.row_count - 1:
                        table.move_cursor(row=table.row_count - 1, animate=False)
                    table.scroll_end(animate=False, x_axis=False)
                self.render_detail()
        else:
            entries = list(self.state.logs)
            self.skipped += max(0, delta - len(entries))
            chosen = selected_key(table) if self.paused else None
            self.displayed = {}
            table.clear()
            for index, entry in enumerate(entries):
                if entry.matches(query, level):
                    key = str(start + index)
                    self.displayed[key] = entry
                    table.add_row(*_row_cells(key, entry), key=key)
            if not self.paused and table.row_count:
                table.move_cursor(row=table.row_count - 1, animate=False)
                table.scroll_end(animate=False, x_axis=False)
            elif chosen and chosen in self.displayed:
                table.move_cursor(row=table.get_row_index(chosen), animate=False, scroll=False)
            self.render_detail()
        self.last_seen = self.state.logs_seen
        self.rebuild = False
        self._rendered_filter = filters
        self.update_status()

    def update_status(self) -> None:
        pending = max(0, self.state.logs_seen - self.last_seen)
        count_text = (
            f"显示 {len(self.displayed):,} / 缓冲 {len(self.state.logs):,}"
            f" · 保留最近 {self.state.max_logs:,} 条"
        )
        if count_text != self._rendered_count_text:
            self.query_one("#log-count", Static).update(count_text)
            self._rendered_count_text = count_text
        paused_state = (self.paused, pending if self.paused else 0)
        if paused_state != self._rendered_paused_state:
            self.query_one("#log-paused-status", Static).update(
                literal(
                    f"滚动已暂停 · 新增 {pending:,} 条" if self.paused else "自动滚动中",
                    "yellow" if self.paused else GREEN,
                )
            )
            self._rendered_paused_state = paused_state

    @on(DataTable.RowHighlighted, "#log-output")
    def render_detail(self) -> None:
        entry = self.displayed.get(selected_key(self.query_one(DataTable)))
        self.query_one("#log-details", Static).update(
            fields(
                [
                    ("级别", entry.level.upper()),
                    ("时间", entry.time),
                    ("时间来源", entry.time_source),
                ]
            )
            if entry
            else "暂无日志"
        )
        self.query_one("#log-message", Static).update(literal(entry.message if entry else "—"))

    @on(Input.Changed, "#log-search")
    @on(Select.Changed, "#log-level")
    def filters_changed(self) -> None:
        self.rebuild = True
        self.render_state()

    @on(Input.Submitted, "#log-search")
    def search_submitted(self) -> None:
        self.query_one(DataTable).focus()

    def pause(self) -> None:
        if not self.paused:
            self.set_paused(True)

    def set_paused(self, value: bool) -> None:
        self.paused = value
        self.query_one("#log-autoscroll", Checkbox).value = not value
        self.query_one("#pause-logs", Button).label = "继续 (Space)" if value else "暂停 (Space)"
        self.render_state()
        if not value:
            table = self.query_one(DataTable)
            if table.row_count and table.cursor_row != table.row_count - 1:
                table.move_cursor(row=table.row_count - 1, animate=False)
                table.scroll_end(animate=False, x_axis=False)
                self.render_detail()

    @on(Checkbox.Changed, "#log-autoscroll")
    def autoscroll_changed(self, event: Checkbox.Changed) -> None:
        if self.paused == event.value:
            self.set_paused(not event.value)

    @on(Button.Pressed, "#pause-logs")
    def toggle_pause(self) -> None:
        self.set_paused(not self.paused)

    @on(Button.Pressed, "#clear-logs")
    def action_clear(self) -> None:
        self.state.clear_logs()
        self.displayed.clear()
        self.last_seen = self.state.logs_seen
        self.skipped = 0
        self.rebuild = True
        self.render_state()

    @on(DataTable.RowSelected, "#log-output")
    @on(Button.Pressed, "#expand-log")
    def expand(self) -> None:
        entry = self.displayed.get(selected_key(self.query_one(DataTable)))
        if entry:
            self.app.push_screen(Information("日志原文", entry.message))

    @on(Button.Pressed, "#copy-log")
    def action_copy(self) -> None:
        entry = self.displayed.get(selected_key(self.query_one(DataTable)))
        if entry:
            self.app.copy_to_clipboard(entry.message)
            self.notify("已发送到终端剪贴板", markup=False)

    def action_level(self) -> None:
        self.query_one(Select).focus()
