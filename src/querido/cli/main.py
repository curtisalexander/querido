from __future__ import annotations

import importlib
import sys
from typing import Any

import typer
from typer.core import TyperGroup

from querido import _click as click
from querido._argv import hoist_format_flag, split_format_flag
from querido.cli._options import VALID_FORMATS

# ---------------------------------------------------------------------------
# Lazy subcommand loading
# ---------------------------------------------------------------------------
# Instead of importing every subcommand module at startup, we only import
# the module for the subcommand actually being invoked.  This avoids paying
# the import cost of every subcommand on every CLI call (including --help).

# Stable commands are organized by category for --help display. Each entry is
# (command_name, module_path, help_text).  The order here controls the
# order in the help output.
_STABLE_COMMAND_CATEGORIES: list[tuple[str, list[tuple[str, str, str]]]] = [
    (
        "Start Here",
        [
            ("catalog", "querido.cli.catalog", "Discover tables, columns, and row counts."),
            ("context", "querido.cli.context", "Understand one table in a single call."),
            ("metadata", "querido.cli.metadata", "Capture and read shared table knowledge."),
            ("query", "querido.cli.query", "Answer a question with ad-hoc SQL."),
            ("assert", "querido.cli.assert_cmd", "Assert conditions on query results."),
            (
                "quality",
                "querido.cli.quality",
                "Check stored constraints and describe data shape.",
            ),
            ("report", "querido.cli.report", "Generate a shareable HTML hand-off report."),
            (
                "bundle",
                "querido.cli.bundle",
                "Export, import, inspect, or diff knowledge bundles.",
            ),
        ],
    ),
    (
        "Investigate Deeper",
        [
            ("inspect", "querido.cli.inspect", "Inspect table structure."),
            ("preview", "querido.cli.preview", "Preview rows from a table."),
            ("profile", "querido.cli.profile", "Profile table data."),
            ("dist", "querido.cli.dist", "Column distribution visualization."),
            ("values", "querido.cli.values", "Show distinct values for a column."),
            (
                "freshness",
                "querido.cli.freshness",
                "Detect timestamp columns and summarize recency.",
            ),
            ("diff", "querido.cli.diff", "Compare schemas between two tables."),
            ("joins", "querido.cli.joins", "Discover likely join keys between tables."),
            ("explain", "querido.cli.explain", "Show query execution plan (EXPLAIN)."),
            ("export", "querido.cli.export", "Export data to a file (csv, tsv, json, jsonl)."),
        ],
    ),
    (
        "Generate",
        [
            ("sql", "querido.cli.sql", "Generate SQL statements for a table."),
            ("template", "querido.cli.template", "Generate documentation templates for tables."),
            ("view-def", "querido.cli.view_def", "Show SQL definition of a view."),
        ],
    ),
    (
        "Setup",
        [
            ("config", "querido.cli.config", "Manage connections."),
            ("cache", "querido.cli.cache", "Manage local metadata cache."),
            ("agent", "querido.cli.agent", "Show or install coding-agent integration docs."),
            ("completion", "querido.cli.completion", "Generate shell completion scripts."),
        ],
    ),
    (
        "Snowflake",
        [
            (
                "snowflake",
                "querido.cli.snowflake",
                "Snowflake-specific commands (requires querido[snowflake]).",
            ),
        ],
    ),
    (
        "Interactive",
        [
            (
                "explore",
                "querido.cli.explore",
                "Interactive TUI (requires querido[tui]).",
            ),
        ],
    ),
    (
        "Learn",
        [
            (
                "tutorial",
                "querido.cli.tutorial",
                "Guided National Parks tutorial (requires querido[duckdb]).",
            ),
        ],
    ),
]

_EXPERIMENTAL_COMMANDS = [
    ("workflow", "querido.cli.workflow", "Unstable declarative workflow runner."),
    ("session", "querido.cli.session", "Unstable investigation session recorder."),
]

# ``overview`` remains an offline reference route, but is deliberately absent
# from root help and first steps so it does not compete with the core workflow.
_HIDDEN_COMMANDS = [
    ("overview", "querido.cli.overview", "Print the complete offline CLI reference."),
]


def command_categories() -> list[tuple[str, list[tuple[str, str, str]]]]:
    """Return the command map for the current experimental-mode setting."""
    from querido._experimental import experimental_enabled

    categories = list(_STABLE_COMMAND_CATEGORIES)
    if experimental_enabled():
        categories.append(("Experimental", _EXPERIMENTAL_COMMANDS))
    return categories


