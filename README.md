# gitlab-mirror-orchestrator

把任意 GitLab 命名空间下的**全部项目**，持续镜像到 GitHub 账号，
效果等价于 Linux 内核在 GitHub 上的镜像：分支、tag、删除动作全部跟随。

部署时把 `GITLAB_TOKEN` 与 `MIRROR_PUSH_TOKEN` 两个 secret 填成真实值即可。

## 工作方式

一个定时 GitHub Actions workflow 在本仓库每 30 分钟运行：

1. 调 GitLab API 列出令牌可见的全部项目（`GET /api/v4/projects?membership=true`）。
2. 确保 GitHub 上存在同名仓库：缺的自动创建，可见性跟随 GitLab（public → public，private → private）。
3. 用 `git fetch` + `git push --prune --force` 同步全部分支与 tag，并把默认分支对齐 GitLab。
4. 以后在 GitLab 新建的项目，下一轮自动纳入，无需任何手动配置。

## 需要的 secrets

| Secret | 用途 |
| --- | --- |
| `GITLAB_TOKEN` | GitLab personal access token，scope `read_api` + `read_repository` |
| `MIRROR_PUSH_TOKEN` | GitHub classic PAT，scope `repo` + `workflow`，必须是目标账号本人签发 |

## 运维说明

- 同步运行在 **public** 仓库上，因此 GitHub Actions 分钟数免费，私有镜像也不消耗每月 2000 分钟额度。
- GitHub 会在 60 天无仓库活动后停用定时 workflow；`keepalive` job 每月 1 号提交一次时间戳来防止这一点。
- 镜像是 force-push 的：在 GitHub 镜像仓上直接改代码会在下一轮被覆盖，开发请走 GitLab。
- 普通 git 镜像继承 GitHub 的 100MB 单文件限制；源仓库若含更大单文件则无法镜像。
- 新项目自动纳入；源端删除的项目**不会**自动删除镜像（有意保留归档）。

## 手动运行

Actions → `gitlab-mirror` → **Run workflow**，可选填一个 `path_with_namespace`
（如 `namespace/project`）只同步单个项目。
