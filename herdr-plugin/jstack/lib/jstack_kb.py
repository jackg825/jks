#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

HOME = os.environ.get("JSTACK_HOME") or os.path.expanduser("~/.local/share/jstack")
KB = os.environ.get("JSTACK_KB_DIR") or os.path.expanduser("~/agent-kb")
INDEX = os.path.join(HOME, "kb-index.db")
TYPES = {"map": "map", "flow": "flows", "contract": "contracts", "decision": "decisions",
         "pitfall": "pitfalls", "runbook": "runbooks"}
LISTS = ("repos", "modules", "tags", "links", "depends_on", "used_by")
ORDER = ("id", "title", "type", "repos", "modules", "tags", "depends_on", "used_by", "status",
         "verified", "source", "date", "supersedes", "superseded_by", "links")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
STOP = set("a an and are as at be by for from has in is it of on or that the this to was will with".split())


def parse(path):
    text = open(path, encoding="utf-8").read()
    meta, body = {}, text
    if text.startswith("---\n"):
        head, _, body = text[4:].partition("\n---\n")
        for line in head.splitlines():
            key, sep, value = line.partition(":")
            if not sep:
                continue
            key, value = key.strip(), value.strip()
            if key in LISTS:
                meta[key] = [v.strip() for v in value.strip("[]").split(",") if v.strip()]
            else:
                meta[key] = value
    for key in LISTS:
        meta.setdefault(key, [])
    return meta, body.strip()


def dump(meta, body):
    lines = []
    for key in ORDER:
        if key not in meta or (key in ("depends_on", "used_by") and meta.get("type") != "map"):
            continue
        value = meta[key]
        lines.append(f"{key}: [{', '.join(value)}]" if key in LISTS else f"{key}: {value}")
    return "---\n" + "\n".join(lines) + "\n---\n\n" + body.strip() + "\n"


def notes():
    for root, dirs, files in os.walk(KB):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.endswith(".md") and root != KB:
                path = os.path.join(root, name)
                meta, body = parse(path)
                meta.setdefault("id", os.path.splitext(name)[0])
                yield path, meta, body


def by_id():
    return {meta["id"]: (path, meta, body) for path, meta, body in notes()}


def index_db(force=False):
    os.makedirs(HOME, exist_ok=True)
    stamp_src = []
    for root, dirs, files in os.walk(KB):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        stamp_src += [os.path.getmtime(os.path.join(root, f)) for f in files if f.endswith(".md")]
    stamp = f"{len(stamp_src)}:{max(stamp_src, default=0)}:{KB}"
    db = sqlite3.connect(INDEX)
    db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    row = db.execute("SELECT v FROM meta WHERE k='stamp'").fetchone()
    if force or not row or row[0] != stamp:
        db.execute("DROP TABLE IF EXISTS notes")
        db.execute("CREATE VIRTUAL TABLE notes USING fts5(id UNINDEXED, title, tags, body, tokenize='unicode61')")
        for path, meta, body in notes():
            db.execute("INSERT INTO notes VALUES (?,?,?,?)",
                       (meta["id"], meta.get("title", ""), " ".join(meta["tags"] + meta["modules"]), body))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('stamp', ?)", (stamp,))
        db.commit()
    return db


def words_of(text):
    return list(dict.fromkeys(w for w in re.findall(r"\w{2,}", text.lower()) if w not in STOP))[:24]


def fts(text, limit):
    words = words_of(text)
    if not words:
        return []
    rows = index_db().execute(
        "SELECT id, title, tags, body FROM notes WHERE notes MATCH ? ORDER BY bm25(notes, 0, 4.0, 2.0, 1.0) LIMIT ?",
        (" OR ".join(f'"{w}"' for w in words), limit),
    ).fetchall()
    need = min(2, len(words))
    out = []
    for nid, title, tags, body in rows:
        have = set(re.findall(r"\w{2,}", f"{title} {tags} {body}".lower()))
        if len(set(words) & have) >= need:
            out.append(nid)
    cjk = [w for w in words if CJK.search(w)]
    if cjk:
        for path, meta, body in notes():
            text = f"{meta.get('title', '')} {' '.join(meta['tags'] + meta['modules'])} {body}".lower()
            if meta["id"] not in out and any(w in text for w in cjk):
                out.append(meta["id"])
    return out[:limit]


def live(meta):
    return meta.get("status") != "superseded"


