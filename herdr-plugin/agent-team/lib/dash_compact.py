import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_common as c

PAD = "  "


def section(title, count, inner, count_style=""):
    return [c.render([PAD, (title, "b"), "  ", (str(count), count_style or "d")], inner + 2)]


def build(snap, cols, height, footer):
    inner = max(20, cols - 4)
    now = snap["now"]
    waiting, running, finished = snap["waiting"], snap["running"], snap["finished"]
    tags = [c.run_tag(x) for x in waiting + running + finished]
    pw = max([c.width(t) for t in tags] + [8])
    pw = min(pw, 26, max(10, inner // 3))

    title = c.render([PAD, ("Agent Team", "b")], cols)
    stamp = time.strftime("%H:%M", time.localtime(now))
    out = [title + " " * max(1, cols - c.width(title) - len(stamp) - 2) + c.paint(stamp, "d")]
    summary = [PAD, (f"{len(running)}/{snap['capacity']} running", ""), ("  ·  ", "d"),
               (f"{len(waiting)} waiting", "yellow" if waiting else ""), ("  ·  ", "d"),
               (f"{snap['done_today']} approved today", ""), ("  ·  ", "d"), (f"{c.money(snap['cost_today'])} today", "")]
    out.append(c.render(summary, cols))
    if not snap["exists"]:
        out.append(c.render([PAD, (f"no database at {snap['path']}", "d")], cols))
    out.append("")

    out += section("Waiting for you", len(waiting), inner, "yellow" if waiting else "d")
    if not waiting:
        out.append(c.render([PAD, ("  nothing needs you", "d")], cols))
    for e in waiting:
        qw = inner - 2 - 6 - 2 - pw - 2
        q = c.clean(e.get("question"))
        first = c.wrap(q, qw)[0] if inner >= 100 else c.trunc(q, qw)
        out.append(c.render([PAD, "  ", (c.fit(c.ago(now - e["at"]), 6, ">"), "yellow"), "  ",
                             c.fit(c.run_tag(e), pw), "  ", first], cols))
        rest = q[len(first):].strip() if inner >= 100 else ""
        if rest:
            out.append(c.render([PAD, " " * (2 + 6 + 2 + pw + 2), c.trunc(rest, qw)], cols))
    out.append("")

    out += section("Running", len(running), inner)
    if not running:
        out.append(c.render([PAD, ("  no tasks running", "d")], cols))
    for r in running:
        stage = r.get("stage") or "—"
        if r.get("stage_at"):
            stage = f"{stage} {c.ago(now - r['stage_at'])}"
        segs = [PAD, "  ", c.fit(c.run_tag(r), pw), "  ", (c.fit(c.round_text(r), 5), "d"), "  ",
                (c.fit(stage, 13), "yellow" if r.get("stage") == "needs_human" else "b"), "  ",
                c.fit(c.ago(now - (r.get("started_at") or now)), 6, ">"), "  "]
        if r.get("stale"):
            segs.append(("lease expired", "red"))
        else:
            segs.append((c.harness_text(r), "d"))
        out.append(c.render(segs, cols))
    out.append("")

    head = section("Finished · last 24h", len(finished), inner)
    budget = height - len(out) - len(head) - (2 if footer else 0) - 1
    shown = finished if len(finished) <= budget else finished[:max(0, budget - 1)]
    out += head
    if not finished:
        out.append(c.render([PAD, ("  nothing finished", "d")], cols))
    for r in shown:
        res = r.get("result") or r.get("state") or "?"
        n = r.get("round") or 1
        out.append(c.render([PAD, "  ", (c.fit(res, 11), c.result_style(r.get("result"), r.get("state"))), "  ",
                             c.fit(c.run_tag(r), pw), "  ", (c.fit(f"{n} round" + ("s" if n != 1 else ""), 8), "d"),
                             "  ", c.fit(c.money(r.get("cost_usd")), 7, ">"), "  ",
                             (c.fit(c.ago(now - (r.get("ended_at") or now)) + " ago", 12), "d"),
                             (c.harness_text(r) if inner >= 100 else "", "d")], cols))
    if len(shown) < len(finished):
        out.append(c.render([PAD, "  ", (f"+{len(finished) - len(shown)} more", "d")], cols))
    if finished:
        total = sum(r.get("cost_usd") or 0 for r in finished)
        ok = sum(1 for r in finished if r.get("result") == "approved")
        out.append(c.render([PAD, "  ", (f"{ok}/{len(finished)} approved · {c.money(total)} total", "d")], cols))
    if footer:
        while len(out) < height - 1:
            out.append("")
        out = out[:height - 1]
        out.append(c.render([PAD, ("q", "b"), (" close   ", "d"), ("r", "b"), (" refresh", "d")], cols))
    return out


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        cols, height = c.term_size()
        print("\n".join(build(c.load(), cols, 10 ** 6, False)))
        return
    with c.Screen() as scr:
        snap = c.load()
        while True:
            cols, height = c.term_size()
            scr.draw(build(snap, cols, height, True))
            scr.resized = False
            key = None
            while key is None and not scr.resized:
                key = scr.key(0.5)
            if key in ("q", "esc", "enter", "eof", "Q"):
                break
            if key in ("r", "R"):
                snap = c.load()


if __name__ == "__main__":
    main()
