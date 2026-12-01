# gitlab-mirror-orchestrator

Keeps every project under **https://gitlab.com/xiaoyi19722006** mirrored to
**https://github.com/lops0414** — automatically and continuously, in the same
spirit as the Linux kernel GitHub mirror.

## How it works

A scheduled GitHub Actions workflow runs in this repository every 30 minutes:

1. Lists all GitLab projects the token can see (`GET /api/v4/projects?membership=true`).
2. For each project, ensures `lops0414/<name>` exists on GitHub. Missing repos are
   created with the same visibility as GitLab (public → public, private → private).
3. Copies every branch and tag with `git fetch` + `git push --prune --force`, then
   pins the GitHub default branch to match GitLab's.

Projects you create on GitLab later are adopted automatically on the next run —
there is no per-project setup step.

## Required secrets

| Secret | Purpose |
| --- | --- |
| `GITLAB_TOKEN` | GitLab personal access token, scopes `read_api` + `read_repository` |
| `MIRROR_PUSH_TOKEN` | GitHub classic PAT, scopes `repo` + `workflow`, owned by `lops0414` |

## Operating notes

- The sync runs on this **public** repository, so GitHub Actions minutes are not
  billed and private mirrors do not consume the 2,000 min/month quota.
- GitHub disables scheduled workflows after 60 days without repository activity.
  The `keepalive` job commits a timestamp on the 1st of each month to prevent that.
- Mirrors are force-pushed. Commits pushed by hand to a mirror repo will be
  overwritten on the next sync — always develop on GitLab.
- Plain-git mirroring inherits GitHub's 100 MB per-file limit. A project with a
  larger single file cannot be mirrored through this path.
- New projects are picked up automatically; deleted GitLab projects are **not**
  deleted on GitHub (archives are kept on purpose).

## Manual run

Actions → `gitlab-mirror` → **Run workflow**, optionally pass a
`path_with_namespace` (e.g. `xiaoyi19722006/tetrisbot`) to sync a single project.
