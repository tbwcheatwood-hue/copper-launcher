"""Command line client for Copper Launcher.

The CLI drives a running Copper Launcher instance over its local Unix socket.
Run ``copper-launcher`` with no arguments (or with GUI flags such as
``--auto-start``/``--smoke``) to start the desktop app instead.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import __version__
from .core import ipc

GUI_FLAGS = {
    "--auto-start",
    "--smoke",
    "--background",
    "--minimize-to-tray",
    "--version",
    "-v",
}

DESCRIPTION = """\
Copper Launcher

Usage:
  copper-launcher [GUI_FLAGS]                 start the desktop app
  copper-launcher run [TARGET ...] [--profile NAME]
  copper-launcher stop <id>
  copper-launcher status [--json]
  copper-launcher profile [NAME]
  copper-launcher show
  copper-launcher doctor [--json]
  copper-launcher quit

Global options:
  --socket PATH   use a specific IPC socket
  --help, -h      show this help
  --version       show the version

TARGET is a step key, a step index, or a profile name. With no TARGET,
`run` launches the active sequence.
"""


def _extract_socket(args: list[str]) -> tuple[list[str], str | None]:
    """Pull ``--socket PATH``/``--socket=PATH`` out of argv so it works anywhere."""
    remaining: list[str] = []
    socket_arg: str | None = None
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--socket":
            if index + 1 < len(args):
                socket_arg = args[index + 1]
                index += 2
                continue
            remaining.append(arg)
            index += 1
            continue
        if arg.startswith("--socket="):
            socket_arg = arg.split("=", 1)[1]
            index += 1
            continue
        remaining.append(arg)
        index += 1
    return remaining, socket_arg


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copper-launcher",
        description="Control a running Copper Launcher instance over its local socket.",
        add_help=True,
    )
    parser.add_argument("--version", action="store_true", help="show version and exit")
    parser.add_argument("--socket", default=None, help="override the IPC socket path")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="run the active sequence, a step, or a profile")
    run.add_argument("targets", nargs="*", help="step key, step index, or profile name")
    run.add_argument("--profile", default=None, help="switch to a profile before running")
    run.add_argument("--dry-run", action="store_true", help="validate and preview without launching")

    stop = sub.add_parser("stop", help="stop a running step or the whole sequence")
    stop.add_argument("id", help="step key, step index, or 'all'")

    status = sub.add_parser("status", help="show launcher status")
    status.add_argument("--json", action="store_true", help="print raw JSON")

    profile = sub.add_parser("profile", help="switch profile or show the active one")
    profile.add_argument("name", nargs="?", default=None, help="profile name")

    sub.add_parser("show", help="show and focus the launcher window")
    doctor = sub.add_parser("doctor", help="check local installation and desktop integration")
    doctor.add_argument("--json", action="store_true", help="print the checks as JSON")
    sub.add_parser("quit", help="quit the running launcher")
    return parser


def _format_status(result: Any) -> str:
    if not isinstance(result, dict):
        return str(result)
    lines: list[str] = []
    lines.append(f"Copper Launcher (pid {result.get('pid', '?')})")
    active = result.get("active_profile")
    if active:
        lines.append(f"Active profile: {active}")
    profiles = result.get("profiles")
    if profiles:
        lines.append("Profiles: " + ", ".join(str(name) for name in profiles))
    state = result.get("state") or ("busy" if result.get("running") else "idle")
    lines.append(f"State: {state}")
    sequence = result.get("sequence")
    if isinstance(sequence, list) and sequence:
        lines.append("Sequence:")
        for item in sequence:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("key") or "?"
            key = item.get("key", "")
            status = item.get("status", "unknown")
            marker = "*" if item.get("running") else " "
            label = f"{name} ({key})" if key else str(name)
            lines.append(f"  [{marker}] {label}: {status}")
    else:
        lines.append("Sequence: (empty)")
    pinned = result.get("pinned")
    if pinned:
        lines.append("Pinned: " + ", ".join(str(item) for item in pinned))
    return "\n".join(lines)


def _print_response(response: dict, *, as_json: bool = False) -> int:
    if not response.get("ok"):
        error = response.get("error") or "command failed"
        sys.stderr.write(f"copper-launcher: {error}\n")
        return 1
    result = response.get("result")
    if as_json:
        print(json.dumps(result, indent=2, default=str))
        return 0
    if isinstance(result, dict):
        message = result.get("message")
        if message:
            print(message)
        elif "error" in result and result.get("error"):
            sys.stderr.write(f"copper-launcher: {result['error']}\n")
            return 1
        else:
            print(json.dumps(result, indent=2, default=str))
    elif result is not None:
        print(result)
    return 0


def _dispatch_client(command: str, args: argparse.Namespace, socket_override: str | None) -> int:
    params: dict[str, Any] = {}
    as_json = False
    if command == "run":
        targets = list(args.targets or [])
        if args.profile:
            params["profile"] = args.profile
        if targets:
            params["sequence"] = targets
        if getattr(args, "dry_run", False):
            params["dry_run"] = True
    elif command == "stop":
        params["id"] = args.id
    elif command == "status":
        as_json = bool(getattr(args, "json", False))
    elif command == "profile":
        if args.name:
            params["name"] = args.name
        else:
            command = "status"
            as_json = False
    try:
        response = ipc.send_request(
            command,
            socket_path=socket_override,
            **params,
        )
    except ipc.IPCError as exc:
        sys.stderr.write(f"copper-launcher: {exc}\n")
        return 1
    if command == "status" and response.get("ok") and not as_json:
        print(_format_status(response.get("result")))
        return 0
    return _print_response(response, as_json=as_json)


def _delegate_gui(args: list[str]) -> int:
    from . import app as app_module

    return app_module.main(args)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        return _delegate_gui([])
    if raw[0] in GUI_FLAGS:
        return _delegate_gui(raw)
    # `--help`/`-h` alone prints CLI help without importing Qt.
    args, socket_override = _extract_socket(raw)
    if not args:
        return _delegate_gui([])
    parser = _build_parser()
    try:
        parsed = parser.parse_args(args)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 0
    if parsed.version:
        print(f"Copper Launcher {__version__}")
        return 0
    if not parsed.command:
        parser.print_help()
        return 0
    if parsed.command == "doctor":
        from .doctor import run_doctor

        return run_doctor(as_json=bool(getattr(parsed, "json", False)))
    override = socket_override or parsed.socket
    return _dispatch_client(parsed.command, parsed, override)


if __name__ == "__main__":
    raise SystemExit(main())