def _subcommands() -> dict[str, tuple[str, str]]:
    """Return invokable lazy commands for the current process environment."""
    commands = [command for _, category in command_categories() for command in category]
    commands.extend(_HIDDEN_COMMANDS)
    return {name: (module, help_text) for name, module, help_text in commands}


class LazyGroup(TyperGroup):
    """A Click Group that defers subcommand imports until actually needed."""

    def __init__(
        self,
        *args: Any,
        lazy_subcommands: dict[str, tuple[str, str]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._lazy_subcommands: dict[str, tuple[str, str]] = lazy_subcommands or {}
        self._command_categories: list[tuple[str, list[tuple[str, str, str]]]] = []

    # -- Click Group interface -----------------------------------------------

    def list_commands(self, ctx: click.Context) -> list[str]:
        """Return all command names (eager + lazy) sorted alphabetically."""
        base = super().list_commands(ctx)
        lazy = list(self._lazy_subcommands.keys())
        return sorted(set(base + lazy))

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        """Record the raw subcommand argv on the context before dispatch.

        The session recorder (installed by the root callback) reads this in
        its finalizer to persist the exact invocation to ``steps.jsonl``.
        """
        ctx.ensure_object(dict)
        ctx.obj["_raw_argv"] = list(args)
        return super().resolve_command(ctx, args)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        # Try eagerly-registered commands first (the @app.callback, etc.)
        cmd = super().get_command(ctx, cmd_name)
        if cmd is not None:
            return cmd

        if cmd_name not in self._lazy_subcommands:
            return None

        # Import the module and extract the Typer app
        module_path, _help = self._lazy_subcommands[cmd_name]
        mod = importlib.import_module(module_path)
        sub_app: typer.Typer = mod.app

        # Convert the Typer sub-app to a Click group and register it
        click_group = typer.main.get_group(sub_app)
        click_group.name = cmd_name
        self.add_command(click_group, cmd_name)
        return click_group

    def _get_help_text(self, ctx: click.Context, name: str) -> str:
        """Get help text for a command without importing it if possible."""
        cmd = super().get_command(ctx, name)
        if cmd is not None:
            return cmd.get_short_help_str(limit=80)
        if name in self._lazy_subcommands:
            _, help_text = self._lazy_subcommands[name]
            return help_text
        return ""

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """Show commands grouped by category."""
        if not self._command_categories:
            # Fallback to flat list if categories aren't configured
            return super().format_commands(ctx, formatter)

        for category, cmds in self._command_categories:
            rows = []
            for name, _mod, _help in cmds:
                help_text = self._get_help_text(ctx, name)
                rows.append((name, help_text))
            if rows:
                with formatter.section(f"{category} Commands"):
                    formatter.write_dl(rows)

        # Entry routes after the complete command map.
        formatter.write("\n")
        with formatter.section("First steps"):
            formatter.write_dl(
                [
                    ("qdo catalog -c ./data.db", "Start directly from a SQLite file."),
                    ("qdo context -c ./data.db -t TABLE", "Understand one table."),
                    (
                        "qdo agent install skill",
                        "Install provider-neutral coding-agent instructions.",
                    ),
                    ("qdo tutorial explore", "Walk the full loop with included data."),
                ]
            )


# ---------------------------------------------------------------------------
# Build the app
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="qdo",
    help=(
        "Agent-first data exploration CLI — accumulate understanding of your data so "
        "every subsequent investigation is sharper than the last."
    ),
    no_args_is_help=True,
    cls=LazyGroup,
    invoke_without_command=True,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
)

# Inject lazy subcommands into the underlying Click group.  Typer constructs
# the Click group at call-time via get_group(), so we register them via a
# callback that patches the group after Typer builds it.
_original_get_group = typer.main.get_group


def _patched_get_group(typer_app: typer.Typer, **kwargs: Any) -> TyperGroup:
    group = _original_get_group(typer_app, **kwargs)
    if isinstance(group, LazyGroup) and typer_app is app:
        group._lazy_subcommands = _subcommands()
        group._command_categories = command_categories()
    return group


typer.main.get_group = _patched_get_group  # type: ignore[assignment]


def _maybe_start_session(ctx: typer.Context) -> None:
    """Install session recording when both experimental env switches are set.

    The session records one JSONL step per CLI invocation into
    ``.qdo/sessions/<name>/``. The finalizer runs during context teardown so
    the step is recorded whether the command succeeds or fails.
    """
    from querido._experimental import experimental_enabled

    if not experimental_enabled():
        return

    from querido.cli._session_runtime import SessionRecorder
    from querido.core.session import active_session_name, iter_steps

    name = active_session_name()
    if not name:
        return

    ctx.ensure_object(dict)
    raw_argv = ctx.obj.get("_raw_argv") or sys.argv[1:]
    if raw_argv and raw_argv[0] == "session":
        return

    # Refuse a corrupt or future-format log before executing the command; a
    # v1 record must never be appended to a session this qdo cannot read.
    for _ in iter_steps(name):
        pass

    recorder = SessionRecorder(name=name, argv=[])
    recorder.start()

    def _finalize() -> None:
        raw_argv = ctx.obj.get("_raw_argv") or sys.argv[1:]
        recorder.argv = list(raw_argv)
        exc_info = sys.exc_info()
        exit_code = 0
        if exc_info[0] is not None:
            exc = exc_info[1]
            if isinstance(exc, SystemExit):
                code = exc.code
                exit_code = int(code) if isinstance(code, int) else 1
            elif isinstance(exc, (typer.Exit,)):
                exit_code = int(getattr(exc, "exit_code", 1) or 0)
            else:
                exit_code = 1
        recorder.stop(exit_code=exit_code)

    ctx.call_on_close(_finalize)


def version_callback(value: bool) -> None:
    if value:
        from querido import __version__

        print(f"qdo {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show version and exit.",
        callback=version_callback,
        is_eager=True,
    ),
    show_sql: bool = typer.Option(
        False,
        "--show-sql",
        help="Print rendered SQL to stderr before executing.",
    ),
    output_format: str | None = typer.Option(
        None,
        "--format",
        "-f",
        help=f"Output format: {', '.join(VALID_FORMATS)}.",
    ),
    debug: bool = typer.Option(
        False,
        "--debug",
        help="Enable debug logging to stderr.",
    ),
) -> None:
    """qdo — query, do. Data analysis from your terminal."""
    import os

    # ``no_args_is_help`` only fires on a fully-empty argv. Flags-but-no-subcommand
    # (e.g. ``qdo --show-sql``) would otherwise fall through and exit 0 without doing
    # anything. ``--version``/``-V`` is eager and has already raised Exit by now, so
    # it never reaches here. Show help and exit non-zero, matching no_args_is_help.
    if ctx.invoked_subcommand is None:
        from rich.console import Console

        Console(stderr=True).print(ctx.get_help())
        raise typer.Exit(code=2)

    _maybe_start_session(ctx)

    valid = set(VALID_FORMATS)

    # Resolve format: explicit --format > QDO_FORMAT env var > "rich"
    if output_format is None:
        env_fmt = os.environ.get("QDO_FORMAT", "").lower().strip()
        output_format = env_fmt if env_fmt in valid else "rich"

    if output_format not in valid:
        raise typer.BadParameter(f"--format must be one of: {', '.join(sorted(valid))}")
    ctx.ensure_object(dict)
    ctx.obj["show_sql"] = show_sql
    ctx.obj["format"] = output_format
    ctx.obj["debug"] = debug

    import logging

    logger = logging.getLogger("querido")
    # Reset handlers to avoid accumulation across CliRunner invocations in tests
    logger.handlers.clear()
    if debug:
        logger.setLevel(logging.DEBUG)
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[qdo] %(message)s"))
        logger.addHandler(handler)
    else:
        logger.setLevel(logging.WARNING)


