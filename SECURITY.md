# Security Policy

## Supported versions

The latest tagged release and the default branch receive security fixes during the pre-1.0 phase.

## Reporting a vulnerability

Please use GitHub Private Vulnerability Reporting for this repository. Do not open a public issue containing exploit details, credentials, personal data, or sensitive device output. Include affected versions, impact, reproduction steps, and any suggested mitigation.

Maintainers will acknowledge a complete report as soon as practical, coordinate validation and remediation, and credit reporters who wish to be named. Public disclosure should wait until a fix or mitigation is available.

## Credential and device safety

Model credentials are intended to remain in process memory. Never commit `.env` files, logs containing secrets, real test workbooks, device identifiers, screenshots with personal data, or generated run directories.
