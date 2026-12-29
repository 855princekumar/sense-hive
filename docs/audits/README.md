# Release audits

Every SenseHive release needs an audit report here before it can publish.

## The rule

A tag `vX.Y.Z` publishes (Docker image, demo image, PyPI package, GitHub release) only when
`docs/audits/X.Y.Z.md` exists on that tag and contains this exact line:

```
Open confirmed findings: 0
```

The check is edge-redteam's reusable release audit gate
([release-audit.yml](https://github.com/855princekumar/edge-redteam/blob/main/.github/workflows/release-audit.yml),
pinned at v0.2.0), called by the `audit-gate` job in [cd.yml](../../.github/workflows/cd.yml).
The Docker, demo and PyPI jobs need it, and the GitHub release needs the Docker job, so a tag
without a passing audit publishes nothing. Pushes to `main` (the `:edge` and `:demo` images)
are not releases and do not need an audit. The same check runs locally:

```sh
python -m edge_redteam audit-gate --version X.Y.Z --dir docs/audits
```

## Status

There is no audit here yet. Releases up to 1.10.0 were published before this gate existed and
are not audited after the fact. **The next release (the first tag after 1.10.0) needs
`docs/audits/X.Y.Z.md` first**, or its CD run stops at the audit gate.

## What an audit report holds

One Markdown file per version, for example `docs/audits/1.11.0.md`:

- the version, the date and who ran it;
- what was tested: the [Red team](../../.github/workflows/redteam.yml) workflow's results for
  the release commit (edge-redteam web and mqtt packs, the ZAP baseline), the CI security jobs
  (Bandit, pip-audit, CodeQL), and any manual review;
- every confirmed finding, with its status: fixed (in which commit) or still open;
- the line `Open confirmed findings: N`, with N the count still open. The gate passes only at 0.

How the packs and the ZAP baseline are run, and the latest local results:
[SECURITY-TESTING.md](../SECURITY-TESTING.md).
