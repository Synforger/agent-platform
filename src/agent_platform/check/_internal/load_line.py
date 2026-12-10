"""Say what is wrong with the shape of the load line (load-line.toml with a machine's own laid over it).

Called by check with the tables the manifest read; it reads no file. The tools that hold back heavy runs read the
files themselves, so a wrong key here would reach them unseen: every table and key is closed.
"""
NUMBER = "a number"
WHOLE = "a whole number"
TIER = "a tier folder (a relative path such as projects/AP)"
# The memory pressure levels macOS reports in kern.memorystatus_vm_pressure_level.
PRESSURE_LEVELS = (1, 2, 4)

# Every table and key of the load line, with the kind of value each holds. Every value is above 0.
SHAPE: dict[str, dict[str, str]] = {
    "line": {"tab_ratio": NUMBER, "tab_exit_ratio": NUMBER, "pressure_stop": WHOLE},
    "bundles": {"cpu_percent": NUMBER, "age_minutes": WHOLE, "notify_minutes": WHOLE},
    "hook": {"note_minutes": WHOLE, "stale_minutes": WHOLE},
    "wake": {"interval_minutes": WHOLE},
    "notify": {"platform_tier": TIER},
}


def problems(tables: dict[str, dict]) -> list[str]:
    """One line per thing wrong with the load line; none when neither file is there, since then nothing is held back."""
    if not tables:
        return []
    found = [f"load line: [{name}] is not a table of the load line" for name in tables if name not in SHAPE]
    for name, keys in SHAPE.items():
        table = tables.get(name)
        if table is None:
            found.append(f"load line: [{name}] missing")
            continue
        if not isinstance(table, dict):
            found.append(f"load line: [{name}] is {_kind(table)}, want a table")
            continue
        found += [f"load line: [{name}] {key} is not a key of the load line" for key in table if key not in keys]
        for key, kind in keys.items():
            found += _value_problems(name, key, kind, table)
    line = tables.get("line")
    if isinstance(line, dict) and _is_number(line.get("tab_ratio")) and _is_number(line.get("tab_exit_ratio")) \
            and line["tab_exit_ratio"] >= line["tab_ratio"]:
        found.append(f"load line: [line] tab_exit_ratio {line['tab_exit_ratio']} is not below tab_ratio {line['tab_ratio']} "
                     f"(the state would not settle between the two lines)")
    return found


def _value_problems(name: str, key: str, kind: str, table: dict) -> list[str]:
    """What is wrong with one key's value: missing, of another kind, not above 0, a pressure macOS never reports, or not a tier's folder."""
    where = f"load line: [{name}] {key}"
    if key not in table:
        return [f"{where} missing"]
    value = table[key]
    if kind == TIER:
        return [] if _is_tier(value) else [f"{where} is {_kind(value)}, want {kind}"]
    is_kind = _is_number(value) if kind == NUMBER else _is_whole(value)
    if not is_kind:
        return [f"{where} is {_kind(value)}, want {kind}"]
    if key == "pressure_stop" and value not in PRESSURE_LEVELS:
        return [f"{where} {value}, want 1, 2 or 4 (the levels macOS reports: normal, warn, critical)"]
    if value <= 0:
        return [f"{where} {value}, want one above 0"]
    return []


def _is_number(value: object) -> bool:
    """Whether a TOML value is an integer or a float (a boolean is neither)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_tier(value: object) -> bool:
    """Whether a TOML value names a tier's folder from the agent's folder: not empty, not absolute, no `..`, no slash at an end."""
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def _is_whole(value: object) -> bool:
    """Whether a TOML value is an integer (a boolean is not)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _kind(value: object) -> str:
    """How a TOML value's kind is named in a problem line."""
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, float):
        return f"a float ({value})"
    if isinstance(value, int):
        return f"an integer ({value})"
    if isinstance(value, str):
        return f"a string ({value!r})"
    if isinstance(value, dict):
        return "a table"
    if isinstance(value, list):
        return "an array"
    return type(value).__name__