def run() -> None:
    """Console-script entrypoint. Hoists `-f/--format` to the front of argv so
    it reaches the root callback regardless of where an agent placed it, then
    hands off to the Typer app.

    Also reconfigures stdout/stderr to UTF-8 with ``errors="replace"``. On
    Windows the default codec is ``cp1252`` — which can't encode the bullet
    characters and em dashes Rich emits — and any non-TTY invocation (pipe,
    redirect, subprocess) crashes with ``UnicodeEncodeError``. This bit us on
    Windows CI via ``session replay`` child processes; the fix is global so
    it also covers users piping qdo output into other tools.
    """
    import contextlib

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")
    sys.argv[1:] = hoist_format_flag(sys.argv[1:])
    if not _json_errors_requested(sys.argv[1:]):
        app()
        return

    try:
        result = app(standalone_mode=False)
    except click.ClickException as exc:
        from querido.cli._errors import _emit_structured_error

        _emit_structured_error(str(exc), "USAGE_ERROR", None, None, [])
        raise SystemExit(exc.exit_code) from None

    if isinstance(result, int):
        raise SystemExit(result)


def _json_errors_requested(argv: list[str]) -> bool:
    """Return whether parser-level failures should use the JSON error contract."""
    import os

    _, explicit = split_format_flag(argv)
    if explicit is not None:
        return explicit.lower() == "json"
    return os.environ.get("QDO_FORMAT", "").strip().lower() == "json"
