# Reporting security issues

The project is a developer preview; the latest main-branch version is the current maintained version. Do not put credentials, private logs, user data, or exploitation details in public issues. Use GitHub private vulnerability reporting if enabled. Otherwise, open a minimal issue containing no sensitive details and ask the maintainer for a private reporting channel.

The scheduler is not a security boundary. Read [the operational contract](docs/OPERATIONS.md) before connecting a live provider or handling sensitive workloads. No external paid request should be automatically retried when the outcome is uncertain.