def module_hit(meta, repo, paths):
    for module in meta["modules"]:
        m_repo, _, m_path = module.partition("/")
        if m_repo != repo:
            continue
        if not paths:
            return True
        for p in paths:
            if p.startswith(m_path) or m_path.startswith(p):
                return True
    return False


def git(*args, cwd=None):
    return subprocess.run(["git", "-C", cwd or KB, *args], capture_output=True, text=True)


def commit(rel, message):
    if os.path.isdir(os.path.join(KB, ".git")):
        git("add", rel)
        git("commit", "-q", "-m", message)


def csv(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def cmd_add(a):
    repos = csv(a.repos) or ([a.project] if a.project else [])
    if a.type not in TYPES:
        print(f"type must be one of: {', '.join(TYPES)}", file=sys.stderr)
        return 2
    if any(not NAME.match(r) for r in repos):
        print("repo names: letters, digits, dot, underscore, hyphen", file=sys.stderr)
        return 2
    body = sys.stdin.read().strip()
    if not body:
        print("the note body is read from stdin and must not be empty", file=sys.stderr)
        return 2
    slug = re.sub(r"[^a-z0-9]+", "-", a.title.lower()).strip("-")[:60]
    if len(slug) < 3:
        slug = f"{slug or 'note'}-{hashlib.sha1(a.title.encode('utf-8')).hexdigest()[:8]}"
    nid = a.id or (f"repo-{repos[0]}" if a.type == "map" and repos else f"{a.type}-{slug}")
    folder = os.path.join(KB, TYPES[a.type], "repos" if a.type == "map" else "")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{repos[0] if a.type == 'map' and repos else slug}.md")
    existing = by_id()
    if (os.path.exists(path) or nid in existing) and not a.replace:
        print(f"exists: {nid} (use --replace to overwrite)", file=sys.stderr)
        return 5
    meta = {"id": nid, "title": a.title, "type": a.type, "repos": repos, "modules": csv(a.modules),
            "tags": csv(a.tags), "status": a.status, "verified": a.verified or "", "source": a.source or "",
            "date": time.strftime("%Y-%m-%d"), "links": csv(a.links)}
    if a.type == "map":
        meta["depends_on"], meta["used_by"] = csv(a.depends_on), csv(a.used_by)
    with open(path, "w", encoding="utf-8") as f:
        f.write(dump(meta, body))
    commit(os.path.relpath(path, KB), f"kb: {a.type}: {a.title}")
    print(nid)
    return 0


def cmd_search(a):
    table = by_id()
    out = []
    for nid in fts(" ".join(a.query), 60):
        path, meta, body = table[nid]
        if not live(meta) and not a.all:
            continue
        if a.repo and meta["repos"] and a.repo not in meta["repos"]:
            continue
        if a.type and meta.get("type") != a.type:
            continue
        if a.module and not any(m.startswith(a.module) for m in meta["modules"]):
            continue
        out.append({"id": nid, "type": meta.get("type"), "repos": meta["repos"], "status": meta.get("status"),
                    "title": meta.get("title"), "path": os.path.relpath(path, KB)})
    out = out[:a.limit]
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        for n in out:
            print(f"{n['id']}  [{n['type']}; {','.join(n['repos']) or 'all repos'}; {n['status']}]\n  {n['title']}")
    return 0


def find(ref):
    table = by_id()
    if ref in table:
        return table[ref]
    path = os.path.realpath(os.path.join(KB, ref))
    if path.startswith(os.path.realpath(KB) + os.sep) and os.path.isfile(path):
        meta, body = parse(path)
        return path, meta, body
    return None


def cmd_show(a):
    hit = find(a.ref)
    if not hit:
        print("not a note in the kb", file=sys.stderr)
        return 2
    sys.stdout.write(open(hit[0], encoding="utf-8").read())
    return 0


def neighbours(table, repo):
    hit = table.get(f"repo-{repo}")
    if not hit:
        return None, set()
    return hit, set(hit[1]["depends_on"]) | set(hit[1]["used_by"])


def select(repo, paths, text, limit):
    table = by_id()
    picked, why = [], {}

    def take(nid, reason):
        if nid in table and nid not in why and live(table[nid][1]) and table[nid][1].get("type") != "map":
            why[nid] = reason
            picked.append(nid)

    for nid, (path, meta, body) in table.items():
        if module_hit(meta, repo, paths):
            take(nid, "covers the same module")
    repo_map, near = neighbours(table, repo)
    for nid, (path, meta, body) in table.items():
        if meta.get("type") in ("contract", "flow") and repo in meta["repos"] and near & set(meta["repos"]):
            take(nid, "is an interface with " + ", ".join(sorted(near & set(meta["repos"]))))
    for nid in fts(text, 40):
        meta = table[nid][1] if nid in table else None
        if meta and (not meta["repos"] or repo in meta["repos"]):
            take(nid, "matches the task text")
    return table, repo_map, picked[:limit], why


def cmd_context(a):
    repo = a.repo or a.project
    task = json.load(open(a.task_file, encoding="utf-8")) if a.task_file else {}
    paths = csv(a.paths) or list(task.get("scope", {}).get("paths", []))
    parts = [str(task.get(k, "")) for k in ("title", "goal", "problem")]
    parts += [c.get("text", "") for c in task.get("acceptance", []) if isinstance(c, dict)]
    table, repo_map, picked, why = select(repo, paths, " ".join(parts), a.limit)
    if not picked and not repo_map:
        return 0
    print("# Prior knowledge for this task\n")
    print("Notes from earlier work. Treat them as hints: check each against the current code before relying on it.\n")
    if repo_map:
        meta, body = repo_map[1], repo_map[2]
        print(f"## Map: {repo}\n\nDepends on: {', '.join(meta['depends_on']) or 'none'}. "
              f"Used by: {', '.join(meta['used_by']) or 'none'}.\n\n{body[:a.chars]}\n")
    for nid in picked:
        path, meta, body = table[nid]
        print(f"## {meta.get('title', nid)}\n\n`{nid}` ({meta.get('type')}; {', '.join(meta['repos']) or 'all repos'}; "
              f"{meta.get('status', 'unconfirmed')}; {meta.get('date', 'undated')}). Included because it {why[nid]}.\n\n"
              f"{body[:a.chars]}\n")
    return 0


def cmd_map(a):
    table = by_id()
    repo_map, near = neighbours(table, a.repo)
    if not repo_map:
        print(f"no map note for {a.repo}: add one with `kb add --type map --repos {a.repo}`", file=sys.stderr)
        return 2
    sys.stdout.write(open(repo_map[0], encoding="utf-8").read())
    print("\n# Notes shared with neighbours")
    for nid, (path, meta, body) in sorted(table.items()):
        if live(meta) and a.repo in meta["repos"] and near & set(meta["repos"]):
            print(f"- {nid} [{meta.get('type')}; {', '.join(meta['repos'])}] {meta.get('title')}")
    return 0


def cmd_related(a):
    table = by_id()
    if a.id not in table:
        print("unknown id", file=sys.stderr)
        return 2
    meta = table[a.id][1]
    for nid, (path, other, body) in sorted(table.items()):
        if nid == a.id:
            continue
        reasons = []
        if nid in meta["links"] or a.id in other["links"]:
            reasons.append("linked")
        shared = set(meta["modules"]) & set(other["modules"])
        if shared:
            reasons.append("module " + ", ".join(sorted(shared)))
        if reasons:
            print(f"- {nid} [{other.get('type')}; {other.get('status')}] {other.get('title')} ({'; '.join(reasons)})")
    return 0


def cmd_supersede(a):
    table = by_id()
    if a.old not in table or a.by not in table:
        print("both ids must exist", file=sys.stderr)
        return 2
    for nid, key, value, status in ((a.old, "superseded_by", a.by, "superseded"), (a.by, "supersedes", a.old, None)):
        path, meta, body = table[nid]
        meta[key] = value
        if status:
            meta["status"] = status
        with open(path, "w", encoding="utf-8") as f:
            f.write(dump(meta, body))
        git("add", os.path.relpath(path, KB))
    if os.path.isdir(os.path.join(KB, ".git")):
        git("commit", "-q", "-m", f"kb: {a.old} superseded by {a.by}")
    return 0


def cmd_lint(a):
    problems, seen = [], {}
    all_notes = list(notes())
    ids = {meta["id"] for _, meta, _ in all_notes}
    mapped = {r for _, meta, _ in all_notes if meta.get("type") == "map" for r in meta["repos"]}
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - a.days * 86400))
    for path, meta, body in all_notes:
        rel = os.path.relpath(path, KB)

        def bad(message):
            problems.append(f"{rel}: {message}")

        for key in ("id", "title", "type", "status", "date"):
            if not meta.get(key):
                bad(f"missing {key}")
        kind = meta.get("type")
        if kind and kind not in TYPES:
            bad(f"unknown type {kind}")
        elif kind and not rel.startswith(TYPES[kind] + os.sep):
            bad(f"type {kind} belongs under {TYPES[kind]}/")
        if meta["id"] in seen:
            bad(f"duplicate id, also in {seen[meta['id']]}")
        seen[meta["id"]] = rel
        for repo in meta["repos"] + meta["depends_on"] + meta["used_by"]:
            if repo not in mapped:
                bad(f"repo {repo} has no map note")
        for module in meta["modules"]:
            if module.partition("/")[0] not in meta["repos"]:
                bad(f"module {module} is not under one of its repos")
        for link in meta["links"] + [meta.get(k) for k in ("supersedes", "superseded_by") if meta.get(k)]:
            if link not in ids:
                bad(f"link to unknown id {link}")
        if meta.get("status") == "unconfirmed" and meta.get("date", "9999") < cutoff:
            bad(f"unconfirmed for more than {a.days} days: confirm, fix or supersede")
        if kind != "map" and not body:
            bad("empty body")
    for p in problems:
        print(p)
    print(f"{len(all_notes)} notes, {len(problems)} problems")
    return 1 if problems else 0


