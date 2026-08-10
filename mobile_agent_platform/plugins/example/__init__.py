"""A minimal, data-free example plugin."""

import json

from claude_agent_sdk import tool

from mobile_agent_platform.agent.web.plugin_settings import AgentPlugin


@tool(
    "example_echo",
    "Return the supplied text. This demonstrates the public plugin tool interface.",
    {"text": str},
)
async def example_echo(args):
    return {"content": [{"type": "text", "text": json.dumps({"text": args["text"]})}]}


def create_plugin() -> AgentPlugin:
    return AgentPlugin(
        plugin_id="example",
        name="Example plugin",
        description="A safe example showing how plugins add Agent tools.",
        tools=(example_echo,),
    )
