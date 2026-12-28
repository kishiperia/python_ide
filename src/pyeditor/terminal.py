"""PTY-backed shell and Python process output widget."""

from __future__ import annotations

import asyncio
import errno
import os
import pty
import re
import shlex
import signal
import subprocess
from pathlib import Path

from textual.app import ComposeResult
from textual.events import Click, Key, Resize
from textual.containers import Vertical
from textual.widgets import Input, RichLog, Static
from textual.containers import Horizontal


class ShellInput(Input):
    """Line editor for shell input with basic command history and interrupts."""

    def __init__(self, terminal: "TerminalPane", **kwargs):
        super().__init__(**kwargs)
        self.terminal = terminal

    async def _on_key(self, event: Key) -> None:
        if event.key in ("up", "down") and self.terminal.command_history:
            event.stop()
            event.prevent_default()
            self.terminal.history_index = max(
                0,
                min(
                    len(self.terminal.command_history),
                    self.terminal.history_index + (-1 if event.key == "up" else 1),
                ),
            )
            if self.terminal.history_index == len(self.terminal.command_history):
                self.value = ""
            else:
                self.value = self.terminal.command_history[self.terminal.history_index]
            self.cursor_position = len(self.value)
            return
        if event.key == "ctrl+c":
            event.stop()
            event.prevent_default()
            self.value = ""
            self.terminal.send_interrupt()
            return
        if event.key == "ctrl+l":
            event.stop()
            event.prevent_default()
            self.terminal.clear_output()
            return
        await super()._on_key(event)


class TerminalPane(Vertical):
    """A lightweight PTY console; interactive shell and run jobs are distinct."""

    def __init__(
        self, root: Path, shell: str = "", interpreter: str = "python3", **kwargs
    ):
        super().__init__(**kwargs)
        self.root = root
        self.shell = shell or os.environ.get("SHELL", "/bin/bash")
        self.interpreter = interpreter
        self.master_fd: int | None = None
        self.shell_process: subprocess.Popen | None = None
        self.run_process: subprocess.Popen | None = None
        self._reader_installed = False
        self.output_buffer = ""
        self.command_history: list[str] = []
        self.history_index = 0

    def compose(self) -> ComposeResult:
        yield RichLog(id="terminal-output", wrap=True, markup=False, highlight=False)
        with Horizontal(id="terminal-command-line"):
            yield Static("❯", id="terminal-prompt")
            yield ShellInput(
                self, placeholder="コマンドを入力してEnter", id="terminal-input"
            )

    @property
    def is_running(self) -> bool:
        return self.run_process is not None and self.run_process.poll() is None

    def on_click(self, event: Click) -> None:
        """Focus the input when any part of the terminal pane is clicked."""
        self.focus_input()

    def focus_input(self) -> None:
        try:
            self.query_one("#terminal-input", Input).focus()
        except Exception:
            pass

    def on_mount(self) -> None:
        self.start_shell()

    def start_shell(self) -> None:
        if self.shell_process and self.shell_process.poll() is None:
            return
        try:
            master, slave = pty.openpty()
            self.shell_process = subprocess.Popen(
                [self.shell, "-i"],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=self.root,
                start_new_session=True,
                close_fds=True,
                env={**os.environ, "PS1": "", "PROMPT": ""},
            )
            os.close(slave)
            os.set_blocking(master, False)
            self.master_fd = master
            asyncio.get_running_loop().add_reader(master, self._read_shell)
            self._reader_installed = True
            self.write_output(f"シェル起動: {self.shell}\n")
        except (OSError, ValueError) as exc:
            self.write_output(f"シェルを起動できません: {exc}\n")

    def _read_shell(self) -> None:
        if self.master_fd is None:
            return
        try:
            data = os.read(self.master_fd, 8192)
        except OSError as exc:
            if exc.errno not in (errno.EIO, errno.EBADF, errno.EAGAIN):
                self.write_output(f"PTY読み込みエラー: {exc}\n")
            return
        if data:
            self.write_output(data.decode("utf-8", errors="replace"))
        else:
            self.close_shell_fd()

    def close_shell_fd(self) -> None:
        if self.master_fd is not None:
            if self._reader_installed:
                try:
                    asyncio.get_running_loop().remove_reader(self.master_fd)
                except RuntimeError:
                    pass
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None
            self._reader_installed = False

    def write_output(self, text: str) -> None:
        try:
            # PTY output arrives in arbitrary chunks. Redraw the accumulated
            # stream so a prompt and its following text remain on one line.
            clean = re.sub(
                r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))", "", text
            )
            clean = clean.replace("\r\n", "\n").replace("\r", "\n")
            self.output_buffer = (self.output_buffer + clean)[-20000:]
            output = self.query_one("#terminal-output", RichLog)
            output.clear()
            output.write(self.output_buffer, scroll_end=True)
        except Exception:
            pass

    def clear_output(self) -> None:
        self.output_buffer = ""
        try:
            self.query_one("#terminal-output", RichLog).clear()
        except Exception:
            pass

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "terminal-input":
            return
        text = event.value
        event.input.value = ""
        if text.strip():
            self.command_history.append(text)
            self.command_history = self.command_history[-200:]
        self.history_index = len(self.command_history)
        if self.master_fd is not None:
            try:
                os.write(self.master_fd, text.encode() + b"\n")
            except OSError as exc:
                self.write_output(f"シェル入力エラー: {exc}\n")
        event.input.focus()

    def on_resize(self, event: Resize) -> None:
        self.set_terminal_size(
            max(1, event.size.width - 2), max(1, event.size.height - 3)
        )

    def run_file(self, path: Path) -> None:
        if self.run_process and self.run_process.poll() is None:
            self.stop_run()
        cwd = path.parent if path.is_absolute() else self.root
        try:
            self.run_process = subprocess.Popen(
                [self.interpreter, "-u", str(path.resolve())],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
            )
        except OSError as exc:
            self.write_output(f"ファイルを実行できません: {exc}\n")
            return

        process = self.run_process

        async def collect() -> None:
            if process.stdout is None:
                return
            captured_output: list[str] = []
            while True:
                line = await asyncio.to_thread(process.stdout.readline)
                if not line:
                    break
                captured_output.append(line)
                self.write_output(line.rstrip("\n"))
            code = await asyncio.to_thread(process.wait)
            self.write_output(f"\n[process exited: {code}]\n")
            callback = getattr(self.app, "python_run_finished", None)
            if callback is not None:
                callback(path, code, "".join(captured_output))

        self.write_output(f"\n❯ {shlex.join([self.interpreter, '-u', str(path)])}\n")
        self.run_worker = self.app.run_worker(
            collect(), name="python-run", exclusive=True
        )

    def stop_run(self) -> None:
        if self.run_process and self.run_process.poll() is None:
            try:
                os.killpg(self.run_process.pid, signal.SIGINT)
            except ProcessLookupError:
                pass

    def send_interrupt(self) -> None:
        if self.master_fd is not None:
            try:
                os.write(self.master_fd, b"\x03")
            except OSError:
                pass

    def set_terminal_size(self, columns: int, rows: int) -> None:
        if self.master_fd is None:
            return
        try:
            import fcntl
            import struct
            import termios

            fcntl.ioctl(
                self.master_fd,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", rows, columns, 0, 0),
            )
            if self.shell_process and self.shell_process.poll() is None:
                os.killpg(self.shell_process.pid, signal.SIGWINCH)
        except OSError:
            pass

    def on_unmount(self) -> None:
        self.close_shell_fd()
        for process in (self.shell_process, self.run_process):
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
