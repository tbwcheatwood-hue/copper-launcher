"""Dataclass schema validation and (de)serialization for launcher config."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .catalog import clone_builtin, make_custom_app
from .constants import (
    LAUNCH_GAP_SEC,
    TELEMETRY_INTERVAL_MS,
    VERIFY_TIMEOUT_SEC,
)

VALID_VERIFY = {"process", "process_or_port", "http"}

VALID_FAILURE_ACTIONS = {"abort", "continue", "notify", "retry", "default"}
VALID_FAILURE_EXHAUSTED = {"abort", "continue", "notify"}
READINESS_TYPES = {
    "tcp": "tcp",
    "port": "tcp",
    "port_open": "tcp",
    "tcp_port": "tcp",
    "http": "http",
    "http_ok": "http",
    "http_health": "http",
    "process": "process",
    "process_alive": "process",
    "pid": "process",
    "stdout": "regex",
    "stdout_regex": "regex",
    "regex": "regex",
    "regex_match": "regex",
}
CONDITION_TYPES = {
    "port_open": "port_open",
    "tcp": "port_open",
    "tcp_port": "port_open",
    "http_ok": "http_ok",
    "http": "http_ok",
    "http_health": "http_ok",
    "process_running": "process_running",
    "process": "process_running",
    "command_exists": "command_exists",
    "command": "command_exists",
    "env": "env",
}

# Fields that belong to the runtime app dictionary. Any other key found in a
# saved entry is treated as an extension field (readiness gates, retry policy,
# parallel groups, ...) and preserved across load/save.
STANDARD_APP_KEYS = {
    "key",
    "name",
    "short",
    "mark",
    "process_label",
    "detail",
    "verify",
    "port",
    "alt_ports",
    "http_path",
    "basenames",
    "cmd_contains",
    "cmd_excludes",
    "timeout",
    "custom",
    "command",
    "icon",
}


class ConfigError(ValueError):
    """A config file could not be read or written."""


class SchemaError(ConfigError):
    """Config data does not match the expected schema."""


def _as_port(value: Any, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise SchemaError(f"{field_name} must be a port number, not a boolean")
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise SchemaError(f"{field_name} must be a number from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise SchemaError(f"{field_name} must be a number from 1 to 65535")
    return port


def _as_str(value: Any, field_name: str, *, required: bool = False, default: str = "") -> str:
    if value is None:
        if required:
            raise SchemaError(f"{field_name} is required")
        return default
    if not isinstance(value, str):
        raise SchemaError(f"{field_name} must be text")
    if required and not value.strip():
        raise SchemaError(f"{field_name} is required")
    return value


def _as_str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SchemaError(f"{field_name} must be a list of text values")
    result: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise SchemaError(f"{field_name} must be a list of text values")
        result.append(entry)
    return result


def _as_timeout(value: Any, field_name: str = "timeout") -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaError(f"{field_name} must be a positive number of seconds")
    if value <= 0:
        raise SchemaError(f"{field_name} must be a positive number of seconds")
    return value


def _validate_readiness_field(value: Any, *, app_port: int | None = None) -> None:
    if value is None:
        return
    if isinstance(value, (str, int, float, bool)):
        raise SchemaError("readiness must be a list of gate objects or one gate object")
    entries = value if isinstance(value, list) else [value]
    if not entries:
        return
    for entry in entries:
        if not isinstance(entry, dict):
            raise SchemaError("Each readiness gate must be an object")
        kind_raw = entry.get("type", entry.get("kind"))
        if not isinstance(kind_raw, str) or kind_raw.strip().lower() not in READINESS_TYPES:
            raise SchemaError(
                "readiness gate type must be tcp, http, process or stdout_regex"
            )
        kind = READINESS_TYPES[kind_raw.strip().lower()]
        if "timeout" in entry and entry["timeout"] is not None:
            _as_timeout(entry["timeout"], "readiness timeout")
        if kind in {"tcp", "http"}:
            gate_port = entry.get("port", app_port)
            if gate_port is None:
                raise SchemaError("readiness gate requires a port")
            _as_port(gate_port, "readiness port")
            host = entry.get("host")
            if host is not None and (not isinstance(host, str) or not host.strip()):
                raise SchemaError("readiness host must be text")
            if kind == "http":
                path = entry.get("path")
                if path is not None and (not isinstance(path, str) or not path.strip()):
                    raise SchemaError("readiness path must be text")
        elif kind == "process":
            pid = entry.get("pid")
            if pid is not None and (
                isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
            ):
                raise SchemaError("readiness pid must be a positive integer")
            name = entry.get("name", entry.get("process"))
            if name is not None and (not isinstance(name, str) or not name.strip()):
                raise SchemaError("readiness process name must be text")
        else:
            pattern = entry.get("pattern", entry.get("regex"))
            if not isinstance(pattern, str) or not pattern:
                raise SchemaError("stdout regex readiness gate requires a pattern")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise SchemaError(f"Invalid readiness regex: {exc}") from None


def _validate_on_failure_field(value: Any) -> None:
    if value is None:
        return
    if isinstance(value, str):
        action = value.strip().lower()
        if action not in VALID_FAILURE_ACTIONS:
            raise SchemaError(
                "on_failure must be one of: abort, continue, notify, retry"
            )
        return
    if not isinstance(value, dict):
        raise SchemaError("on_failure must be a policy name or an object")
    action_raw = value.get("action", value.get("policy", value.get("type")))
    if action_raw is None:
        action = "retry" if ("max_attempts" in value or "backoff_sec" in value) else "abort"
    else:
        if not isinstance(action_raw, str):
            raise SchemaError("on_failure action must be text")
        action = action_raw.strip().lower()
    if action not in VALID_FAILURE_ACTIONS:
        raise SchemaError("on_failure action must be one of: abort, continue, notify, retry")
    if "max_attempts" in value:
        attempts = value["max_attempts"]
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise SchemaError("on_failure max_attempts must be a positive integer")
    if "backoff_sec" in value:
        backoff = value["backoff_sec"]
        if isinstance(backoff, bool) or not isinstance(backoff, (int, float)) or backoff < 0:
            raise SchemaError("on_failure backoff_sec must be a non-negative number")
    exhausted = value.get("on_exhausted", value.get("then", value.get("fallback")))
    if exhausted is not None and (
        not isinstance(exhausted, str)
        or exhausted.strip().lower() not in VALID_FAILURE_EXHAUSTED
    ):
        raise SchemaError("on_failure on_exhausted must be abort, continue or notify")


def _validate_condition_field(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise SchemaError("condition must be an object")
    kind_raw = value.get("type", value.get("kind"))
    if not isinstance(kind_raw, str) or kind_raw.strip().lower() not in CONDITION_TYPES:
        raise SchemaError(
            "condition type must be port_open, http_ok, process_running, "
            "command_exists or env"
        )
    kind = CONDITION_TYPES[kind_raw.strip().lower()]
    if kind in {"port_open", "http_ok"}:
        if value.get("port") is None:
            raise SchemaError("condition requires a port")
        _as_port(value.get("port"), "condition port")
        path = value.get("path")
        if kind == "http_ok" and path is not None and (
            not isinstance(path, str) or not path.strip()
        ):
            raise SchemaError("condition path must be text")
    elif kind == "process_running":
        app_key = value.get("app")
        process_name = value.get("process", value.get("name"))
        if app_key is None and process_name is None:
            raise SchemaError("process_running condition needs an app key or process name")
        if app_key is not None and (not isinstance(app_key, str) or not app_key.strip()):
            raise SchemaError("process_running app must be text")
        if process_name is not None and (
            not isinstance(process_name, str) or not process_name.strip()
        ):
            raise SchemaError("process_running process must be text")
    elif kind == "command_exists":
        command = value.get("command")
        if not isinstance(command, str) or not command.strip():
            raise SchemaError("command_exists condition needs a command")
    elif kind == "env":
        name = value.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SchemaError("env condition needs a variable name")
        equals = value.get("equals")
        if equals is not None and not isinstance(equals, str):
            raise SchemaError("env condition equals must be text")


def validate_extension_fields(extras: dict, *, app_port: int | None = None, key: str | None = None) -> None:
    """Validate known execution extension fields while keeping unknown keys."""
    if "readiness" in extras:
        _validate_readiness_field(extras["readiness"], app_port=app_port)
    if "on_failure" in extras:
        _validate_on_failure_field(extras["on_failure"])
    if "condition" in extras:
        _validate_condition_field(extras["condition"])
    if "when" in extras:
        _validate_condition_field(extras["when"])
    if "stage" in extras and extras["stage"] is not None:
        stage = extras["stage"]
        if isinstance(stage, bool) or not (
            isinstance(stage, int) or (isinstance(stage, str) and stage.strip())
        ):
            raise SchemaError("stage must be an integer or non-empty text")
    if "depends_on" in extras and extras["depends_on"] is not None:
        depends = extras["depends_on"]
        if not isinstance(depends, list):
            raise SchemaError("depends_on must be a list of step keys")
        for entry in depends:
            if not isinstance(entry, str) or not entry.strip():
                raise SchemaError("depends_on entries must be non-empty step keys")
        if key is not None and key in depends:
            raise SchemaError(f"Step '{key}' must not depend on itself")


@dataclass
class SequenceEntry:
    """Validated full runtime description of one program in the lineup."""

    key: str
    name: str
    short: str = ""
    mark: str = ""
    process_label: str = ""
    detail: str = ""
    verify: str = "process"
    port: int | None = None
    alt_ports: list[int] = field(default_factory=list)
    http_path: str | None = None
    basenames: list[str] = field(default_factory=list)
    cmd_contains: list[str] = field(default_factory=list)
    cmd_excludes: list[str] = field(default_factory=list)
    timeout: int | float = VERIFY_TIMEOUT_SEC
    custom: bool = False
    command: str | None = None
    icon: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _as_str(self.key, "key", required=True)
        _as_str(self.name, "name", required=True)
        self.short = _as_str(self.short, "short", default=self.name[:10])
        self.mark = _as_str(self.mark, "mark", default=self.name[:2].upper())
        self.process_label = _as_str(
            self.process_label, "process_label", default=self.short or self.name
        )
        self.detail = _as_str(self.detail, "detail", default="")
        if self.verify not in VALID_VERIFY:
            raise SchemaError(f"verify must be one of: {', '.join(sorted(VALID_VERIFY))}")
        self.port = _as_port(self.port, "port")
        if self.alt_ports is None:
            self.alt_ports = []
        if not isinstance(self.alt_ports, list):
            raise SchemaError("alt_ports must be a list of port numbers")
        self.alt_ports = [_as_port(p, "alt_ports") for p in self.alt_ports if p is not None]
        if self.http_path is not None:
            self.http_path = _as_str(self.http_path, "http_path")
        self.basenames = _as_str_list(self.basenames, "basenames")
        self.cmd_contains = _as_str_list(self.cmd_contains, "cmd_contains")
        self.cmd_excludes = _as_str_list(self.cmd_excludes, "cmd_excludes")
        self.timeout = _as_timeout(self.timeout)
        if not isinstance(self.custom, bool):
            raise SchemaError("custom must be true or false")
        if self.custom:
            self.command = _as_str(self.command, "command", required=True)
        elif self.command is not None:
            self.command = _as_str(self.command, "command")
        self.icon = _as_str(self.icon, "icon")
        if not isinstance(self.extras, dict):
            raise SchemaError("extras must be an object")
        validate_extension_fields(self.extras, app_port=self.port, key=self.key)

    def to_app_dict(self) -> dict:
        from .catalog import _app

        app = _app(
            self.key,
            self.name,
            self.short,
            self.mark,
            self.process_label,
            self.verify,
            port=self.port,
            alt_ports=self.alt_ports,
            http_path=self.http_path,
            basenames=self.basenames,
            cmd_contains=self.cmd_contains,
            cmd_excludes=self.cmd_excludes,
            timeout=self.timeout,
        )
        app["detail"] = self.detail or app["detail"]
        if self.custom:
            app["custom"] = True
            app["command"] = self.command or ""
        if self.icon:
            app["icon"] = self.icon
        for key, value in self.extras.items():
            app[key] = value
        return app

    @classmethod
    def from_dict(cls, data: dict) -> SequenceEntry:
        if not isinstance(data, dict):
            raise SchemaError("Sequence entry must be an object")
        extras = {k: v for k, v in data.items() if k not in STANDARD_APP_KEYS}
        custom = data.get("custom", False)
        if not isinstance(custom, bool):
            raise SchemaError("custom must be true or false")
        timeout = data.get("timeout", VERIFY_TIMEOUT_SEC)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise SchemaError("timeout must be a positive number of seconds")
        return cls(
            key=data.get("key", ""),
            name=data.get("name", ""),
            short=data.get("short", ""),
            mark=data.get("mark", ""),
            process_label=data.get("process_label", data.get("process", "")),
            detail=data.get("detail", ""),
            verify=data.get("verify", "process"),
            port=data.get("port"),
            alt_ports=data.get("alt_ports", []),
            http_path=data.get("http_path"),
            basenames=data.get("basenames", []),
            cmd_contains=data.get("cmd_contains", []),
            cmd_excludes=data.get("cmd_excludes", []),
            timeout=timeout,
            custom=custom,
            command=data.get("command"),
            icon=data.get("icon", ""),
            extras=extras,
        )

    @classmethod
    def from_app(cls, app: dict) -> SequenceEntry:
        return cls.from_dict(app)


@dataclass
class AppSettings:
    """Validated runtime settings (defaults preserve the historical behavior)."""

    stop_on_failure: bool = False
    launch_gap_sec: float = float(LAUNCH_GAP_SEC)
    telemetry_interval_ms: int = TELEMETRY_INTERVAL_MS

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.stop_on_failure, bool):
            raise SchemaError("stop_on_failure must be true or false")
        if isinstance(self.launch_gap_sec, bool) or not isinstance(
            self.launch_gap_sec, (int, float)
        ):
            raise SchemaError("launch_gap_sec must be a non-negative number")
        if self.launch_gap_sec < 0:
            raise SchemaError("launch_gap_sec must be a non-negative number")
        if isinstance(self.telemetry_interval_ms, bool) or not isinstance(
            self.telemetry_interval_ms, int
        ):
            raise SchemaError("telemetry_interval_ms must be a positive integer")
        if self.telemetry_interval_ms <= 0:
            raise SchemaError("telemetry_interval_ms must be a positive integer")

    @classmethod
    def from_dict(cls, data: dict) -> AppSettings:
        if not isinstance(data, dict):
            raise SchemaError("Settings must be an object")
        return cls(
            stop_on_failure=data.get("stop_on_failure", False),
            launch_gap_sec=data.get("launch_gap_sec", float(LAUNCH_GAP_SEC)),
            telemetry_interval_ms=data.get("telemetry_interval_ms", TELEMETRY_INTERVAL_MS),
        )

    def to_dict(self) -> dict:
        return {
            "stop_on_failure": self.stop_on_failure,
            "launch_gap_sec": self.launch_gap_sec,
            "telemetry_interval_ms": self.telemetry_interval_ms,
        }


def validate_sequence_entry(item: Any) -> dict:
    """Validate one saved sequence entry and return a normalized copy."""
    if not isinstance(item, dict):
        raise SchemaError("Each sequence entry must be an object")
    key = _as_str(item.get("key"), "key", required=True)
    custom = item.get("custom", False)
    if not isinstance(custom, bool):
        raise SchemaError("custom must be true or false")
    normalized: dict[str, Any] = dict(item)
    normalized["key"] = key
    normalized["custom"] = custom

    if custom:
        normalized["name"] = _as_str(item.get("name"), "name", required=True)
        normalized["command"] = _as_str(item.get("command"), "command", required=True)
        normalized["process"] = _as_str(item.get("process"), "process")
        verify = item.get("verify", "process")
        if verify not in VALID_VERIFY:
            raise SchemaError(f"verify must be one of: {', '.join(sorted(VALID_VERIFY))}")
        normalized["verify"] = verify
        port = _as_port(item.get("port"), "port")
        if verify != "process" and port is None:
            raise SchemaError("Process-or-port and HTTP checks need a port")
        normalized["port"] = port
        normalized["http_path"] = _as_str(item.get("http_path"), "http_path")
        if "icon" in item:
            normalized["icon"] = _as_str(item["icon"], "icon")
    else:
        if "name" in item:
            normalized["name"] = _as_str(item["name"], "name", required=True)
        if "verify" in item:
            verify = item["verify"]
            if verify not in VALID_VERIFY:
                raise SchemaError(f"verify must be one of: {', '.join(sorted(VALID_VERIFY))}")
            normalized["verify"] = verify
        if "port" in item:
            normalized["port"] = _as_port(item["port"], "port")
        if "http_path" in item and item["http_path"] is not None:
            normalized["http_path"] = _as_str(item["http_path"], "http_path")
        if "icon" in item:
            normalized["icon"] = _as_str(item["icon"], "icon")

    if "timeout" in item:
        normalized["timeout"] = _as_timeout(item["timeout"])
    if "alt_ports" in item:
        alt_ports = item["alt_ports"]
        if not isinstance(alt_ports, list):
            raise SchemaError("alt_ports must be a list of port numbers")
        normalized["alt_ports"] = [_as_port(p, "alt_ports") for p in alt_ports if p is not None]
    for list_field in ("basenames", "cmd_contains", "cmd_excludes"):
        if list_field in item:
            normalized[list_field] = _as_str_list(item[list_field], list_field)
    if "process_label" in item:
        normalized["process_label"] = _as_str(item["process_label"], "process_label")
    if "short" in item:
        normalized["short"] = _as_str(item["short"], "short")
    if "mark" in item:
        normalized["mark"] = _as_str(item["mark"], "mark")
    if "detail" in item:
        normalized["detail"] = _as_str(item["detail"], "detail")
    extend_extras = {key: item[key] for key in item if key not in STANDARD_APP_KEYS}
    validate_extension_fields(
        extend_extras,
        app_port=normalized.get("port"),
        key=normalized["key"],
    )
    return normalized


def validate_sequence(raw: Any) -> list[dict]:
    """Strictly validate and deserialize a saved sequence payload."""
    return deserialize_sequence(raw, strict=True)


def _extract_items(raw: Any) -> list[Any]:
    if isinstance(raw, dict):
        if isinstance(raw.get("steps"), list):
            return raw["steps"]
        if isinstance(raw.get("sequence"), list):
            return raw["sequence"]
        raise SchemaError("Config must be a list of sequence entries or an object with 'steps'")
    if isinstance(raw, list):
        return raw
    raise SchemaError("Config must be a list of sequence entries")


def deserialize_sequence(
    raw: Any,
    *,
    strict: bool = False,
    on_warning=None,
) -> list[dict]:
    """Turn a saved payload into runtime app dictionaries.

    Built-in entries are cloned from the catalog. Custom entries are rebuilt
    through :func:`make_custom_app`. Extension fields are preserved.
    """
    items = _extract_items(raw)
    loaded: list[dict] = []
    seen: set[str] = set()

    def warn(message: str) -> None:
        if on_warning is not None:
            on_warning(message)

    for position, item in enumerate(items, start=1):
        try:
            normalized = validate_sequence_entry(item)
        except SchemaError as exc:
            if strict:
                raise SchemaError(f"Entry {position}: {exc}") from None
            warn(f"Skipping invalid sequence entry {position}: {exc}")
            continue

        if normalized.get("custom"):
            app = make_custom_app(
                name=normalized["name"],
                command=normalized["command"],
                process=normalized.get("process", ""),
                port=normalized.get("port"),
                verify=normalized.get("verify", "process"),
                http_path=normalized.get("http_path", ""),
                icon=normalized.get("icon", ""),
                key=normalized["key"],
            )
            _apply_entry_overrides(app, normalized)
            loaded.append(app)
            continue

        key = normalized["key"]
        if key in seen:
            continue
        builtin = clone_builtin(key)
        if builtin is None:
            message = f"Unknown built-in program '{key}' in sequence"
            if strict:
                raise SchemaError(message)
            warn(message + " — skipped.")
            continue
        _apply_entry_overrides(builtin, normalized)
        seen.add(key)
        loaded.append(builtin)

    return loaded


def _apply_entry_overrides(app: dict, normalized: dict) -> None:
    """Copy validated and extension fields from a saved entry onto an app dict."""
    custom_core = {"name", "command", "process", "verify", "port", "http_path", "icon"}
    for key, value in normalized.items():
        if key in {"key", "custom"}:
            continue
        if key not in STANDARD_APP_KEYS:
            app[key] = value
            continue
        if app.get("custom") and key in custom_core:
            # make_custom_app already applied these for custom entries.
            continue
        if key == "process":
            app["process_label"] = value
        elif key == "command":
            if app.get("custom"):
                app["command"] = value
        else:
            app[key] = value


def serialize_sequence(items: list[dict]) -> list[dict]:
    """Serialize runtime app dictionaries in the historical sequence.json shape."""
    payload: list[dict] = []
    for app in items:
        if app.get("custom"):
            entry: dict[str, Any] = {
                "key": app["key"],
                "custom": True,
                "name": app.get("name", "Program"),
                "command": app.get("command", ""),
                "process": app.get("process_label", ""),
                "port": app.get("port"),
                "verify": app.get("verify", "process"),
                "http_path": app.get("http_path") or "",
            }
        else:
            entry = {"key": app["key"]}
        if app.get("icon"):
            entry["icon"] = app["icon"]
        for key, value in app.items():
            if key in STANDARD_APP_KEYS:
                continue
            entry[key] = value
        payload.append(entry)
    return payload

