# Azure Deployment and OIDC Setup Runbook

This runbook documents how `coldplate-design-engine-2` handles GitHub Actions builds, gated Azure Web App deployments, GitHub `production` environment protections, and Microsoft Entra ID federated identity (OIDC) configuration.

## Deployment Posture

`coldplate-design-engine-2` is currently a scientific CLI solver (`requirements.txt` and `setup.py` do not include an HTTP web framework). To keep `main` branch status accurate while preserving artifact verification:

- The read-only **`test`** job in `.github/workflows/main_coldplate-design-engine.yml` runs on every `push` to `main` and on `workflow_dispatch`. It installs `requirements-dev.txt`, installs the package in editable mode (`pip install -e . --no-deps`), and executes `python -m pytest tests/ -v --tb=short`. Failing commits stop here and produce zero build provenance attestations or uploaded deployment artifacts.
- The **`build`** job (`needs: test`) runs only after `test` succeeds. It verifies core `src` package imports, packages `dist/coldplate-design-engine.zip`, writes `dist/SHA256SUMS.txt`, attests build provenance via `actions/attest-build-provenance`, and uploads the commit- and run-scoped `python-app-${{ github.sha }}-${{ github.run_id }}` artifact.
- The **`deploy`** job (`needs: build`) is gated and runs **only** when:
  - triggered manually via `workflow_dispatch`, **or**
  - repository variable `AZURE_DEPLOY_ENABLED` is explicitly set to `'true'`.
- Every job (`test`, `build`, `deploy`) sets an explicit `timeout-minutes` limit.
- On regular pushes to `main` (with `AZURE_DEPLOY_ENABLED` unset or not `'true'`), `test` and `build` complete with `success` and `deploy` is skipped cleanly.

## 1. Audit and Configure the GitHub `production` Environment

Use `scripts/sync_production_environment.sh` to validate the workflow locally, audit live GitHub `production` environment protections without mutating remote state, or apply the required protections as a repository admin.

### Local offline check (no GitHub API calls)

```bash
./scripts/sync_production_environment.sh --check-local
```

This validates `.github/workflows/main_coldplate-design-engine.yml` (`test` pytest gate, `build` `needs: test`, job `timeout-minutes`, commit/run-scoped artifact naming, deploy gating, least-privilege permissions, SHA-256 verification, provenance attestation, concurrency) and prints the required `production` environment policy and Entra ID federated credential parameters.

### Live audit (read-only)

Requires an authenticated `gh` CLI session:

```bash
./scripts/sync_production_environment.sh --check
```

This reports the current `production` environment `protection_rules`, `can_admins_bypass`, `deployment_branch_policy`, and OIDC subject without mutating remote state. It exits non-zero if drift is detected.

### Apply required `production` environment protections

Requires an authenticated `gh` CLI session with repository admin permissions:

```bash
./scripts/sync_production_environment.sh --apply
```

By default, `--apply` sets the repository owner (when a GitHub User) as a required reviewer. To specify reviewers explicitly:

```bash
./scripts/sync_production_environment.sh --apply --reviewer-user <github-login>
```

Applying configures the `production` environment with:

- **`required_reviewers`**: at least one reviewer must approve before `deploy` runs.
- **`deployment_branch_policy`**: `protected_branches: false`, `custom_branch_policies: true`, restricted exclusively to branch `main`.
- **`can_admins_bypass`**: `false`.

### Automated drift audit

`.github/workflows/production-environment-drift-audit.yml` runs automatically on `pull_request` targeting `main` (executing `./scripts/sync_production_environment.sh --check-local`) and on `push` to `main` when `.github/workflows/main_coldplate-design-engine.yml`, `.github/workflows/production-environment-drift-audit.yml`, or `scripts/sync_production_environment.sh` changes, in addition to its daily `schedule` (`cron: "0 13 * * *"`) and manual `workflow_dispatch` triggers, using read-only `permissions: contents: read`. For `push`, `schedule`, and `workflow_dispatch` runs, it executes:

