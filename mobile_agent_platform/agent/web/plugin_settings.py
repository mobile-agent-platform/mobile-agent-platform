"""Plugin discovery shared by the runtime and settings UI."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import entry_points
import logging
import re
from typing import Callable

from fastapi import APIRouter


LOG = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "mobile_agent_platform.plugins"
BUILTIN_MODULES = ("mobile_agent_platform.plugins.example",)
_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


@dataclass(frozen=True)
class PluginContext:
    data_root: str
    uploads_dir: str
    is_busy: Callable[[], bool]


@dataclass(frozen=True)
class AgentPlugin:
    plugin_id: str
    name: str
    description: str
    tools: tuple = ()
    create_router: Callable[[PluginContext], APIRouter] | None = None
    describe: Callable[[PluginContext], dict] | None = None


def _load_factories():
    for module_name in BUILTIN_MODULES:
        yield module_name, import_module(module_name).create_plugin
    for item in entry_points().select(group=ENTRY_POINT_GROUP):
        # Defer loading until discover_plugins() enters its guarded block so a
        # broken optional package cannot prevent the core application starting.
        yield item.name, item.load


def discover_plugins() -> list[AgentPlugin]:
    """Load valid plugins; one broken optional plugin must not block the core."""
    found = []
    seen = set()
    for source, factory in _load_factories():
        try:
            plugin = factory()
            if not _SAFE_ID.fullmatch(plugin.plugin_id):
                raise ValueError(f"Invalid plugin id: {plugin.plugin_id!r}")
            if plugin.plugin_id in seen:
                raise ValueError(f"Duplicate plugin id: {plugin.plugin_id}")
            seen.add(plugin.plugin_id)
            found.append(plugin)
        except Exception as exc:
            LOG.warning("Plugin unavailable %s: %s", source, exc)
    return found


def plugin_descriptors(plugins: list[AgentPlugin], context: PluginContext) -> list[dict]:
    descriptors = []
    for plugin in plugins:
        item = {
            "id": plugin.plugin_id,
            "name": plugin.name,
            "description": plugin.description,
            "configured": True,
            "summary": plugin.description,
        }
        if plugin.describe:
            item.update(plugin.describe(context))
        descriptors.append(item)
    return descriptors
