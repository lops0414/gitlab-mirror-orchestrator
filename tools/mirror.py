#!/usr/bin/env python3
"""gitlab-mirror: mirror GitLab projects to GitHub.

Used both by the local bootstrap run and by the GitHub Actions workflow in
lops0414/gitlab-mirror-orchestrator.

Environment (or a .env file next to this script):
    GITLAB_TOKEN        GitLab PAT with read_api + read_repository (+ api)
    MIRROR_PUSH_TOKEN   GitHub PAT with repo + workflow scopes
    GH_OWNER            GitHub account that owns the mirror repos

Commands:
    list        show every GitLab project and its target GitHub repo
    discover    emit the GitHub Actions matrix JSON for `discover` job
    sync <pn>   mirror one project (path_with_namespace)
    sync-all    mirror every project
    status      compare branch heads between GitLab and GitHub
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

GL_API = "https://gitlab.com/api/v4"
GL_BASE = "https://gitlab.com"
GH_API = "https://api.github.com"

GITLAB_TOKEN = ""
PUSH_TOKEN = ""
OWNER = ""
_gl_username = None


# ---------------------------------------------------------------- config ----

def load_dotenv():
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, ".env"), os.path.join(os.getcwd(), ".env")):
        if not os.path.exists(cand):
            continue
        with open(cand, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))
        break


def cfg():
    global GITLAB_TOKEN, PUSH_TOKEN, OWNER
    load_dotenv()
    GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
    PUSH_TOKEN = os.environ.get("MIRROR_PUSH_TOKEN", "").strip()
    OWNER = (os.environ.get("GH_OWNER") or "").strip()
    if not OWNER:
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        if "/" in repo:
            OWNER = repo.split("/", 1)[0]
    missing = [name for name, val in
               (("GITLAB_TOKEN", GITLAB_TOKEN), ("MIRROR_PUSH_TOKEN", PUSH_TOKEN)) if not val]
    if missing:
        fail("missing environment variables: " + ", ".join(missing))
    if not OWNER:
        fail("cannot determine GitHub owner (set GH_OWNER or GITHUB_REPOSITORY)")


def scrub(text):
    out = str(text)
    for token in (GITLAB_TOKEN, PUSH_TOKEN):
        if token:
            out = out.replace(token, "***")
    return out


def fail(message):
    print("[fatal] " + scrub(message), file=sys.stderr)
    sys.exit(1)


# ------------------------------------------------------------------ http ----

def http(method, url, headers, payload=None, timeout=180):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers = dict(headers, **{"Content-Type": "application/json"})
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, (json.loads(body) if body else None)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, body


def gl(method, path, payload=None, timeout=180):
    return http(method, GL_API + path, {"PRIVATE-TOKEN": GITLAB_TOKEN}, payload, timeout)


def gh(method, path, payload=None, timeout=180):
    headers = {
        "Authorization": "Bearer " + PUSH_TOKEN,
        "Accept": "application/vnd.github+json",
        "User-Agent": "gitlab-mirror-orchestrator",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    return http(method, GH_API + path, headers, payload, timeout)


# -------------------------------------------------------------- discovery ----

def gl_username():
    global _gl_username
    if _gl_username is None:
        status, data = gl("GET", "/user")
        if status != 200:
            fail(f"cannot read GitLab user: HTTP {status} {data}")
        _gl_username = data["username"]
    return _gl_username


def fetch_projects():
    items, page = [], 1
    while True:
        status, data = gl(
            "GET",
            f"/projects?membership=true&per_page=100&page={page}&order_by=path&sort=asc",
        )
        if status != 200:
            fail(f"GitLab project listing failed: HTTP {status} {data}")
        if not data:
            break
        items.extend(data)
        if len(data) < 100:
            break
        page += 1
    return items


def get_project(path_with_namespace):
    status, data = gl("GET", "/projects/" + urllib.parse.quote(path_with_namespace, safe=""))
    if status != 200:
        fail(f"cannot read project {path_with_namespace}: HTTP {status} {data}")
    return data


def repo_name(project):
    namespace = (project.get("namespace") or {}).get("full_path") or ""
    if not namespace or namespace == gl_username():
        return project["path"]
    return (namespace + "/" + project["path"]).replace("/", "-")


# ----------------------------------------------------------------- github ----

def ensure_repo(project, dry=False):
    name = repo_name(project)
    private = project.get("visibility") != "public"
    payload = {
        "name": name,
        "private": private,
        "description": f"Mirror of {GL_BASE}/{project['path_with_namespace']} (auto-synced)",
        "auto_init": False,
        "has_issues": False,
        "has_wiki": False,
        "has_projects": False,
        "has_discussions": False,
        "has_pages": False,
    }
    for attempt in range(8):
        status, existing = gh("GET", f"/repos/{OWNER}/{name}")
        if status == 200:
            return name
        if status != 404:
            fail(f"GitHub repo lookup {OWNER}/{name} failed: HTTP {status} {existing}")
        if dry:
            print(f"[dry] would create {OWNER}/{name} ({'private' if private else 'public'})")
            return name
        status, data = gh("POST", "/user/repos", payload)
        if status in (200, 201):
            print(f"[create] {OWNER}/{name} ({'private' if private else 'public'})")
            time.sleep(3)
            return name
        # 403/429 from the REST API at creation time are usually GitHub's
        # secondary ("content creation") rate limit, not a permissions error.
        if status in (403, 429) and isinstance(data, dict) and "rate limit" in str(data).lower():
            wait = min(60 * (attempt + 1), 300)
            print(f"[retry] create {name}: HTTP {status} secondary rate limit, waiting {wait}s")
            time.sleep(wait)
            continue
        fail(f"create {OWNER}/{name} failed: HTTP {status} {data}")
    fail(f"create {OWNER}/{name}: gave up after retries")


# ------------------------------------------------------------------- git ----

# Abort transfers that stall instead of hanging forever on a dead TCP socket.
GIT_NET = [
    "-c", "http.lowSpeedLimit=10000",
    "-c", "http.lowSpeedTime=60",
    "-c", "http.postBuffer=524288000",
    "-c", "http.version=HTTP/1.1",
]


def run_git(args, timeout=10800, net=False):
    cmd = ["git", *(GIT_NET if net else []), *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        tail = scrub(proc.stderr[-3000:]) if proc.stderr else ""
        raise SystemExit(f"git {' '.join(args[:2])} failed ({proc.returncode}): {tail}")
    return proc


# ----------------------------------------------------------------- mirror ----

def mirror_one(path_with_namespace, dry=False):
    project = get_project(path_with_namespace)
    name = ensure_repo(project, dry=dry)
    label = f"{project['path_with_namespace']} -> {OWNER}/{name}"
    if dry:
        return
    if project.get("empty_repo"):
        print(f"[skip] {label}: empty repository")
        return
    started = time.time()
    workdir = tempfile.mkdtemp(prefix="glmirror-")
    bare = os.path.join(workdir, "repo.git")
    try:
        run_git(["init", "--bare", "--quiet", bare])
        source = f"https://oauth2:{GITLAB_TOKEN}@gitlab.com/{project['path_with_namespace']}.git"
        target = f"https://x-access-token:{PUSH_TOKEN}@github.com/{OWNER}/{name}.git"
        run_git(["-C", bare, "remote", "add", "gitlab", source])
        run_git(["-C", bare, "fetch", "--prune", "gitlab",
                 "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"], net=True)
        refs = run_git(["-C", bare, "for-each-ref", "--format=%(refname)",
                        "refs/heads", "refs/tags"]).stdout.strip()
        if not refs:
            print(f"[warn] {label}: no branches or tags to push")
            return
        run_git(["-C", bare, "remote", "add", "github", target])
        run_git(["-C", bare, "push", "--prune", "--force", "github",
                 "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"], net=True)
        branch = project.get("default_branch")
        if branch:
            status, data = gh("PATCH", f"/repos/{OWNER}/{name}", {"default_branch": branch})
            if status != 200:
                print(f"[warn] {label}: cannot set default branch {branch}: HTTP {status} {data}")
        print(f"[ok] {label} in {time.time() - started:.1f}s")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- reports ----

def cmd_list():
    for project in fetch_projects():
        print(f"{project['path_with_namespace']:<48} "
              f"{project['visibility']:<8} -> {OWNER}/{repo_name(project)}")


def cmd_discover():
    include = [{"project": p["path_with_namespace"]} for p in fetch_projects()]
    print("matrix=" + json.dumps({"include": include}))


def cmd_provision():
    failures = 0
    for project in fetch_projects():
        try:
            ensure_repo(project)
        except SystemExit as exc:
            print(f"[fail] {project['path_with_namespace']}: {exc}")
            failures += 1
    if failures:
        sys.exit(1)


def cmd_sync_all(dry):
    failures = 0
    for project in fetch_projects():
        try:
            mirror_one(project["path_with_namespace"], dry=dry)
        except SystemExit as exc:
            print(f"[fail] {project['path_with_namespace']}: {exc}")
            failures += 1
    if failures:
        sys.exit(1)


def cmd_status():
    printed = False
    drift = 0
    for project in fetch_projects():
        name = repo_name(project)
        status, gl_branches = gl("GET", f"/projects/{project['id']}/repository/branches?per_page=100")
        status2, gh_branches = gh("GET", f"/repos/{OWNER}/{name}/branches?per_page=100")
        gl_heads = {b["name"]: b["commit"]["id"][:8] for b in (gl_branches or [])} if status == 200 else {}
        gh_heads = {b["name"]: b["commit"]["sha"][:8] for b in (gh_branches or [])} if status2 == 200 else {}
        if not printed:
            printed = True
            print(f"{'project':<40} {'branch':<24} {'gitlab':<10} {'github':<10} state")
        for branch_name in sorted(set(gl_heads) | set(gh_heads)):
            left = gl_heads.get(branch_name, "-")
            right = gh_heads.get(branch_name, "-")
            if left == right:
                state = "ok"
            else:
                state = "DRIFT"
                drift += 1
            print(f"{project['path_with_namespace']:<40} {branch_name:<24} "
                  f"{left:<10} {right:<10} {state}")
    print(f"\n{drift} drifted branch(es)")


def main(argv):
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(prog="mirror.py")
    parser.add_argument("--dry-run", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("discover")
    single = sub.add_parser("sync")
    single.add_argument("project")
    sub.add_parser("sync-all")
    sub.add_parser("provision-all")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    cfg()

    if args.cmd == "list":
        cmd_list()
    elif args.cmd == "discover":
        cmd_discover()
    elif args.cmd == "sync":
        mirror_one(args.project, dry=args.dry_run)
    elif args.cmd == "sync-all":
        cmd_sync_all(dry=args.dry_run)
    elif args.cmd == "provision-all":
        cmd_provision()
    elif args.cmd == "status":
        cmd_status()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
