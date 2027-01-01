# Publishing a Python distribution

This repository includes a **manual** `publish.yml` workflow. It builds and checks the exact version tag from main; the separate publish job uses GitHub's OIDC identity, never a persistent PyPI API token. The workflow is not invoked on pull requests or pushes. A dry run does not publish.

Before first upload, the maintainer must:

1. Sign into their own PyPI account, verify email and configure account security.
2. At [PyPI Publishing](https://pypi.org/manage/account/publishing/), create a pending Trusted Publisher if the package name is available. If it is already registered, verify ownership before doing anything; never claim another maintainer's project.
3. Configure repository owner `SOFTCHELL`, repository `alvionta-core`, workflow `publish.yml`, environment `pypi`, project name `alvionta-core`. See [PyPI's current documentation](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).
4. In GitHub settings, configure the `pypi` environment with appropriate release approval and branch restrictions to main, as available. Limit who can modify the workflow and environment.
5. Run the workflow from main with the desired version and `publish=false`. Review built wheel and source distribution, CI results and tag provenance.
6. Only once ready, run it again with `publish=true`. Check PyPI's actual project page and install the exact version in a fresh environment.

Pending publisher registration alone does not reserve the name or publish the package. This workflow does not indicate that PyPI setup has been completed. Never put registry credentials into source, workflow logs or public issues.
