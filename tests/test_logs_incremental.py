from collections import Counter

from textual.widgets import DataTable, Input, Select, Static

import m4o_dashboard.ui as ui_module
from m4o_dashboard.app import Dashboard
from m4o_dashboard.config import Settings
from m4o_dashboard.logs import Logs
from m4o_dashboard.models import DashboardState
from m4o_dashboard.ui import Information, selected_key


async def test_logs_streaming_appends_incrementally_and_evicts_without_sort(monkeypatch):
    app = Dashboard(Settings(max_logs=100))
    async with app.run_test(size=(160, 49)) as pilot:
        app.action_page("logs")
        await pilot.pause()
        logs = app.query_one(Logs)
        app.state = logs.state = DashboardState(max_logs=5)
        logs.rebuild = True
        table = app.query_one("#log-output", DataTable)

        # Initial fill up to max_logs
        for idx, level in enumerate(("info", "warning", "error", "debug", "info")):
            app.state.add_log({"type": level, "payload": f"msg-{idx}"})
        logs.render_state()

        # Spy on table.sort, table.clear, table.add_row, table.remove_row, and ui.sync_table
        sort_calls = 0
        clear_calls = 0
        sync_calls = 0
        added_keys: list[str] = []
        removed_keys: list[str] = []

        orig_add_row = table.add_row
        orig_remove_row = table.remove_row

        def spy_sort(*args, **kwargs):
            nonlocal sort_calls
            sort_calls += 1

        def spy_clear(*args, **kwargs):
            nonlocal clear_calls
            clear_calls += 1

        def spy_sync(*args, **kwargs):
            nonlocal sync_calls
            sync_calls += 1

        def spy_add_row(*args, **kwargs):
            added_keys.append(str(kwargs.get("key")))
            return orig_add_row(*args, **kwargs)

        def spy_remove_row(row_key):
            removed_keys.append(str(row_key))
            return orig_remove_row(row_key)

        monkeypatch.setattr(table, "sort", spy_sort)
        monkeypatch.setattr(table, "clear", spy_clear)
        monkeypatch.setattr(ui_module, "sync_table", spy_sync)
        monkeypatch.setattr(table, "add_row", spy_add_row)
        monkeypatch.setattr(table, "remove_row", spy_remove_row)

        # Stream 3 more logs past max_logs=5: evicts keys 0 (info), 1 (warning), 2 (error)
        app.state.add_log({"type": "warning", "payload": "msg-5"})
        logs.render_state()
        assert sort_calls == 0
        assert clear_calls == 0
        assert sync_calls == 0
        assert added_keys == ["5"]
        assert removed_keys == ["0"]
        assert selected_key(table) == "5"
        assert "msg-5" in app.query_one("#log-message", Static).render().plain

        app.state.add_log({"type": "error", "payload": "msg-6"})
        app.state.add_log({"type": "info", "payload": "msg-7"})
        logs.render_state()
        assert sort_calls == 0
        assert clear_calls == 0
        assert sync_calls == 0
        assert added_keys == ["5", "6", "7"]
        assert removed_keys == ["0", "1", "2"]

        # Exact keys and chronological order preserved (key 3 is debug, filtered out at level=info)
        expected_keys = ["4", "5", "6", "7"]
        assert list(logs.displayed.keys()) == expected_keys
        assert [row.key.value for row in table.ordered_rows] == expected_keys
        assert selected_key(table) == "7"
        assert "msg-7" in app.query_one("#log-message", Static).render().plain

        # Stat cards match Counter(entry.level for entry in state.logs)
        expected_counts = Counter(entry.level for entry in app.state.logs)
        assert app.state.log_counts == expected_counts
        assert app.query_one("#logs-total", Static).render().plain == str(len(app.state.logs))
        assert app.query_one("#logs-info", Static).render().plain == str(expected_counts["info"])
        assert app.query_one("#logs-warn", Static).render().plain == str(expected_counts["warning"])
        assert app.query_one("#logs-error", Static).render().plain == str(expected_counts["error"])


