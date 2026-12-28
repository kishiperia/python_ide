"""Textual application and editor actions."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

from rich.segment import Segment
from rich.style import Style
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.events import Key, MouseDown
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DirectoryTree,
    Footer,
    Header,
    Input,
    Label,
    OptionList,
    Static,
    TextArea,
)
from textual.timer import Timer

from .config import Config
from .language import (
    Diagnostic,
    check_source,
    completions,
    diagnose_source,
    signature_hint,
)
from .terminal import TerminalPane


def _same_path(candidate: str, expected: Path) -> bool:
    try:
        return Path(candidate).resolve() == expected
    except (OSError, RuntimeError):
        return False


class PyEditorTextArea(TextArea):
    """TextArea with Python indentation and Tab-to-complete behavior."""

    BINDINGS = [Binding("ctrl+a", "select_all", show=False)]

    SPACE_AFTER_KEYWORDS = {
        "as",
        "assert",
        "async",
        "await",
        "break",
        "class",
        "continue",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "if",
        "import",
        "in",
        "is",
        "lambda",
        "not",
        "or",
        "pass",
        "raise",
        "return",
        "try",
        "while",
        "with",
        "yield",
    }

    def __init__(self, *args, auto_indent: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.auto_indent = auto_indent
        self.suggestions: list[str] = []
        self._tab_pending = False
        self._tab_timer: Timer | None = None
        self.syntax_issues: list[Diagnostic] = []

    def _render_line(self, y: int):
        strip = super()._render_line(y)
        if not self.syntax_issues:
            return strip
        absolute_y = self.scroll_offset.y + y
        if absolute_y >= self.wrapped_document.height:
            return strip
        line_info = self.wrapped_document._offset_to_line_info[absolute_y]
        if line_info is None:
            return strip
        line_index, _ = line_info
        issues = [
            item
            for item in self.syntax_issues
            if item.line - 1 <= line_index <= item.end_line - 1
        ]
        if not issues:
            return strip

        from textual._cells import cell_len

        source_line = self.get_line(line_index).plain
        for issue in issues:
            start_column = issue.column - 1 if line_index == issue.line - 1 else 0
            end_column = (
                issue.end_column - 1
                if line_index == issue.end_line - 1
                else len(source_line)
            )
            start_column = min(max(0, start_column), len(source_line))
            end_column = min(max(start_column + 1, end_column), len(source_line))
            start_cell = cell_len(
                source_line[:start_column].expandtabs(self.indent_width)
            )
            end_cell = cell_len(source_line[:end_column].expandtabs(self.indent_width))
            start_cell += self.gutter_width - self.scroll_offset.x
            end_cell += self.gutter_width - self.scroll_offset.x
            start_cell = max(0, min(start_cell, strip.cell_length))
            end_cell = max(start_cell + 1, min(end_cell, strip.cell_length))
            strip = self._underline_range(strip, start_cell, end_cell)
        return strip

    @staticmethod
    def _underline_range(strip, start_cell: int, end_cell: int):
        if start_cell >= strip.cell_length:
            return strip
        cuts = [start_cell, min(end_cell, strip.cell_length)]
        if cuts[1] < strip.cell_length:
            cuts.append(strip.cell_length)
        sections = list(Segment.divide(strip._segments, cuts))
        error_style = Style(color="#ff5c5c")
        # SGR 4:3 requests a curly underline in terminals that support it.
        error_style._ansi = "4:3;38;2;255;92;92"
        underlined = [
            (
                Segment(segment.text, error_style, segment.control)
                if not segment.control
                else segment
            )
            for segment in sections[1]
        ]
        segments = [*sections[0], *underlined]
        if len(sections) > 2:
            segments.extend(sections[2])
        return type(strip)(segments, cell_length=strip.cell_length)

    async def _on_key(self, event: Key) -> None:
        if event.key == "space":
            row, column = self.cursor_location
            line = self.document.get_line(row)
            before = line[:column]
            if re.fullmatch(r"\s*from\s+[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", before):
                event.stop()
                event.prevent_default()
                self.insert(" import ")
                return
        if self.suggestions and event.key in ("up", "down"):
            popup = self.app.query_one("#completion-list", OptionList)
            if popup.option_count:
                if popup.highlighted is None:
                    popup.highlighted = 0
                popup.focus()
                event.stop()
                event.prevent_default()
                return
        if self._tab_pending and event.key in (
            "tab",
            *tuple(str(n) for n in range(2, 10)),
        ):
            self._cancel_pending_tab()
            index = 0 if event.key == "tab" else int(event.key) - 1
            if self._accept_suggestion(index, event):
                return
            if event.key == "tab":
                self._insert_tab_indent()
                return
            self._insert_tab_indent()
            await super()._on_key(event)
            return
        if self._tab_pending:
            self._flush_pending_tab()
        if event.key == "enter" and self.suggestions:
            popup = self.app.query_one("#completion-list", OptionList)
            index = (
                popup.highlighted
                if popup.has_focus and popup.highlighted is not None
                else 0
            )
            if self._accept_suggestion(index, event):
                return
        if event.key == "enter" and self.auto_indent:
            row, column = self.cursor_location
            line = self.document.get_line(row)
            leading = re.match(r"[ \t]*", line).group(0)
            before_cursor = line[:column]
            unit = "\t" if self.indent_type == "tabs" else " " * self.indent_width
            indent = leading
            if not before_cursor.strip() and indent.endswith(unit):
                indent = indent[: -len(unit)]
            elif before_cursor.rstrip().endswith(":"):
                indent += unit
            event.stop()
            event.prevent_default()
            self.insert("\n" + indent)
            return
        numbered = re.fullmatch(r"(?:alt|ctrl)\+([1-9])", event.key)
        if numbered:
            if self._accept_suggestion(int(numbered.group(1)) - 1, event):
                return
        if event.key == "tab" and self.suggestions:
            event.stop()
            event.prevent_default()
            self._tab_pending = True
            self._tab_timer = self.set_timer(0.4, self._flush_pending_tab)
            return
        await super()._on_key(event)

    def _insert_tab_indent(self) -> None:
        if self.tab_behavior == "focus":
            self.screen.focus_next()
        elif self.indent_type == "tabs":
            self.insert("\t")
        else:
            self.insert(" " * self._find_columns_to_next_tab_stop())

    def _cancel_pending_tab(self) -> None:
        if self._tab_timer is not None:
            self._tab_timer.stop()
            self._tab_timer = None
        self._tab_pending = False

    def _flush_pending_tab(self) -> None:
        if not self._tab_pending:
            return
        self._cancel_pending_tab()
        self._insert_tab_indent()

    def _accept_suggestion(self, index: int, event: Key) -> bool:
        if index < len(self.suggestions):
            row, column = self.cursor_location
            line = self.document.get_line(row)
            match = re.search(r"[A-Za-z_]\w*$", line[:column])
            prefix = match.group(0) if match else ""
            candidate = self.suggestions[index]
            if prefix and candidate.startswith(prefix):
                suffix = " " if candidate in self.SPACE_AFTER_KEYWORDS else ""
                if column < len(line) and line[column].isspace():
                    suffix = ""
                event.stop()
                event.prevent_default()
                self.replace(
                    candidate + suffix, (row, column - len(prefix)), (row, column)
                )
                return True
        return False


class ExplorerContextMenu(ModalScreen[str | None]):
    ACTIONS = [
        "削除",
        "変更",
        "コピー",
        "切り取り",
        "貼り付け",
        "作成",
    ]

    def __init__(self, x: int, y: int) -> None:
        super().__init__()
        self.menu_x = x
        self.menu_y = y

    def compose(self) -> ComposeResult:
        with Vertical(id="explorer-context-menu"):
            yield OptionList(*self.ACTIONS, id="explorer-context-options")

    def on_mount(self) -> None:
        menu = self.query_one("#explorer-context-menu", Vertical)
        menu.styles.offset = (
            max(0, min(self.menu_x, self.size.width - 22)),
            max(0, min(self.menu_y, self.size.height - len(self.ACTIONS) - 2)),
        )
        self.query_one("#explorer-context-options", OptionList).focus()

    @on(OptionList.OptionSelected)
    def selected(self, event: OptionList.OptionSelected) -> None:
        if 0 <= event.option_index < len(self.ACTIONS):
            self.dismiss(self.ACTIONS[event.option_index])


class ConfirmDeleteDialog(ModalScreen[bool]):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def compose(self) -> ComposeResult:
        with Vertical(id="path-dialog"):
            yield Label(f"「{self.path.name}」を削除しますか？")
            with Horizontal():
                yield Button("削除", variant="error", id="delete-confirm")
                yield Button("キャンセル", id="delete-cancel")

    def on_mount(self) -> None:
        self.query_one("#delete-cancel", Button).focus()

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "delete-confirm")


class PathDialog(ModalScreen[str | None]):
    """Small path prompt used by open, create, and save-as commands."""

    def __init__(self, title: str, initial: str = "") -> None:
        super().__init__()
        self.title_text = title
        self.initial = initial

    def compose(self) -> ComposeResult:
        with Vertical(id="path-dialog"):
            yield Label(self.title_text)
            yield Input(value=self.initial, id="path-value")
            with Horizontal():
                yield Button("決定", variant="primary", id="path-ok")
                yield Button("キャンセル", id="path-cancel")

    def on_mount(self) -> None:
        self.query_one("#path-value", Input).focus()

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "path-ok":
            self.dismiss(self.query_one("#path-value", Input).value.strip() or None)
        else:
            self.dismiss(None)

    @on(Input.Submitted)
    def submitted(self) -> None:
        self.dismiss(self.query_one("#path-value", Input).value.strip() or None)


class FileTabBar(HorizontalScroll):
    """Scrollable file tabs with a close button on every tab."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.file_ids: list[str] = []
        self.active_id = ""

    def add_file(self, doc_id: str, label: str) -> None:
        self.file_ids.append(doc_id)
        tab = Horizontal(classes="file-tab", id=f"tabwrap-{doc_id}")
        self.mount(tab)
        tab.mount(Button(label, id=f"open-{doc_id}"), Button("×", id=f"close-{doc_id}"))
        self.set_active(doc_id)

    def set_label(self, doc_id: str, label: str) -> None:
        self.query_one(f"#open-{doc_id}", Button).label = label

    def set_active(self, doc_id: str) -> None:
        self.active_id = doc_id
        for item in self.file_ids:
            wrapper = self.query_one(f"#tabwrap-{item}", Horizontal)
            wrapper.set_class(item == doc_id, "-active")

    def remove_file(self, doc_id: str) -> None:
        self.file_ids.remove(doc_id)
        self.query_one(f"#tabwrap-{doc_id}", Horizontal).remove()

    def on_click(self, event: Click) -> None:
        if event.chain >= 2 and not isinstance(event.widget, Button):
            self.app.action_new_file()
            event.stop()


