# Contributing

Use Python 3.10 or newer. Run `python -m unittest discover -s tests -v` before submitting a pull request.

Please include a minimal reproducible case and tests for changes to task state, budget admission, leases, and retry behavior. Never attach API credentials, production logs, user data, or private studio assets to issues or commits. For potential vulnerabilities, avoid posting credentials or exploit details publicly; use a private maintainer contact if available.

This project prioritizes predictable fail-closed behavior over automatic retries of ambiguous external actions.

## First contribution

1. Run the offline demo (`python -m alvionta_core demo`) and the unit tests.
2. Choose an open issue or propose a small, reproducible improvement.
3. Open a focused pull request with tests and the expected outcome.
4. Keep provider integration tests offline by default. Do not require a paid account for CI.

Read [operational limits](docs/OPERATIONS.md) and [roadmap](ROADMAP.md) before adding external execution or retry logic.