async def test_logs_pause_incremental_resume_wraparound_filter_copy_expand_clear(monkeypatch):
    app = Dashboard(Settings(max_logs=100))
    async with app.run_test(size=(160, 49)) as pilot:
        app.action_page("logs")
        await pilot.pause()
        logs = app.query_one(Logs)
        app.state = logs.state = DashboardState(max_logs=5)
        logs.rebuild = True
        table = app.query_one("#log-output", DataTable)

        for idx in range(4):
            app.state.add_log({"type": "info", "payload": f"initial-{idx}"})
        logs.render_state()
        assert list(logs.displayed.keys()) == ["0", "1", "2", "3"]

        # Pause by pressing Up
        await pilot.press("up")
        assert logs.paused
        chosen = selected_key(table)
        assert chosen == "2"

        # Add 2 logs while paused (no wraparound)
        app.state.add_log({"type": "warning", "payload": "paused-4"})
        app.state.add_log({"type": "error", "payload": "paused-5"})
        logs.render_state()
        assert selected_key(table) == chosen
        assert list(logs.displayed.keys()) == ["0", "1", "2", "3"]
        assert "新增 2 条" in app.query_one("#log-paused-status", Static).render().plain

        # Copy and expand work on frozen selection while paused
        copied: list[str] = []
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        await pilot.press("y", "enter")
        assert copied == ["initial-2"]
        assert isinstance(app.screen, Information)
        await pilot.press("escape")

        # Spy on table.clear and table.sort before incremental resume
        clear_calls = 0
        sort_calls = 0
        orig_clear = table.clear

        def spy_clear(*args, **kwargs):
            nonlocal clear_calls
            clear_calls += 1
            return orig_clear(*args, **kwargs)

        def spy_sort(*args, **kwargs):
            nonlocal sort_calls
            sort_calls += 1

        monkeypatch.setattr(table, "clear", spy_clear)
        monkeypatch.setattr(table, "sort", spy_sort)

        # Resume without wraparound -> incremental catch-up (no table.clear, no table.sort)
        await pilot.press("end")
        assert not logs.paused
        assert clear_calls == 0
        assert sort_calls == 0
        assert list(logs.displayed.keys()) == ["1", "2", "3", "4", "5"]
        assert selected_key(table) == "5"

        # Pause again and overflow buffer (> max_logs) -> clean rebuild on resume
        await pilot.press("space")
        assert logs.paused
        for idx in range(6, 15):
            app.state.add_log({"type": "info", "payload": f"wrap-{idx}"})
        logs.render_state()
        await pilot.press("space")
        assert not logs.paused
        assert clear_calls == 1
        assert sort_calls == 0
        assert list(logs.displayed.keys()) == ["10", "11", "12", "13", "14"]
        assert logs.skipped == 4

        # Filter by level and search query -> clean rebuild without sort
        app.state.add_log({"type": "error", "payload": "critical needle"})
        logs.render_state()
        app.query_one("#log-level", Select).value = "error"
        await pilot.pause()
        assert sort_calls == 0
        assert list(logs.displayed.keys()) == ["15"]

        app.query_one("#log-search", Input).value = "needle"
        await pilot.pause()
        assert list(logs.displayed.keys()) == ["15"]

        # Clear resets table and all four stat cards to zero
        await pilot.press("ctrl+l")
        assert table.row_count == 0
        assert logs.displayed == {}
        assert app.state.log_counts == Counter()
        for identifier in ("total", "info", "warn", "error"):
            assert app.query_one(f"#logs-{identifier}", Static).render().plain == "0"


async def test_logs_idle_render_and_flush_skip_redundant_widget_updates(monkeypatch):
    app = Dashboard(Settings(max_logs=100))
    async with app.run_test(size=(160, 49)) as pilot:
        app.action_page("logs")
        await pilot.pause()
        logs = app.query_one(Logs)
        app.state.add_log({"type": "info", "payload": "steady"})
        app._dirty.add("logs")
        app.flush_ui()

        # flush_ui skips Logs.render_state when "logs" is not dirty
        render_calls = 0
        orig_render = logs.render_state

        def spy_render():
            nonlocal render_calls
            render_calls += 1
            return orig_render()

        monkeypatch.setattr(logs, "render_state", spy_render)
        app._dirty.discard("logs")
        app.flush_ui()
        assert render_calls == 0

        # Direct idle render_state skips widget .update() calls when nothing changed
        widget_updates = 0
        for selector in (
            "#logs-total",
            "#logs-info",
            "#logs-warn",
            "#logs-error",
            "#log-count",
            "#log-paused-status",
        ):
            widget = app.query_one(selector, Static)
            orig_update = widget.update

            def make_spy(fn):
                def _spy(*args, **kwargs):
                    nonlocal widget_updates
                    widget_updates += 1
                    return fn(*args, **kwargs)

                return _spy

            monkeypatch.setattr(widget, "update", make_spy(orig_update))

        orig_render()
        assert widget_updates == 0