class ProjectDirectoryTree(DirectoryTree):
    async def watch_path(self) -> None:
        await super().watch_path()
        self.refresh(layout=True)
        self.focus()
        self.app.refresh(layout=True)

    def on_mouse_down(self, event: MouseDown) -> None:
        if event.button != 3:
            return
        offset = event.get_content_offset(self)
        if offset is None:
            return
        line = offset.y + self.scroll_offset.y
        node = self.get_node_at_line(line)
        if node is None or node.data is None:
            return
        self.cursor_line = line
        event.stop()
        self.app.show_explorer_context_menu(
            node.data.path, event.screen_x, event.screen_y
        )


class PyEditor(App):
    """Linux TUI Python editor."""

    ENABLE_COMMAND_PALETTE = False
    TITLE = "PythonIDE"
    CSS = """
    Screen { layout: vertical; background: #000000; }
    Button:focus { background: #3b5f87; border: none; }
    #toolbar { height: 1; padding: 0 1; }
    #toolbar Button { height: 1; min-width: 1; margin-right: 1; border: none; padding: 0 1; content-align: center middle; }
    #main { height: 1fr; }
    #explorer-panel { width: 25; min-width: 18; border: round white; }
    #explorer { height: 1fr; border: none; }
    #explorer-panel:focus-within { border: double #b8dcff; }
    #explorer-nav { height: 3; width: 1fr; }
    #explorer-nav Button { width: 1fr; min-width: 1; margin: 0; padding: 0; }
    #explorer-nav Button:focus { background: #000000; }
    #workspace { width: 1fr; }
    #tab-row { height: 1; width: 1fr; }
    #tab-strip { height: 1; width: 1fr; margin-top: 1; }
    .file-tab { width: auto; height: 1; margin-right: 1; }
    .file-tab Button { height: 1; min-width: 4; border: none; padding: 0 1; content-align: center middle; }
    .file-tab.-active Button { background: #3b5f87; color: white; }
    #documents { height: 1fr; }
    TextArea { border: round white; }
    TextArea:focus { border: double #b8dcff; }
    #completion-list { position: absolute; layer: overlay; display: none; width: 42; height: 12; max-height: 12; border: round white; background: $surface; }
    #signature-hint { position: absolute; layer: overlay; display: none; width: auto; height: 3; border: round white; background: $surface; padding: 0 1; }
    #output-panel { height: 30%; min-height: 7; border: round white; }
    #output-panel:focus-within { border: double #b8dcff; }
    #output-tabs { height: 1; }
    #output-tabs Button { height: 1; min-width: 1; margin-right: 1; border: none; padding: 0 1; }
    #output-tabs Button.-active { background: #3b5f87; color: white; }
    #output-switcher { height: 1fr; }
    #terminal, #error-view { height: 1fr; border: none; }
    #error-list { height: 1fr; border: none; }
    #terminal-output { height: 1fr; }
    #terminal-command-line { height: 3; width: 1fr; }
    #terminal-prompt { width: 3; content-align: center middle; }
    #terminal-input { height: 3; width: 1fr; border: none; }
    #path-dialog { width: 70%; height: 9; padding: 1 2; border: round white; background: $surface; }
    #path-dialog Input { margin: 1 0; }
    #path-dialog Horizontal { height: 3; align-horizontal: right; }
    #path-dialog Horizontal Button { height: 3; min-height: 3; }
    ExplorerContextMenu { background: transparent; }
    #explorer-context-menu { position: absolute; width: 22; height: auto; border: round white; background: #111111; }
    #explorer-context-menu OptionList { height: auto; max-height: 10; border: none; background: #111111; }
    """

    BINDINGS = [
        Binding("ctrl+q", "exit_app", "終了", priority=True),
        Binding("ctrl+s", "save", "整形して保存", show=False),
        ("ctrl+shift+s", "save_as", "名前を付けて保存"),
        ("ctrl+o", "open", "ファイルを開く"),
        ("ctrl+n", "new_file", "新規ファイル"),
        ("ctrl+w", "close_tab", "タブを閉じる"),
        ("ctrl+tab", "next_tab", "次のタブ"),
        ("ctrl+shift+tab", "previous_tab", "前のタブ"),
        ("ctrl+p", "open", "ファイルを開く"),
        ("ctrl+f", "find_text", "検索"),
        ("ctrl+h", "replace_text", "置換"),
        Binding("ctrl+space", "complete", "補完", show=False),
        Binding("f5", "run_file", "実行 / 停止", show=False),
        Binding("f6", "toggle_errors", "エラー表示", show=False),
        Binding("ctrl+z", "undo", "元に戻す", show=False),
        Binding("ctrl+shift+z", "redo", "やり直す", show=False),
    ]

    def __init__(self, root: Path | None = None, files: list[str] | None = None):
        super().__init__()
        self.theme = "textual-dark"
        self.root = (root or Path.cwd()).resolve()
        self.project_root = self.root
        self.config, self.config_warnings = Config.load(self.root)
        self.initial_files = files or []
        self.documents: dict[str, tuple[Path | None, str]] = {}
        self.diagnostics: dict[str, list[Diagnostic]] = {}
        self.next_document = 1
        self._explorer_target: Path | None = None
        self._file_clipboard: Path | None = None
        self._file_clipboard_cut = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="toolbar"):
            yield Button("Save", id="menu-save", tooltip="Blackで整形して保存")
            yield Button("Format all", id="menu-format-all", tooltip="black .を実行")
            yield Button("Run", id="menu-run", variant="primary")
            yield Button("Explorer", id="menu-explorer")
            yield Button("Console/ErrorView", id="menu-output")
            yield Button("Commit", id="menu-git-commit")
            yield Button("Commit + Push", id="menu-git-push")
        with Horizontal(id="main"):
            with Vertical(id="explorer-panel"):
                with Horizontal(id="explorer-nav"):
                    yield Button("↑", id="nav-up", tooltip="親ディレクトリへ")
                    yield Button("⌂", id="nav-home", tooltip="ホームディレクトリへ")
                    yield Button(
                        "◆", id="nav-project", tooltip="起動時のプロジェクトへ"
                    )
                yield ProjectDirectoryTree(str(self.root), id="explorer")
            with Vertical(id="workspace"):
                yield FileTabBar(id="tab-strip")
                from textual.widgets import ContentSwitcher

                yield ContentSwitcher(id="documents", initial="doc-1")
                with Vertical(id="output-panel"):
                    with Horizontal(id="output-tabs"):
                        yield Button(
                            "Terminal", id="output-terminal-tab", classes="-active"
                        )
                        yield Button("ErrorView", id="output-errors-tab")
                    with ContentSwitcher(id="output-switcher", initial="terminal"):
                        yield TerminalPane(
                            self.root,
                            self.config.shell,
                            self.config.interpreter,
                            id="terminal",
                        )
                        with Vertical(id="error-view"):
                            yield OptionList(id="error-list")
        yield OptionList(id="completion-list")
        yield Static(id="signature-hint")
        yield Footer()

    def on_mount(self) -> None:
        if not self.config.show_explorer:
            self.query_one("#explorer").display = False
        self.query_one("#output-panel").display = self.config.show_terminal
        self._create_document(None, "", "新規ファイル")
        for warning in self.config_warnings:
            self.notify(warning, title="設定", severity="warning", timeout=8)
        for filename in self.initial_files:
            self.open_path(Path(filename))

    def _tabs(self) -> FileTabBar:
        return self.query_one("#tab-strip", FileTabBar)

    def _switcher(self):
        from textual.widgets import ContentSwitcher

        return self.query_one("#documents", ContentSwitcher)

    def _active_id(self) -> str:
        return self._switcher().current or "doc-1"

    def _editor(self, doc_id: str | None = None) -> TextArea:
        return self.query_one(f"#{doc_id or self._active_id()}", TextArea)

    def _create_document(
        self, path: Path | None, content: str, title: str | None = None
    ) -> str:
        doc_id = f"doc-{self.next_document}"
        self.next_document += 1
        label = title or (path.name if path else "新規ファイル")
        self.documents[doc_id] = (path, content)
        self.diagnostics[doc_id] = diagnose_source(content, str(path or "<buffer>"))
        editor = PyEditorTextArea(
            content,
            language="python",
            show_line_numbers=self.config.line_numbers,
            tab_behavior="indent" if self.config.auto_indent else "focus",
            auto_indent=self.config.auto_indent,
            id=doc_id,
        )
        editor.indent_width = max(1, self.config.tab_size)
        editor.indent_type = "spaces" if self.config.insert_spaces else "tabs"
        editor.syntax_issues = self.diagnostics[doc_id]
        self._switcher().mount(editor)
        self._tabs().add_file(doc_id, label)
        self._switcher().current = doc_id
        self._refresh_error_view()
        editor.focus()
        return doc_id

    @on(TextArea.Changed)
    def text_changed(self, event: TextArea.Changed) -> None:
        doc_id = event.text_area.id
        if doc_id not in self.documents:
            return
        path, original = self.documents[doc_id]
        label = path.name if path else "新規ファイル"
        if event.text_area.text != original:
            label += " *"
        try:
            self._tabs().set_label(doc_id, label)
        except Exception:
            pass
        self.diagnostics[doc_id] = diagnose_source(
            event.text_area.text, str(path or "<buffer>")
        )
        if isinstance(event.text_area, PyEditorTextArea):
            event.text_area.syntax_issues = self.diagnostics[doc_id]
            event.text_area._line_cache.clear()
            event.text_area.refresh()
        if doc_id == self._active_id():
            self._refresh_error_view()
            self._update_completions(event.text_area)

    def _refresh_error_view(self) -> None:
        if not self.is_mounted:
            return
        issues = self.diagnostics.get(self._active_id(), [])
        error_list = self.query_one("#error-list", OptionList)
        error_list.set_options(
            [f"L{issue.line} [{issue.kind}]: {issue.message}" for issue in issues]
            or ["診断結果はありません"]
        )

    def _activate_document(self, doc_id: str) -> None:
        self._tabs().set_active(doc_id)
        self._switcher().current = doc_id
        self._refresh_error_view()

    @on(OptionList.OptionSelected)
    def error_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "error-list":
            return
        issues = self.diagnostics.get(self._active_id(), [])
        if event.option_index >= len(issues):
            return
        issue = issues[event.option_index]
        editor = self._editor()
        editor.move_cursor((issue.line - 1, issue.column - 1))
        editor.scroll_cursor_visible()
        editor.focus()

    def _update_completions(self, editor: TextArea) -> None:
        popup = self.query_one("#completion-list", OptionList)
        hint_widget = self.query_one("#signature-hint", Static)
        if not isinstance(editor, PyEditorTextArea):
            popup.display = False
            hint_widget.display = False
            return
        row, column = editor.cursor_location
        line = editor.document.get_line(row)
        before_cursor = "\n".join(editor.text.splitlines()[:row] + [line[:column]])
        hint = signature_hint(before_cursor)
        if hint:
            editor.suggestions = []
            popup.display = False
            hint_widget.update(hint)
            hint_widget.display = True
            cursor = editor.cursor_screen_offset
            hint_widget.styles.offset = (
                max(0, cursor.x),
                min(cursor.y + 1, self.size.height - 4),
            )
            return
        hint_widget.display = False
        match = re.search(r"[A-Za-z_]\w*$", line[:column])
        prefix = match.group(0) if match else ""
        choices = completions(before_cursor, prefix)
        editor.suggestions = choices
        popup.clear_options()
        popup.set_options(
            [
                f"{('Tab+Tab' if index == 0 else f'Tab+{index + 1}') if index < 9 else '':<7}  {choice}"
                for index, choice in enumerate(choices)
            ]
        )
        popup.display = bool(choices)
        if choices:
            cursor = editor.cursor_screen_offset
            popup.styles.offset = (
                max(0, min(cursor.x, self.size.width - 44)),
                min(max(1, cursor.y + 1), self.size.height - min(len(choices), 10) - 2),
            )

    def _path_for(self, doc_id: str | None = None) -> Path | None:
        return self.documents.get(doc_id or self._active_id(), (None, ""))[0]

    def open_path(self, path: Path) -> None:
        path = path.expanduser()
        if not path.is_absolute():
            path = self.root / path
        path = path.resolve()
        for doc_id, (existing, _) in self.documents.items():
            if existing and existing.resolve() == path:
                self._activate_document(doc_id)
                return
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._create_document(path, "")
            self.notify(f"新規ファイルとして開きました: {path}")
            return
        except (OSError, UnicodeError) as exc:
            self.notify(f"開けませんでした {path}: {exc}", severity="error")
            return
        self._create_document(path, content)

    def action_open(self) -> None:
        self.push_screen(
            PathDialog("ファイルを開く", str(self.root)), self._open_result
        )

    def _open_result(self, value: str | None) -> None:
        if value:
            self.open_path(Path(value))

    def action_new_file(self) -> None:
        self._create_document(None, "", "新規ファイル")
        self._editor().focus()

    def action_exit_app(self) -> None:
        dirty = any(
            self.query_one(f"#{doc_id}", TextArea).text != original
            for doc_id, (_, original) in self.documents.items()
        )
        if dirty:
            self.push_screen(ConfirmExitDialog(), self._exit_choice)
        else:
            self.exit()

    def _exit_choice(self, should_exit: bool | None) -> None:
        if should_exit:
            self.exit()

    def action_save(self) -> None:
        doc_id = self._active_id()
        path = self._path_for(doc_id)
        if path is None:
            self.action_save_as()
            return
        source = self._editor(doc_id).text
        formatted = self._format_source(source, path)
        self._write_document(doc_id, path, formatted)

    def action_format_all(self) -> None:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "black", "."],
                cwd=self.root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            details = (
                getattr(exc, "stderr", "") or getattr(exc, "stdout", "") or str(exc)
            )
            self.notify(
                f"Format allに失敗しました: {details.strip()}",
                severity="error",
                timeout=10,
            )
        else:
            details = (
                result.stderr.strip()
                or result.stdout.strip()
                or "整形対象はありませんでした。"
            )
            self.notify(f"Format all完了: {details}", timeout=8)

    def _format_source(self, source: str, path: Path) -> str:
        formatted = source
        if self.config.format_enabled and self.config.format_on_save:
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "black",
                        "--quiet",
                        "--stdin-filename",
                        str(path),
                        "-",
                    ],
                    input=source,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=True,
                )
                formatted = result.stdout
            except (OSError, subprocess.CalledProcessError) as exc:
                self.notify(
                    f"Black整形に失敗しました。元の内容を保存します: {exc}",
                    title="整形",
                    severity="warning",
                )
        return formatted

    def _write_document(self, doc_id: str, path: Path, content: str) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        except OSError as exc:
            self.notify(f"保存できませんでした {path}: {exc}", severity="error")
            return False
        editor = self._editor(doc_id)
        if editor.text != content:
            editor.load_text(content)
        self.documents[doc_id] = (path, content)
        self._tabs().set_label(doc_id, path.name)
        self.notify(f"保存しました: {path}")
        return True

    def action_save_as(self) -> None:
        path = self._path_for()
        initial = str(path) if path else str(self.root / "untitled.py")
        self.push_screen(PathDialog("名前を付けて保存", initial), self._save_as_result)

    def _save_as_result(self, value: str | None) -> None:
        if not value:
            return
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.root / path
        doc_id = self._active_id()
        self._write_document(
            doc_id, path, self._format_source(self._editor().text, path)
        )

    def action_run_file(self) -> None:
        terminal = self.query_one(TerminalPane)
        if terminal.is_running:
            terminal.stop_run()
            self.notify("実行中のPythonを停止しています。")
            return
        path = self._path_for()
        if path is None:
            self.notify("実行前にファイルを保存してください。", severity="warning")
            return
        self.action_save()
        path = self._path_for()
        if path is None:
            return
        doc_id = self._active_id()
        editor = self._editor(doc_id)
        self.diagnostics[doc_id] = diagnose_source(editor.text, str(path or "<buffer>"))
        if isinstance(editor, PyEditorTextArea):
            editor.syntax_issues = self.diagnostics[doc_id]
            editor._line_cache.clear()
            editor.refresh()
        self._refresh_error_view()
        self._select_output_view("terminal")
        terminal.run_file(path)

    def python_run_finished(self, path: Path, return_code: int, output: str) -> None:
        if return_code == 0:
            return
        frames = re.findall(r'File "([^"]+)", line (\d+)', output)
        source_path = path.resolve()
        frame = next(
            (
                (frame_path, int(line_number))
                for frame_path, line_number in reversed(frames)
                if _same_path(frame_path, source_path)
            ),
            None,
        )
        output_lines = [line.strip() for line in output.splitlines() if line.strip()]
        if frame is None or not output_lines or output_lines[-1] == "KeyboardInterrupt":
            return

        frame_path, line_number = frame
        doc_id = next(
            (
                item
                for item, (document_path, _) in self.documents.items()
                if document_path is not None
                and _same_path(str(document_path), source_path)
            ),
            None,
        )
        if doc_id is None:
            return
        editor = self._editor(doc_id)
        row = min(max(0, line_number - 1), editor.document.line_count - 1)
        source_line = editor.document.get_line(row)
        issue = Diagnostic(
            line_number,
            1,
            line_number,
            max(2, len(source_line) + 1),
            output_lines[-1],
            "実行時",
        )
        self.diagnostics[doc_id] = [
            item for item in self.diagnostics.get(doc_id, []) if item.kind != "実行時"
        ] + [issue]
        if isinstance(editor, PyEditorTextArea):
            editor.syntax_issues = self.diagnostics[doc_id]
            editor._line_cache.clear()
            editor.refresh()
        if doc_id == self._active_id():
            self._refresh_error_view()
            self._select_output_view("error-view")

    def action_toggle_terminal(self) -> None:
        output_panel = self.query_one("#output-panel")
        output_panel.display = not output_panel.display

    def action_toggle_errors(self) -> None:
        self._select_output_view("error-view")

    def _select_output_view(self, view_id: str) -> None:
        self.query_one("#output-panel").display = True
        self.query_one("#output-switcher").current = view_id
        self.query_one("#output-terminal-tab", Button).set_class(
            view_id == "terminal", "-active"
        )
        self.query_one("#output-errors-tab", Button).set_class(
            view_id == "error-view", "-active"
        )
        if view_id == "terminal":
            self.query_one(TerminalPane).focus_input()
        else:
            self.query_one("#error-list", OptionList).focus()

    def action_toggle_explorer(self) -> None:
        explorer = self.query_one("#explorer-panel")
        explorer.display = not explorer.display

    def _navigate_explorer(self, path: Path) -> None:
        path = path.expanduser().resolve()
        if not path.is_dir():
            return
        self._editor().focus()
        self.set_timer(0.15, lambda: self._apply_explorer_navigation(path))

    def _apply_explorer_navigation(self, path: Path) -> None:
        self.root = path
        tree = self.query_one("#explorer", DirectoryTree)
        tree.path = path
        terminal = self.query_one(TerminalPane)
        terminal.root = path
        self.refresh(layout=True)
        self.notify(f"表示先: {path}")

    def action_nav_up(self) -> None:
        self._navigate_explorer(self.root.parent)

    def action_nav_home(self) -> None:
        self._navigate_explorer(Path.home())

    def action_nav_project(self) -> None:
        self._navigate_explorer(self.project_root)

    def action_undo(self) -> None:
        self._editor().undo()

    def action_redo(self) -> None:
        self._editor().redo()

    def action_next_tab(self) -> None:
        self._cycle_tab(1)

    def action_previous_tab(self) -> None:
        self._cycle_tab(-1)

    def _cycle_tab(self, delta: int) -> None:
        ids = self._tabs().file_ids
        if not ids:
            return
        index = ids.index(self._active_id()) if self._active_id() in ids else 0
        target = ids[(index + delta) % len(ids)]
        self._activate_document(target)

    def action_close_tab(self) -> None:
        doc_id = self._active_id()
        _, original = self.documents.get(doc_id, (None, ""))
        if self._editor(doc_id).text != original:
            self.push_screen(
                ConfirmCloseDialog(), lambda choice: self._close_choice(doc_id, choice)
            )
            return
        self._remove_tab(doc_id)

    def _close_choice(self, doc_id: str, choice: str | None) -> None:
        if choice == "discard":
            self._remove_tab(doc_id)
        elif choice == "save":
            path = self._path_for(doc_id)
            if path is None:
                self.push_screen(
                    PathDialog("名前を付けて保存", str(self.root / "untitled.py")),
                    lambda value: self._save_then_close(doc_id, value),
                )
            elif self._write_document(
                doc_id, path, self._format_source(self._editor(doc_id).text, path)
            ):
                self._remove_tab(doc_id)

    def _save_then_close(self, doc_id: str, value: str | None) -> None:
        if not value:
            return
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.root / path
        if self._write_document(
            doc_id, path, self._format_source(self._editor(doc_id).text, path)
        ):
            self._remove_tab(doc_id)

    def _remove_tab(self, doc_id: str) -> None:
        if len(self.documents) <= 1:
            self.action_new_file()
        self._switcher().remove_children([self._editor(doc_id)])
        self._tabs().remove_file(doc_id)
        self.documents.pop(doc_id, None)
        self.diagnostics.pop(doc_id, None)
        self._refresh_error_view()

    @on(DirectoryTree.FileSelected)
    def file_selected(self, event: DirectoryTree.FileSelected) -> None:
        self.open_path(event.path)

    def show_explorer_context_menu(self, path: Path, x: int, y: int) -> None:
        self._explorer_target = path
        self.push_screen(ExplorerContextMenu(x, y), self._explorer_context_choice)

    def _explorer_context_choice(self, choice: str | None) -> None:
        path = self._explorer_target
        if not choice or path is None:
            return
        if choice == "削除":
            protected = {self.root, self.project_root, Path.home(), Path(path.anchor)}
            if path in protected:
                self.notify(
                    "表示中のルート、プロジェクト、ホームは削除できません。",
                    severity="warning",
                )
                return
            self.push_screen(
                ConfirmDeleteDialog(path),
                lambda confirmed: (
                    self._delete_explorer_path(path) if confirmed else None
                ),
            )
        elif choice == "変更":
            self.push_screen(
                PathDialog("名前を変更", path.name),
                lambda name: self._rename_explorer_path(path, name),
            )
        elif choice in {"コピー", "切り取り"}:
            self._file_clipboard = path
            self._file_clipboard_cut = choice == "切り取り"
            self.notify(f"{choice}しました: {path.name}")
        elif choice == "貼り付け":
            self._paste_explorer_path(path)
        elif choice == "作成":
            self._create_explorer_entry(path)

    def _delete_explorer_path(self, path: Path) -> None:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            self.notify(f"削除できません: {exc}", severity="error", timeout=8)
            return
        self._refresh_explorer()
        self.notify(f"削除しました: {path.name}")

    def _rename_explorer_path(self, path: Path, name: str | None) -> None:
        if not name or name in {".", ".."} or Path(name).name != name:
            return
        try:
            destination = path.with_name(name)
            path.rename(destination)
        except OSError as exc:
            self.notify(f"名前を変更できません: {exc}", severity="error", timeout=8)
            return
        self._refresh_explorer()
        self.notify(f"名前を変更しました: {destination.name}")

    def _create_explorer_entry(self, selected: Path) -> None:
        parent = selected if selected.is_dir() else selected.parent
        self.push_screen(
            PathDialog("作成（xxx=ファイル、/xxx=フォルダ）", "untitled.py"),
            lambda name: self._create_explorer_entry_result(parent, name),
        )

    def _create_explorer_entry_result(self, parent: Path, value: str | None) -> None:
        if value is None:
            return
        name = value.strip()
        is_directory = name.startswith("/")
        if is_directory:
            name = name[1:]
        self._create_explorer_path(parent, name, is_directory)

    def _create_explorer_path(
        self, parent: Path, name: str | None, is_directory: bool
    ) -> None:
        if not name or name in {".", ".."} or Path(name).name != name:
            return
        destination = parent / name
        try:
            if is_directory:
                destination.mkdir()
            else:
                destination.touch(exist_ok=False)
        except OSError as exc:
            self.notify(f"作成できません: {exc}", severity="error", timeout=8)
            return
        self._refresh_explorer()
        if not is_directory:
            self.open_path(destination)
        self.notify(f"作成しました: {destination.name}")

    def _paste_explorer_path(self, selected: Path) -> None:
        source = self._file_clipboard
        if source is None or not source.exists():
            self.notify(
                "コピーまたは切り取りした項目がありません。", severity="warning"
            )
            return
        destination_dir = selected if selected.is_dir() else selected.parent
        if source.is_dir() and (
            destination_dir == source or source in destination_dir.parents
        ):
            self.notify("フォルダ自身の中には貼り付けできません。", severity="warning")
            return
        destination = destination_dir / source.name
        if not self._file_clipboard_cut:
            destination = self._copy_destination(destination)
        elif destination == source:
            self.notify("同じ場所です。", severity="information")
            return
        elif destination.exists():
            self.notify("貼り付け先に同じ名前の項目があります。", severity="error")
            return
        try:
            if self._file_clipboard_cut:
                shutil.move(str(source), str(destination))
                self._file_clipboard = None
                self._file_clipboard_cut = False
            elif source.is_dir():
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)
        except OSError as exc:
            self.notify(f"貼り付けできません: {exc}", severity="error", timeout=8)
            return
        self._refresh_explorer()
        self.notify(f"貼り付けました: {destination.name}")

    @staticmethod
    def _copy_destination(destination: Path) -> Path:
        if not destination.exists():
            return destination
        if destination.is_dir():
            stem, suffix = destination.name, ""
        else:
            stem, suffix = destination.stem, destination.suffix
        index = 1
        while True:
            marker = " (copy)" if index == 1 else f" (copy {index})"
            candidate = destination.with_name(f"{stem}{marker}{suffix}")
            if not candidate.exists():
                return candidate
            index += 1

    def _refresh_explorer(self) -> None:
        self.run_worker(
            self._reload_explorer(), group="explorer-refresh", exclusive=True
        )

    async def _reload_explorer(self) -> None:
        tree = self.query_one("#explorer", ProjectDirectoryTree)
        await tree.reload()
        tree.refresh(layout=True)
        self.refresh(layout=True)

    def action_find_text(self) -> None:
        self.push_screen(PathDialog("検索する文字列"), self._find_result)

    def _find_result(self, value: str | None) -> None:
        if not value:
            return
        editor = self._editor()
        start = editor.cursor_location[0]
        lines = editor.text.splitlines()
        hit = next(
            (
                (i, line.find(value))
                for i, line in enumerate(lines[start:], start)
                if value in line
            ),
            None,
        )
        if hit is None:
            hit = next(
                (
                    (i, line.find(value))
                    for i, line in enumerate(lines[:start])
                    if value in line
                ),
                None,
            )
        if hit:
            editor.cursor_location = (hit[0], hit[1])
            self.notify(f"見つかりました: {value}")
        else:
            self.notify(f"見つかりません: {value}", severity="warning")

    def action_replace_text(self) -> None:
        self.push_screen(ReplaceDialog(), self._replace_result)

    def _replace_result(self, values: tuple[str, str] | None) -> None:
        if not values or not values[0]:
            return
        search, replacement = values
        editor = self._editor()
        editor.load_text(editor.text.replace(search, replacement))
        editor.focus()

    def action_complete(self) -> None:
        editor = self._editor()
        if isinstance(editor, PyEditorTextArea) and editor.suggestions:
            row, column = editor.cursor_location
            line = editor.document.get_line(row)
            match = re.search(r"[A-Za-z_]\w*$", line[:column])
            prefix = match.group(0) if match else ""
            candidate = editor.suggestions[0]
            if prefix and candidate.startswith(prefix):
                suffix = (
                    " " if candidate in PyEditorTextArea.SPACE_AFTER_KEYWORDS else ""
                )
                editor.replace(
                    candidate + suffix, (row, column - len(prefix)), (row, column)
                )
            return
        row, column = editor.cursor_location
        line = editor.document.get_line(row)
        prefix_match = re.search(r"[A-Za-z_]\w*$", line[:column])
        prefix = prefix_match.group(0) if prefix_match else ""
        source_before_cursor = "\n".join(
            editor.text.splitlines()[:row] + [line[:column]]
        )
        options = completions(source_before_cursor, prefix)
        if len(options) == 1:
            editor.insert(options[0][len(prefix) :])
        elif options:
            self.notify("候補: " + ", ".join(options[:12]), timeout=6)
        else:
            self.notify("補完候補がありません。", severity="information")

    @on(OptionList.OptionSelected)
    def completion_selected(self, event: OptionList.OptionSelected) -> None:
        editor = self._editor()
        candidate = (
            editor.suggestions[event.option_index]
            if event.option_index < len(editor.suggestions)
            else ""
        )
        if not candidate:
            return
        row, column = editor.cursor_location
        line = editor.document.get_line(row)
        match = re.search(r"[A-Za-z_]\w*$", line[:column])
        prefix = match.group(0) if match else ""
        if prefix and candidate.startswith(prefix):
            suffix = " " if candidate in PyEditorTextArea.SPACE_AFTER_KEYWORDS else ""
            editor.replace(
                candidate + suffix, (row, column - len(prefix)), (row, column)
            )
            editor.focus()

    @on(Button.Pressed)
    def toolbar_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "menu-save":
            self.action_save()
        elif event.button.id == "menu-format-all":
            self.action_format_all()
        elif event.button.id and event.button.id.startswith("open-doc-"):
            doc_id = event.button.id.removeprefix("open-")
            self._activate_document(doc_id)
            self._editor(doc_id).focus()
        elif event.button.id and event.button.id.startswith("close-doc-"):
            doc_id = event.button.id.removeprefix("close-")
            self._activate_document(doc_id)
            self.action_close_tab()
        elif event.button.id == "menu-run":
            self.action_run_file()
        elif event.button.id == "menu-output":
            self.action_toggle_terminal()
        elif event.button.id == "output-terminal-tab":
            self._select_output_view("terminal")
        elif event.button.id == "output-errors-tab":
            self._select_output_view("error-view")
        elif event.button.id == "menu-explorer":
            self.action_toggle_explorer()
        elif event.button.id == "menu-git-commit":
            self._start_git_flow(push=False)
        elif event.button.id == "menu-git-push":
            self._start_git_flow(push=True)
        elif event.button.id == "nav-up":
            self.action_nav_up()
        elif event.button.id == "nav-home":
            self.action_nav_home()
        elif event.button.id == "nav-project":
            self.action_nav_project()

    def _start_git_flow(self, *, push: bool) -> None:
        doc_id = self._active_id()
        path = self._path_for(doc_id)
        if path is None:
            self.push_screen(
                PathDialog("Git操作の前に保存", str(self.root / "untitled.py")),
                lambda value: self._git_save_as_result(value, push),
            )
            return
        self.action_save()
        self._continue_git_flow(doc_id, push)

    def _git_save_as_result(self, value: str | None, push: bool) -> None:
        if not value:
            return
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.root / path
        doc_id = self._active_id()
        content = self._format_source(self._editor(doc_id).text, path)
        if self._write_document(doc_id, path, content):
            self._continue_git_flow(doc_id, push)

    def _continue_git_flow(self, doc_id: str, push: bool) -> None:
        path = self._path_for(doc_id)
        if path is None or self._editor(doc_id).text != self.documents[doc_id][1]:
            self.notify("保存に失敗したため、Git操作を中止しました。", severity="error")
            return
        errors = check_source(self._editor(doc_id).text, str(path))
        if errors:
            self.notify(
                "構文エラーのためGit操作を中止しました: " + "; ".join(errors),
                severity="error",
                timeout=8,
            )
            return
        action = "Commit + Push" if push else "Commit"
        self.push_screen(
            PathDialog(f"{action} コミットメッセージ"),
            lambda message: self._commit_with_reason(message, push),
        )

    def _commit_with_reason(self, message: str | None, push: bool) -> None:
        if not message:
            return
        try:
            subprocess.run(
                ["git", "-C", str(self.root), "add", "-A"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", str(self.root), "commit", "-m", message],
                check=True,
                capture_output=True,
                text=True,
            )
            if push:
                subprocess.run(
                    ["git", "-C", str(self.root), "push"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
        except FileNotFoundError:
            self.notify("Gitが見つからないか、PATHにありません。", severity="error")
        except subprocess.CalledProcessError as exc:
            details = (exc.stderr or exc.stdout or str(exc)).strip()
            self.notify(
                f"Git操作に失敗しました: {details}", severity="error", timeout=10
            )
        else:
            self.notify("Commit + Push 完了" if push else "Commit完了")


class ReplaceDialog(ModalScreen[tuple[str, str] | None]):
    def compose(self) -> ComposeResult:
        with Vertical(id="path-dialog"):
            yield Label("文字列を置換")
            yield Input(placeholder="検索文字列", id="replace-find")
            yield Input(placeholder="置換後", id="replace-with")
            with Horizontal():
                yield Button("すべて置換", variant="primary", id="replace-ok")
                yield Button("キャンセル", id="replace-cancel")

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "replace-ok":
            self.dismiss(
                (
                    self.query_one("#replace-find", Input).value,
                    self.query_one("#replace-with", Input).value,
                )
            )
        else:
            self.dismiss(None)


class ConfirmCloseDialog(ModalScreen[str | None]):
    def compose(self) -> ComposeResult:
        with Vertical(id="path-dialog"):
            yield Label("このタブに未保存の変更があります。")
            with Horizontal():
                yield Button("保存", variant="primary", id="close-save")
                yield Button("破棄", variant="error", id="close-discard")
                yield Button("キャンセル", id="close-cancel")

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(
            {"close-save": "save", "close-discard": "discard"}.get(event.button.id)
        )


class ConfirmExitDialog(ModalScreen[bool]):
    def compose(self) -> ComposeResult:
        with Vertical(id="path-dialog"):
            yield Label("未保存の変更があります。破棄して終了しますか？")
            with Horizontal():
                yield Button("破棄して終了", variant="error", id="exit-confirm")
                yield Button("キャンセル", id="exit-cancel")

    def on_mount(self) -> None:
        self.query_one("#exit-cancel", Button).focus()

    def on_key(self, event: Key) -> None:
        if event.key not in {"left", "right", "up", "down"}:
            return
        focused = self.focused
        target_id = (
            "exit-cancel"
            if focused and focused.id == "exit-confirm"
            else "exit-confirm"
        )
        self.query_one(f"#{target_id}", Button).focus()
        event.stop()
        event.prevent_default()

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "exit-confirm")


def main() -> None:
    import sys

    if sys.platform != "linux":
        raise SystemExit("PythonIDEはLinux専用です。")
    launch_dir = Path.cwd().resolve()
    arguments = [
        (
            Path(value).expanduser()
            if Path(value).expanduser().is_absolute()
            else launch_dir / Path(value).expanduser()
        ).resolve()
        for value in sys.argv[1:]
    ]
    if arguments and arguments[0].is_dir():
        root = arguments[0]
        files = [str(path) for path in arguments[1:]]
    elif arguments and not arguments[0].exists() and not arguments[0].suffix:
        root = arguments[0]
        files = []
    elif arguments:
        root = arguments[0].parent
        files = [str(path) for path in arguments]
    else:
        root = launch_dir
        files = []
    if not root.is_dir():
        raise SystemExit(f"プロジェクトディレクトリがありません: {root}")
    for filename in files:
        if not Path(filename).parent.is_dir():
            raise SystemExit(
                f"ファイルの親ディレクトリがありません: {Path(filename).parent}"
            )
    PyEditor(root=root, files=files).run()
