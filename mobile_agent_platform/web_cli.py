"""Console entry point for the local web application."""

import uvicorn


def main() -> None:
    uvicorn.run("mobile_agent_platform.agent.web.app:app", host="127.0.0.1", port=8000)
