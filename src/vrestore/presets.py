"""Loading presets, merging overrides and validating the result."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import platformdirs
import yaml
from pydantic import ValidationError

from vrestore.config import PipelineConfig
from vrestore.errors import ConfigError

BUILTIN_PRESET_DIR = Path(__file__).parent / "presets"
_DEFAULT = object()


def user_config_dir() -> Path:
    return Path(platformdirs.user_config_dir("vrestore", appauthor=False))


def user_config_file() -> Path:
    return user_config_dir() / "config.yaml"


def user_preset_dir() -> Path:
    return user_config_dir() / "presets"


def list_presets() -> dict[str, Path]:
    """Preset name -> file. User presets with the same name replace built-in ones."""
    found: dict[str, Path] = {}
    for folder in (BUILTIN_PRESET_DIR, user_preset_dir()):
        if folder.is_dir():
            for path in sorted(folder.glob("*.yaml")):
                found[path.stem] = path
    return found


def find_preset(name_or_path: str) -> Path:
    candidate = Path(name_or_path).expanduser()
    if candidate.suffix.lower() in {".yaml", ".yml"}:
        if candidate.is_file():
            return candidate
        raise ConfigError(f"Preset file not found: {candidate}")
    presets = list_presets()
    if name_or_path in presets:
        return presets[name_or_path]
    raise ConfigError(
        f"Unknown preset '{name_or_path}'. Available presets: {', '.join(presets) or 'none'}.\n"
        f"You can also pass a path to a .yaml file."
    )


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {path}:\n{exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Could not read {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return a new dict: nested mappings are merged, everything else is replaced."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def nested(dotted_key: str, value: Any) -> dict[str, Any]:
    """'denoise.strength', 'strong' -> {'denoise': {'strength': 'strong'}}"""
    parts = [p for p in dotted_key.split(".") if p]
    if not parts:
        raise ConfigError(f"Empty config key in '{dotted_key}'")
    result: dict[str, Any] = {parts[-1]: value}
    for part in reversed(parts[:-1]):
        result = {part: result}
    return result


def parse_set_option(expression: str) -> dict[str, Any]:
    """Parse a --set KEY=VALUE override. VALUE is read as YAML (so 4, true, [1, 2] work)."""
    key, sep, raw = expression.partition("=")
    if not sep or not key.strip():
        raise ConfigError(f"--set expects KEY=VALUE (e.g. denoise.strength=strong), got '{expression}'")
    try:
        value = yaml.safe_load(raw) if raw.strip() else ""
    except yaml.YAMLError:
        value = raw
    return nested(key.strip(), value)


def format_validation_error(exc: ValidationError, source: str) -> str:
    lines = [f"Invalid configuration ({source}):"]
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"]) or "(root)"
        lines.append(f"  {location}: {err['msg']}")
    return "\n".join(lines)


def build_config(
    preset: str = "default",
    overrides: list[dict[str, Any]] | None = None,
    user_config: Path | None | object = _DEFAULT,
) -> PipelineConfig:
    """Build the effective config. Pass user_config=None to ignore the user config file."""
    preset_path = find_preset(preset)
    data = load_yaml(preset_path)
    sources = [str(preset_path)]

    config_file = user_config_file() if user_config is _DEFAULT else user_config
    if isinstance(config_file, Path) and config_file.is_file():
        data = deep_merge(data, load_yaml(config_file))
        sources.append(str(config_file))

    for override in overrides or []:
        data = deep_merge(data, override)
    if overrides:
        sources.append("command line")

    try:
        return PipelineConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, " + ".join(sources))) from exc