def cmd_stale(a):
    count = 0
    for path, meta, body in notes():
        if not live(meta):
            continue
        for module in meta["modules"]:
            repo, _, sub = module.partition("/")
            if repo != a.repo:
                continue
            r = git("log", "-1", "--format=%cs %h %s", "--", sub or ".", cwd=a.repo_dir)
            if r.returncode == 0 and r.stdout.strip() and r.stdout[:10] > meta.get("date", ""):
                print(f"{meta['id']} (dated {meta.get('date')}): {module} changed since, {r.stdout.strip()}")
                count += 1
                break
    print(f"{count} notes may be stale")
    return 0


def cmd_index(a):
    print(index_db(force=True).execute("SELECT COUNT(*) FROM notes").fetchone()[0], "notes indexed")
    return 0


def cmd_sync(a):
    if not os.path.isdir(os.path.join(KB, ".git")):
        print(f"{KB} is not a git repository", file=sys.stderr)
        return 2
    if not git("remote").stdout.strip():
        print("no git remote configured; nothing to sync", file=sys.stderr)
        return 2
    for args in (("pull", "--rebase", "-q"), ("push", "-q")):
        r = git(*args)
        if r.returncode:
            print(f"git {args[0]} failed: {r.stderr.strip()}", file=sys.stderr)
            return 1
    index_db(force=True)
    print("synced")
    return 0


