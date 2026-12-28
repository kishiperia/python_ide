"""Configuration loading for user and project settings."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Config:
    tab_size: int = 4
    insert_spaces: bool = True
    line_numbers: bool = True
    auto_indent: bool = True
    format_enabled: bool = True
    format_on_save: bool = True
    interpreter: str = "python3"
    shell: str = ""
    working_directory: str = "project"
    show_explorer: bool = True
    show_terminal: bool = True
    explorer_width: int = 25
    terminal_height: int = 30

    @classmethod
    def load(cls, root: Path) -> tuple["Config", list[str]]:
        """Load defaults, user settings, then project overrides."""
        values: dict[str, Any] = {}
        warnings: list[str] = []
        paths = [Path.home() / ".config/pyeditor/config.toml", root / ".pyeditor.toml"]
        for path in paths:
            if not path.is_file():
                continue
            try:
                with path.open("rb") as stream:
                    data = tomllib.load(stream)
                for section in ("editor", "python", "terminal", "ui"):
                    if isinstance(data.get(section), dict):
                        values.update(data[section])
                fmt = data.get("editor", {}).get("format", {})
                if isinstance(fmt, dict):
                    values.update(
                        {
                            "format_enabled": fmt.get("enabled", True),
                            "format_on_save": fmt.get("format_on_save", True),
                        }
                    )
            except (OSError, tomllib.TOMLDecodeError) as exc:
                warnings.append(f"{path}: {exc}")

        aliases = {
            "tab_size": "tab_size",
            "insert_spaces": "insert_spaces",
            "line_numbers": "line_numbers",
            "auto_indent": "auto_indent",
            "interpreter": "interpreter",
            "shell": "shell",
            "working_directory": "working_directory",
            "show_explorer": "show_explorer",
            "show_terminal": "show_terminal",
            "explorer_width": "explorer_width",
            "terminal_height": "terminal_height",
        }
        clean = {aliases[key]: value for key, value in values.items() if key in aliases}
        clean.update(
            {
                key: values[key]
                for key in ("format_enabled", "format_on_save")
                if key in values
            }
        )
        try:
            return cls(**clean), warnings
        except TypeError as exc:
            warnings.append(f"Invalid configuration value: {exc}")
            return cls(), warnings
