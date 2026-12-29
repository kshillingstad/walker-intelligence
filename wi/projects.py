"""Live lookup of the git repositories on this machine. No index or cache: a scan takes a few milliseconds."""
import os
import re

SKIP = {"node_modules", "target", "result", "__pycache__", "venv", "site-packages", "vendor", "models"}
MAX_DIRS = 5000
HINTS = {"project", "projects", "repo", "repos", "repository", "repositories", "code", "codebase",
         "pr", "prs", "pull", "pulls", "issue", "issues", "branch", "branches", "commit", "commits", "diff", "merge"}
PLACED = {"in", "for", "on"}
CONFIG_LIMIT = 65536


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read(CONFIG_LIMIT)
    except OSError:
        return ""


def parse_remote(url):
    """(host, "owner/name") from an https, ssh or scp-style url, or ("", "")."""
    url = url.strip()
    m = (re.fullmatch(r"[a-z+]+://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)", url)
         or re.fullmatch(r"(?:[^@/\s]+@)?([^/:\s]+):(?!//)(.+)", url))
    if not m:
        return "", ""
    parts = [p for p in re.sub(r"\.git/?$", "", m[2]).strip("/").split("/") if p]
    return (m[1].lower(), "/".join(parts[-2:])) if len(parts) >= 2 else ("", "")


def origin(config_path):
    """The origin url read straight from a git config file; git is never run."""
    section = ""
    for line in read(config_path).splitlines():
        line = line.strip()
        if line.startswith("["):
            section = re.sub(r"\s+", " ", line)
        elif section == '[remote "origin"]' and (m := re.fullmatch(r"url\s*=\s*(.+)", line)):
            return parse_remote(m[1])
    return "", ""


def worktree_main(git_file):
    """The main repository path named by a worktree's `gitdir:` line, or ""."""
    m = re.match(r"gitdir:\s*(.+?)\s*$", read(git_file).split("\n", 1)[0])
    if m and "/.git/worktrees/" in m[1]:
        return m[1].split("/.git/worktrees/")[0]
    return ""


def record(path, kind):
    main = ""
    if kind == "worktree":
        main = worktree_main(os.path.join(path, ".git"))
    host, remote = origin(os.path.join(main or path, ".git", "config"))
    return {"name": os.path.basename(path), "path": path, "kind": kind, "remote": remote, "host": host, "main": main}


def settings(env):
    from wi import config
    cfg = config.load(env)
    home = env.get("HOME") or ""
    expand = lambda p: os.path.join(home, p[2:]) if p.startswith("~/") and home else (home if p == "~" else p)
    roots = [expand(r) for r in cfg["project_roots"]] or ([home] if home else [])
    return roots, cfg["project_depth"], [expand(x).rstrip("/") for x in cfg["project_exclude"]]


def scan(env=None):
    """Every repository under the configured roots, sorted by path. Never reads source files."""
    env = os.environ if env is None else env
    roots, depth, exclude = settings(env)
    found, seen, visited = [], set(), 0
    stack = [(os.path.abspath(r), 0) for r in reversed(roots) if r]
    while stack and visited < MAX_DIRS:
        path, level = stack.pop()
        if path in seen or any(path == x or path.startswith(x + "/") for x in exclude):
            continue
        seen.add(path)
        visited += 1
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        git = next((e for e in entries if e.name == ".git"), None)
        if git:
            try:
                found.append(record(path, "repository" if git.is_dir(follow_symlinks=False) else "worktree"))
            except OSError:
                pass
            continue
        if level >= depth:
            continue
        for e in reversed(entries):
            try:
                if not e.name.startswith(".") and e.name not in SKIP and e.is_dir(follow_symlinks=False):
                    stack.append((e.path, level + 1))
            except OSError:
                pass
    return sorted(found, key=lambda p: p["path"])


def norm(text):
    """Lowercase with "-", "_", "." and spaces alike."""
    return re.sub(r"[\s._-]+", " ", str(text).lower()).strip()


def words(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def strength(project, text, how):
    """Weak: a single plain word inside a longer sentence, unless a project word sits next to it or the sentence ends "in <name>".

    Names are often ordinary words, so "why does my code produce core dumps" must not pick a project called core.
    """
    name, tokens = words(project["name"]), words(text).split()
    if not (how in ("word", "phrase") and name.isalpha() and len(name) <= 12 and len(tokens) > 1):
        return "strong"
    at = tokens.index(name)
    near = HINTS & set(tokens[max(at - 1, 0):at + 2])
    return "strong" if near or (at == len(tokens) - 1 and tokens[at - 1] in PLACED) else "weak"


def pick(found, how, text):
    if len(found) == 1:
        return {**found[0], "strength": strength(found[0], text, how)}, how
    return None, "ambiguous" if found else "none"


def resolve_all(text, env=None, projects=None):
    """{"project", "how", "strength", "candidates"}. how: name, remote, word, phrase, prefix, ambiguous, none."""
    projects = scan(env) if projects is None else projects
    t, w = norm(text), words(text)
    out = {"project": None, "how": "none", "strength": None, "candidates": []}
    if not t:
        return out
    found = [p for p in projects if norm(p["name"]) == t]
    how = "name"
    if not found:
        how = "remote"
        found = [p for p in projects if p["remote"] and t in (norm(p["remote"]), norm(p["remote"].split("/")[-1]))]
    if not found:
        names = {p["name"]: words(p["name"]) for p in projects}
        hits = [(len(n), p) for p in projects if len(n := names[p["name"]]) >= 3 and f" {n} " in f" {w} "]
        if hits:
            top = max(size for size, _ in hits)
            found = [p for size, p in hits if size == top]
            how = "word" if " " not in words(found[0]["name"]) else "phrase"
    if not found and len(t) >= 4:
        how = "prefix"
        found = [p for p in projects if norm(p["name"]).startswith(t)]
    project, how = pick(found, how, text)
    out.update(project=project, how=how, candidates=found if how == "ambiguous" else [])
    out["strength"] = project["strength"] if project else None
    return out


def resolve(text, env=None, projects=None):
    """(project or None, how). The project carries "strength"; the ambiguity candidates are in resolve_all."""
    r = resolve_all(text, env, projects)
    return r["project"], r["how"]