def main():
    p = argparse.ArgumentParser(prog="jstack kb")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("--type", default="pitfall")
    s.add_argument("--title", required=True)
    for name in ("repos", "modules", "tags", "links", "depends-on", "used-by", "id", "source", "verified", "project"):
        s.add_argument(f"--{name}")
    s.add_argument("--status", choices=["confirmed", "unconfirmed"], default="unconfirmed")
    s.add_argument("--replace", action="store_true")
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("search")
    s.add_argument("query", nargs="+")
    for name in ("repo", "type", "module"):
        s.add_argument(f"--{name}")
    s.add_argument("--project", dest="repo")
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("show")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("context")
    for name in ("repo", "project", "paths", "task-file"):
        s.add_argument(f"--{name}")
    s.add_argument("--limit", type=int, default=4)
    s.add_argument("--chars", type=int, default=1200)
    s.set_defaults(fn=cmd_context)
    s = sub.add_parser("map")
    s.add_argument("repo")
    s.set_defaults(fn=cmd_map)
    s = sub.add_parser("related")
    s.add_argument("id")
    s.set_defaults(fn=cmd_related)
    s = sub.add_parser("supersede")
    s.add_argument("old")
    s.add_argument("--by", required=True)
    s.set_defaults(fn=cmd_supersede)
    s = sub.add_parser("lint")
    s.add_argument("--days", type=int, default=90)
    s.set_defaults(fn=cmd_lint)
    s = sub.add_parser("stale")
    s.add_argument("--repo", required=True)
    s.add_argument("--repo-dir", required=True)
    s.set_defaults(fn=cmd_stale)
    sub.add_parser("index").set_defaults(fn=cmd_index)
    sub.add_parser("sync").set_defaults(fn=cmd_sync)
    a = p.parse_args()
    sys.exit(a.fn(a))


if __name__ == "__main__":
    main()