```bash
./scripts/sync_production_environment.sh --check --repo "${GITHUB_REPOSITORY}"
```

If live `production` environment protections drift, the workflow fails and prints the exact admin remediation commands (`gh auth login`, `./scripts/sync_production_environment.sh --apply`, `./scripts/sync_production_environment.sh --check`). To trigger an on-demand audit:

```bash
gh workflow run production-environment-drift-audit.yml --ref main
```

## 2. Configure Microsoft Entra ID Federated Identity Credential

This repository uses GitHub's immutable OIDC subject format (`use_immutable_subject: true`), which embeds numeric owner and repository IDs in the JWT `sub` claim. If Entra ID only trusts the mutable subject (`repo:ItsReallyDanii/coldplate-design-engine-2:environment:production`), `azure/login` fails with `AADSTS700213`.

Configure a federated identity credential on the Azure App Registration (referenced by the GitHub client ID secret) with these **exact** values:

| Parameter | Exact Value |
| --- | --- |
| **Issuer** | `https://token.actions.githubusercontent.com` |
| **Audience** | `api://AzureADTokenExchange` |
| **Subject** | `repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production` |

### Azure CLI example (placeholders only)

Replace `<APP_OBJECT_ID>` with your Entra ID application object ID (do not commit tenant, client, subscription, or object IDs to the repository):

```bash
az ad app federated-credential create \
  --id "<APP_OBJECT_ID>" \
  --parameters '{
    "name": "github-coldplate-design-engine-2-production",
    "issuer": "https://token.actions.githubusercontent.com",
    "subject": "repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production",
    "description": "GitHub Actions OIDC for coldplate-design-engine-2 production environment",
    "audiences": ["api://AzureADTokenExchange"]
  }'
```

## 3. Verify Required GitHub Secrets and Variables

Ensure the following secret names are configured in GitHub repository or `production` environment settings (never store values in repository files):

- `AZUREAPPSERVICE_CLIENTID_7FE07E81F02B483FAD4797B54C0717E2`
- `AZUREAPPSERVICE_TENANTID_BF68A8BEA7524278A2A1942272576498`
- `AZUREAPPSERVICE_SUBSCRIPTIONID_2793422E920B480DBF309016DDEF7235`

Optional repository variables:

- `AZURE_DEPLOY_ENABLED`: leave unset (or set to `'false'`) to keep deployments manual-only. Set to `'true'` only when continuous deployment on pushes to `main` is intentionally desired.
- `AZURE_WEBAPP_HEALTHCHECK_URL`: optional HTTP health-check endpoint verified after deployment once an HTTP entrypoint exists.

## 4. Trigger a Gated Deployment

Once an HTTP entrypoint is ready and the Entra ID federated credential + `production` environment rules are configured:

1. Trigger the workflow manually on `main`:

   ```bash
   gh workflow run main_coldplate-design-engine.yml --ref main
   ```

   (Or run **Build and deploy Python app to Azure Web App - coldplate-design-engine** from the GitHub Actions UI via **Run workflow** on branch `main`.)

2. Wait for the `test` (`pytest`) and `build` jobs to complete and attest `dist/coldplate-design-engine.zip`.
3. Approve the `production` environment deployment gate in GitHub Actions.
4. Confirm `deploy` verifies `SHA256SUMS.txt`, authenticates with `azure/login`, and deploys to Azure Web App `coldplate-design-engine`.

## Troubleshooting

- **`AADSTS700213: No matching federated identity record found`**: Confirm the Entra ID federated credential subject is set to the exact immutable string `repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production`, issuer is `https://token.actions.githubusercontent.com`, and audience is `api://AzureADTokenExchange`.
- **Missing Azure OIDC secret(s)**: The pre-login step fails fast and lists which of the three `AZUREAPPSERVICE_*` secret names is empty.
- **Health check warning**: If `AZURE_WEBAPP_HEALTHCHECK_URL` is unset, post-deploy health checks emit a warning and exit `0` until an HTTP entrypoint is added.
