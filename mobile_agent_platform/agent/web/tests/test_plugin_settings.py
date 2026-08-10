from mobile_agent_platform.agent.web.plugin_settings import (
    AgentPlugin,
    PluginContext,
    discover_plugins,
    plugin_descriptors,
)


def test_builtin_example_plugin_is_discovered():
    plugins = discover_plugins()

    assert [plugin.plugin_id for plugin in plugins] == ["example"]
    assert plugins[0].tools[0].name == "example_echo"


def test_plugin_descriptor_is_provider_neutral(tmp_path):
    context = PluginContext(str(tmp_path), str(tmp_path / "uploads"), lambda: False)
    plugin = AgentPlugin("demo", "Demo", "Safe sample")

    assert plugin_descriptors([plugin], context) == [{
        "id": "demo",
        "name": "Demo",
        "description": "Safe sample",
        "configured": True,
        "summary": "Safe sample",
    }]


def test_duplicate_or_broken_external_plugin_does_not_replace_core(monkeypatch):
    class BrokenEntryPoint:
        name = "broken"

        @staticmethod
        def load():
            raise RuntimeError("broken plugin")

    class EntryPoints:
        @staticmethod
        def select(group):
            return [BrokenEntryPoint()]

    monkeypatch.setattr(
        "mobile_agent_platform.agent.web.plugin_settings.entry_points",
        lambda: EntryPoints(),
    )

    assert [plugin.plugin_id for plugin in discover_plugins()] == ["example"]
