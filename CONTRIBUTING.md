# Contributing

This repository is one component of the KubeOptix platform.

## Branches

- Keep only `develop` and `main`.
- Start changes from `develop`; `main` is the production/release branch.
- Describe the change, impact, and validation when proposing a merge from `develop` to `main`.

## Validation and releases

Open same-repository `feature/*` or `fix/*` PRs to `develop`, then promote `develop` to `main`; `fix/*` may also target `main`. Copilot-generated `copilot/feature-*` and `copilot/fix-*` branch names are accepted under the same rules. Both branches require `check-flow` and `ci-required`. PRs run Python tests, workflow lint, source scans, and a non-root validation image build and scan.

A valid merge to `main` reserves or resumes a patch release, tests the versioned source, builds and scans the release image, and publishes its immutable version and source tags to Quay. The redundant validation-image build is skipped on `main`; release-image checks remain mandatory.

Only the current, highest release updates `latest` and calls the Operator's shared updater. Releases from all services are grouped in `feature/components` → Operator `develop`, retaining other services' pins and retrying concurrent updates without force-push. After that PR is merged, promote Operator `develop` to `main` with a separate manual PR. Merge the Operator updater into `develop` **before** enabling the service changes. Resume a failed release with its original full merge SHA using `workflow_dispatch`.

`pedroarraes` reviews and merges PRs manually on `develop` and `main`, including his own, once the required checks pass and the branch is up to date. No separate approval, check bypass, or publication environment approval is used. The bot never approves or merges the shared PR. Existing individual update PRs are not automatically closed. OpenShift delivery is separate and may follow the Operator's automatic OLM subscription.

## Commands

```bash
git fetch origin
git switch develop
git pull --ff-only origin develop
```