"""Load service packs.

A pack is a named set of services that share a group prefix. ``ai`` is the
original catalog (``services.yaml``); ``dev`` adds the developer egress most
coding agents need (GitHub, npm, PyPI, Docker, Hugging Face).

The registry lives in ``packs.yaml``. Each pack names its own services file,
relative to the registry, so a wheel install and a checkout resolve the same
way:

    packs:
      ai:  {prefix: AI,  services: services.yaml}
      dev: {prefix: DEV, services: packs/dev.yaml}

Loading injects ``service["pack"] = <pack id>``; everything downstream keys off
that field. Service ids must be unique across the selected packs because the
rule-provider name is the service id.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REGISTRY = "packs.yaml"


class PackError(ValueError):
    """A pack registry or pack file is malformed."""


def load_registry(path: str | Path) -> dict[str, dict[str, Any]]:
    """Return the ``packs`` mapping from a registry file."""
    registry_path = Path(path).expanduser()
    try:
        data = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise PackError(f"cannot read pack registry {registry_path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise PackError(f"invalid pack registry {registry_path}: {exc}") from exc
    packs = data.get("packs")
    if not isinstance(packs, dict) or not packs:
        raise PackError(f"{registry_path}: no packs defined")
    return packs


def select_packs(
    names: list[str] | None, registry: dict[str, dict[str, Any]]
) -> list[str]:
    """Resolve ``names`` (``None`` or ``["all"]`` means every pack)."""
    if not names or names == ["all"] or "all" in names:
        return list(registry)
    selected: list[str] = []
    for name in names:
        key = name.strip()
        if not key:
            continue
        if key not in registry:
            raise PackError(
                f"unknown pack {key!r}; available: {', '.join(sorted(registry))}"
            )
        if key not in selected:
            selected.append(key)
    if not selected:
        raise PackError("no packs selected")
    return selected


def load_packs(
    names: list[str] | None = None,
    *,
    registry_path: str | Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Load the selected packs.

    Returns ``(services, packs)`` where ``services`` is keyed by service id and
    each entry carries ``pack``; ``packs`` is the selected registry subset.
    """
    registry_path = Path(registry_path).expanduser()
    registry = load_registry(registry_path)
    selected = select_packs(names, registry)
    services: dict[str, dict[str, Any]] = {}
    packs: dict[str, dict[str, Any]] = {}
    for pack_id in selected:
        entry = registry[pack_id]
        if not isinstance(entry, dict):
            raise PackError(f"pack {pack_id!r} must be a mapping")
        prefix = str(entry.get("prefix") or pack_id.upper())
        services_file = entry.get("services")
        if not services_file:
            raise PackError(f"pack {pack_id!r} has no services file")
        pack_path = (registry_path.parent / str(services_file)).resolve()
        try:
            data = yaml.safe_load(pack_path.read_text(encoding="utf-8")) or {}
        except OSError as exc:
            raise PackError(f"cannot read pack {pack_id!r}: {pack_path}: {exc}") from exc
        except yaml.YAMLError as exc:
            raise PackError(f"invalid pack {pack_id!r}: {pack_path}: {exc}") from exc
        pack_services = data.get("services")
        if not isinstance(pack_services, dict) or not pack_services:
            raise PackError(f"{pack_path}: no services defined")
        for service_id, service in pack_services.items():
            if service_id in services:
                raise PackError(
                    f"service {service_id!r} is defined by both "
                    f"{services[service_id]['pack']!r} and {pack_id!r}"
                )
            if not isinstance(service, dict):
                raise PackError(f"{pack_path}: service {service_id!r} must be a mapping")
            item = dict(service)
            item["pack"] = pack_id
            services[str(service_id)] = item
        packs[pack_id] = {
            "display_name": str(entry.get("display_name") or pack_id),
            "prefix": prefix,
            "services_file": str(pack_path),
            "count": len(pack_services),
        }
    return services, packs
