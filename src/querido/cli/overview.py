"""Hidden offline CLI reference route."""

from __future__ import annotations

from pathlib import Path

import typer

from querido.cli._errors import friendly_errors
from querido.cli._options import VALID_FORMATS

app = typer.Typer(help="Print the complete offline CLI reference.")


@app.callback(invoke_without_command=True)
@friendly_errors
def overview() -> None:
    """Print the packaged Markdown reference or live command metadata as JSON."""
    from querido.cli._pipeline import emit_json

    if emit_json("overview", _build_payload()):
        return

    docs = Path(__file__).resolve().parents[3] / "docs" / "cli-reference.md"
    if docs.exists():
        print(docs.read_text(), end="")
    else:
        _print_fallback()


def _print_fallback() -> None:
    """Print a minimal generated reference when repository docs are unavailable."""
    from querido import __version__
    from querido.cli.main import command_categories

    lines = [f"# qdo CLI Reference (v{__version__})", "", "## Commands", ""]
    for category, commands in command_categories():
        lines.extend((f"### {category}", "", "| Command | Purpose |", "|---|---|"))
        lines.extend(f"| `qdo {name}` | {help_text} |" for name, _module, help_text in commands)
        lines.append("")
    lines.extend(
        (
            "## Global options",
            "",
            f"`--format`, `-f`: {', '.join(VALID_FORMATS)}",
            "`--show-sql`: print rendered SQL to stderr",
            "`--debug`: enable debug logging to stderr",
            "`--version`, `-V`: show version",
        )
    )
    print("\n".join(lines))


def _introspect_command(name: str, module_path: str) -> dict:
    """Derive command metadata from the registered Typer application."""
    import importlib

    from typer.core import TyperOption

    sub_app: typer.Typer = importlib.import_module(module_path).app
    click_group = typer.main.get_group(sub_app)
    result: dict = {
        "name": name,
        "description": (click_group.help or "").split("\n", 1)[0].strip(),
    }

    options = [
        {
            "flag": ", ".join(param.opts),
            "required": param.required,
            "help": param.help or "",
        }
        for param in click_group.params
        if isinstance(param, TyperOption)
    ]
    if options:
        result["options"] = options

    subcommands = sorted(getattr(click_group, "commands", {}))
    if subcommands:
        result["subcommands"] = subcommands
    return result


def _build_payload() -> dict:
    """Build reference data solely from live command registration metadata."""
    from querido import __version__
    from querido.cli.main import command_categories

    commands = []
    for category, entries in command_categories():
        for name, module_path, help_text in entries:
            try:
                command = _introspect_command(name, module_path)
            except (AttributeError, ImportError, TypeError):
                command = {"name": name, "description": help_text}
            command["category"] = category
            commands.append(command)

    return {
        "version": __version__,
        "tool": "qdo",
        "description": (
            "Agent-first data exploration CLI that turns one-off investigation "
            "into reusable team knowledge."
        ),
        "commands": commands,
        "global_options": [
            {
                "flag": "-f, --format",
                "values": list(VALID_FORMATS),
                "default": "rich",
                "help": "Output format.",
            },
            {"flag": "--show-sql", "help": "Print rendered SQL to stderr."},
            {"flag": "--debug", "help": "Enable debug logging to stderr."},
            {"flag": "-V, --version", "help": "Show version and exit."},
        ],
        "experimental": {
            "enabled": any(category == "Experimental" for category, _ in command_categories()),
            "env_var": "QDO_EXPERIMENTAL",
            "compatibility": "No compatibility promise before 1.0.",
        },
    }
