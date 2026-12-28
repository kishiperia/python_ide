# Repository Guidelines

## Project Structure & Module Organization

The implementation lives in `src/pyeditor/`: `app.py` contains the Textual UI and editor actions, `terminal.py` owns PTY and run processes, `config.py` loads TOML settings, and `language.py` contains standard-library source helpers. `pyeditor-spec-v1.1.md` is the feature specification. Keep new modules grouped by responsibility and put tests in a top-level `tests/` directory.

## Build, Test, and Development Commands

Create a virtual environment, install with `python -m pip install -e .`, and launch with `pyeditor [file.py ...]`. The specified runtime is Linux with Python 3.11 or newer. Dependencies are Textual and Black. Run the editor from the project directory so project configuration and file paths resolve as expected.

## Coding Style & Naming Conventions

Use Python with four spaces per indentation level and follow standard PEP 8 naming: `snake_case` for modules, functions, and variables; `PascalCase` for classes; and uppercase names for constants. Keep source UTF-8 and line endings LF. Format Python files with Black, honoring repository `pyproject.toml` settings when available. Favor the standard library for language services, parsing with `ast` and compiling with `compile()` as specified.

## Testing Guidelines

No test framework or tests are present yet, and no coverage threshold is established. Add focused tests in `tests/`, using descriptive `test_*.py` filenames and `test_*` function names. Cover save/format failures, tab state, configuration precedence, and PTY process handling. Document a selected test runner when one is introduced.

## Commit & Pull Request Guidelines

Git history is unavailable in this checkout, so an established commit convention cannot be inferred. Use short, imperative commit subjects (for example, `Add TOML configuration loading`). Pull requests should summarize behavior changes, link relevant issues when available, list validation performed, and include terminal screenshots for visible UI changes.

## Architecture & Scope

Follow the specification in `pyeditor-spec-v1.1.md`: Linux only, no external LSP, standard-library language analysis, PTY-backed integrated shell, and Black formatting. Keep the interactive shell separate from Python run processes, and preserve the editor's operation if a terminal process exits unexpectedly.

## Git
キリのいいタイミングでgitをcommitすること

# ドキュメント
会話の中で発生した仕様の変更点を`pyeditor-spec-v1.1.md`に適宜書き加えること

# ファイルを書き換える段階で
src/pyeditor/__pycache__を消してください。