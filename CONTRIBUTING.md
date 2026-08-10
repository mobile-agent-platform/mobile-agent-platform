# Contributing

Thank you for improving Mobile Agent Platform. Contributions of code, tests, documentation, examples, and issue triage are welcome.

## Before you begin

- Search existing issues and pull requests.
- For substantial interface or architecture changes, open a proposal issue first.
- Never include real credentials, personal data, private test suites, device identifiers, or proprietary application configuration.
- Keep model-specific behavior behind an adapter and application-specific behavior in a plugin.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
node --test mobile_agent_platform/agent/web/tests/*.mjs
```

## Pull requests

Create a branch, add focused tests, and explain the user-visible effect. Pull requests must pass automated checks and be reviewed before merge. Small, coherent changes are easier to review.

By submitting a contribution, you agree that it is licensed under the Apache License 2.0 and that you have the right to submit it.
