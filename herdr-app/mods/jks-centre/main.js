import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { exec, props, theme, run, notify, window, checking, setBadge } from "herdr";

const TABS = [["overview", "總覽"], ["backlog", "待辦"], ["history", "歷史"], ["review", "回顧"]];
const WINDOWS = ["24h", "7d", "30d", "全部"];
const STATUS = { needs_you: "待你", running: "執行中", paused: "已暫停", review: "待審", done: "完成", cancelled: "已取消", draft: "草稿", queued: "已排隊" };
const REWORK = [["checks-failed", "檢查未通過"], ["changes-requested", "審查要求修改"], ["harness-error", "工具錯誤"], ["interrupted", "中斷"]];

const ago = (s) => {
  if (s === null || s === undefined) return "—";
  s = Math.max(0, Math.floor(s));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
  return `${Math.floor(s / 86400)}d${Math.floor((s % 86400) / 3600)}h`;
};
const target = (projects, chosen) => (projects ?? []).find((p) => p.name === chosen) ?? (projects ?? []).find((p) => p.home) ?? null;
const newTicket = (title, project) => (project && !project.home ? { args: ["new", title, "--repo", project.repo], cwd: project.repo } : { args: ["new", title], cwd: undefined });
const money = (x) => (x === null || x === undefined || Number(x) === 0 ? "—" : `$${Number(x).toFixed(2)}`);
const tokens = (n) => (!n ? "—" : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n));
const pct = (a, b) => (b ? `${Math.round((100 * (a || 0)) / b)}%` : "—");
const clock = (ts) => {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const two = (n) => String(n).padStart(2, "0");
  return Date.now() / 1000 - ts < 86400 ? `${two(d.getHours())}:${two(d.getMinutes())}` : `${two(d.getMonth() + 1)}-${two(d.getDate())}`;
};

export default class JksCentre extends View {
  init(_props, cx) {
    this.snap = null;
    this.error = null;
    const start = props() ?? {};
    this.tab = TABS.some(([id]) => id === start.tab) ? start.tab : "overview";
    this.win = 1;
    this.open = start.open ?? null;
    this.detail = null;
    this.mode = null;
    this.busy = false;
    this.seq = 0;
    this.flash = null;
    this.title = "";
    this.text = "";
    this.chosen = null;
    this.picking = false;
    this.newInput = InputState.new({ placeholder: "新工單標題，Enter 建立草稿" });
    this.newInput.on("change", (_e, cx) => { this.title = this.newInput.value(); cx.notify(); });
    this.newInput.on("submit", (_e, cx) => this.create(cx));
    this.reply = InputState.new({ placeholder: "" });
    this.reply.on("change", (_e, cx) => { this.text = this.reply.value(); cx.notify(); });
    this.reply.on("submit", (_e, cx) => this.submit(cx));
    if (checking()) return;
    this.ticks = 0;
    cx.timer.every(3000, (cx) => {
      this.ticks += 1;
      if (window()?.visible !== false || this.ticks % 5 === 0) this.refresh(cx);
    });
    this.refresh(cx);
  }

  jks(args, cwd) {
    const p = props() ?? {};
    const env = Object.entries(p.env ?? {}).map(([k, v]) => `${k}=${v}`);
    return exec("/usr/bin/env", [...env, "JKS_UI=herdr-app", p.jks ?? "jks", ...args], { cwd: cwd ?? p.repo, timeout: 60000 });
  }

  refresh(cx) {
    const seq = ++this.seq;
    const win = this.win;
    cx.spawn(async (cx) => {
      try {
        const home = (props() ?? {}).repo;
        const r = await this.jks(home ? ["ui", "snapshot", String(win), "--repo", home] : ["ui", "snapshot", String(win)]);
        if (seq !== this.seq) return;
        if (r.code !== 0 && !r.stdout) throw new Error((r.stderr || "jks ui snapshot failed").trim());
        this.snap = JSON.parse(r.stdout);
        this.error = this.snap.error ?? null;
        const n = this.snap.counts?.needs ?? 0;
        if (n !== this.badge) { this.badge = n; setBadge(n ? String(n) : null); }
        if (this.open) await this.loadDetail(this.open);
      } catch (e) {
        if (seq !== this.seq) return;
        this.error = String(e?.message ?? e);
      }
      cx.notify();
    });
  }

  async loadDetail(ref) {
    const r = await this.jks(["ui", "detail", ref]);
    if (this.open !== ref) return;
    this.detail = r.code === 0 ? JSON.parse(r.stdout) : null;
  }

  act(cx, args, row, label) {
    if (this.busy) return;
    this.busy = true;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await this.jks(args, row?.repo_dir || undefined);
        const out = (r.code === 0 ? r.stdout : r.stderr || r.stdout).trim().split("\n").pop() || label;
        this.flash = { text: r.code === 0 ? out : `${label} 失敗：${out}`, ok: r.code === 0 };
        if (r.code !== 0) notify({ title: `${label} 失敗`, body: out, level: "error" });
      } catch (e) {
        this.flash = { text: `${label} 失敗：${e?.message ?? e}`, ok: false };
      }
      this.busy = false;
      this.mode = null;
      this.reply.set_value("");
      this.text = "";
      this.refresh(cx);
      cx.notify();
    });
  }

  create(cx) {
    if (this.busy) return;
    const title = this.title.trim();
    if (!title) return;
    this.newInput.set_value("");
    this.title = "";
    this.picking = false;
    const project = target(this.snap?.projects, this.chosen);
    const { args, cwd } = newTicket(title, project);
    this.act(cx, args, cwd ? { repo_dir: cwd } : null, project && !project.home ? `建立工單（${project.name}）` : "建立工單");
  }

  picker(t) {
    const projects = this.snap?.projects ?? [];
    if (projects.length < 2) return [];
    const cur = target(projects, this.chosen);
    const chip = this.button(t, "new-project", `→ ${cur?.name ?? "?"} ▾`, (cx) => { this.picking = !this.picking; cx.notify(); });
    if (!this.picking) return [chip];
    return [chip, h_flex().px(12).pb(6).gap(6).flex_wrap().items_center()
      .child(div().text_size(11.5).text_color(t.dim).child("開到哪個專案："))
      .children(projects.map((p) => this.button(t, `new-project-${p.name}`, p.name,
        (cx) => { this.chosen = p.name; this.picking = false; cx.notify(); }, p.name === cur?.name ? "primary" : undefined)))];
  }

  submit(cx) {
    const m = this.mode;
    if (!m) return;
    const text = this.text.trim();
    if (m.kind === "answer") { if (text) this.act(cx, ["answer", String(m.row.esc_id), "--text", text], m.row, `回答 ${m.row.ref}`); }
    else if (m.kind === "note") { if (text) this.act(cx, ["note", m.row.ref, text, "--replace"], m.row, `備註 ${m.row.ref}`); }
    else if (m.kind === "retry") this.act(cx, text ? ["retry", m.row.ref, text] : ["retry", m.row.ref], m.row, `重試 ${m.row.ref}`);
  }

  ask(cx, kind, row, placeholder) {
    this.mode = { kind, row };
    this.reply.set_value(kind === "note" ? row.note ?? "" : "");
    this.text = this.reply.value();
    this.hint = placeholder;
    this.reply.focus();
    cx.notify();
  }

  toggle(cx, row) {
    this.mode = null;
    if (this.open === row.ref) { this.open = null; this.detail = null; cx.notify(); return; }
    this.open = row.ref;
    this.detail = null;
    cx.notify();
    cx.spawn(async (cx) => { await this.loadDetail(row.ref); cx.notify(); });
  }

  color(t, row) {
    const s = row.status;
    if (s === "needs_you" || s === "paused") return t.blocked;
    if (s === "running") return t.working;
    if (s === "review") return t.done;
    if (s === "cancelled") return t.dim;
    if (s === "done") return row.result && row.result !== "approved" ? t.ansi1 : t.done;
    return t.idle;
  }

  button(t, id, text, action, kind) {
    const primary = kind === "primary";
    const danger = kind === "danger";
    return h_flex().id(id).h(26).px(10).items_center().rounded(7).border_1()
      .border_color(primary ? t.solid : t.input).bg(primary ? t.solid : t.raised)
      .text_color(primary ? t.solid_foreground : danger ? t.ansi1 : t.foreground).text_size(12).cursor_pointer()
      .hover((s) => s.opacity(0.85)).on_click((_e, cx) => { cx.stop_propagation(); action(cx); }).child(text);
  }

  actions(t, row, d) {
    const k = row.ref;
    const out = [];
    const s = row.status;
    if (s === "needs_you" && row.esc_id) out.push(this.button(t, `a-ans-${k}`, "回答", (cx) => this.ask(cx, "answer", row, "輸入回答，Enter 送出後重新排隊"), "primary"));
    if (s === "paused") out.push(this.button(t, `a-resume-${k}`, "繼續", (cx) => this.act(cx, ["resume", k], row, `繼續 ${k}`), "primary"));
    if (s === "review") out.push(this.button(t, `a-close-${k}`, "已合併，結案", (cx) => this.act(cx, ["close", k], row, `結案 ${k}`), "primary"));
    if (s === "draft") out.push(this.button(t, `a-queue-${k}`, "排入佇列", (cx) => this.act(cx, ["queue", k], row, `排入 ${k}`), "primary"));
    if (s === "running" || s === "queued") out.push(this.button(t, `a-pause-${k}`, "暫停", (cx) => this.act(cx, ["pause", k], row, `暫停 ${k}`)));
    if (s !== "running" && s !== "draft" && s !== "queued" && s !== "paused") out.push(this.button(t, `a-retry-${k}`, "重試", (cx) => this.ask(cx, "retry", row, "給下一輪的指示（可留空），Enter 重試")));
    if (s === "needs_you" || s === "review") out.push(this.button(t, `a-rev-${k}`, "只重審", (cx) => this.act(cx, ["review", k], row, `重審 ${k}`)));
    if (s !== "done" && s !== "cancelled") out.push(this.button(t, `a-note-${k}`, "備註", (cx) => this.ask(cx, "note", row, "下次執行時給工作者的備註，Enter 儲存")));
    if (s === "draft" || s === "queued" || s === "running" || s === "paused") out.push(this.button(t, `a-prio-${k}`, `優先 P${row.priority}`, (cx) => this.act(cx, ["prio", k, String((row.priority % 3) + 1)], row, `優先度 ${k}`)));
    if (s === "review" || s === "done" || s === "cancelled") out.push(this.button(t, `a-seen-${k}`, "已讀", (cx) => this.act(cx, ["task", "seen", k], row, `已讀 ${k}`)));
    if (row.pane && /^t[0-9a-z]+$/.test(row.pane) && s === "running") out.push(this.button(t, `a-term-${k}`, "看終端機", () => run("pane.focus", { terminal: row.pane })));
    if (d?.worktree && (s === "review" || s === "needs_you" || s === "paused")) out.push(this.button(t, `a-wt-${k}`, "開 worktree", () => run("tab.new", { name: `${row.task} review`, folder: d.worktree, focus: true })));
    if (s !== "done" && s !== "cancelled") out.push(this.button(t, `a-cancel-${k}`, "取消", (cx) => this.act(cx, ["cancel", k], row, `取消 ${k}`), "danger"));
    return out;
  }

  drawer(t, row) {
    const d = this.detail && this.detail.ref === row.ref ? this.detail : null;
    const meta = [STATUS[row.status] ?? row.status, row.stage, d?.harness, d?.model, d?.cost ? money(d.cost) : null].filter(Boolean).join(" · ");
    const el = v_flex().mx(8).mb(6).p(10).gap(8).rounded(8).bg(t.surface).border_1().border_color(t.border).text_size(12)
      .child(div().text_color(t.muted).child(meta));
    if (row.question) el.child(div().text_color(t.blocked).child(row.esc_kind ? `[${row.esc_kind}] ${row.question}` : row.question));
    if (d?.esc_diagnostic) {
      const diagLines = String(d.esc_diagnostic).split("\n").slice(-6).join("\n");
      el.child(div().p(6).rounded(6).bg(t.background).text_size(11).text_color(t.dim).child(diagLines));
    }
    if (row.note) el.child(div().text_color(t.muted).child(`備註：${row.note}`));
    if (d?.task_file) el.child(div().text_size(11.5).text_color(t.dim).truncate().child(`工單檔：${d.task_file}`));
    if (d?.events?.length) {
      el.child(v_flex().gap(2).children(d.events.slice(0, 6).map((e) =>
        h_flex().gap(8).text_size(11.5).child(div().w(40).text_color(t.dim).child(clock(e.at)))
          .child(div().w(110).text_color(t.muted).truncate().child(e.type ?? ""))
          .child(div().flex_1().text_color(t.dim).truncate().child(e.detail ?? "")))));
    }
    if (this.mode && this.mode.row.ref === row.ref) {
      el.child(div().text_size(11.5).text_color(t.dim).child(this.hint ?? ""))
        .child(Input.new(this.reply).h(30).px(8).rounded(7).border_1().border_color(t.accent).bg(t.background).text_size(12.5).text_color(t.foreground))
        .child(h_flex().gap(6)
          .child(this.button(t, `m-ok-${row.ref}`, "送出", (cx) => this.submit(cx), "primary"))
          .child(this.button(t, `m-no-${row.ref}`, "取消輸入", (cx) => { this.mode = null; cx.notify(); })));
    } else {
      el.child(h_flex().gap(6).flex_wrap().children(this.actions(t, row, d)));
    }
    return el;
  }

  row(t, row, right) {
    const open = this.open === row.ref;
    const line = h_flex().id(`r-${row.ref}`).mx(4).px(8).h(30).gap(8).items_center().rounded(7).cursor_pointer()
      .bg(open ? t.selected : t.chrome).hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.toggle(cx, row))
      .child(div().size(7).rounded(4).bg(this.color(t, row)))
      .child(div().text_size(11.5).text_color(t.muted).child(row.ref))
      .child(div().flex_1().truncate().text_size(12.5).text_color(t.foreground).child(row.title || row.task))
      .child(div().text_size(11.5).text_color(row.status === "needs_you" ? t.blocked : t.dim).child(right ?? row.stage ?? ""))
      .child(div().w(44).text_size(11.5).text_color(t.dim).child(ago(row.age)));
    return open ? v_flex().child(line).child(this.drawer(t, row)) : line;
  }

  section(t, title, sec, color, right) {
    if (!sec || !sec.rows.length) return null;
    const more = sec.total - sec.rows.length;
    return v_flex().gap(1)
      .child(h_flex().px(12).pt(10).pb(4).gap(6).text_size(11.5).font_semibold()
        .child(div().text_color(color ?? t.muted).child(title)).child(div().text_color(t.dim).child(String(sec.total))))
      .children(sec.rows.map((r) => this.row(t, r, right ? right(r) : undefined)))
      .when(more > 0, (el) => el.child(div().px(12).py(4).text_size(11.5).text_color(t.dim).child(`… 另有 ${more} 筆`)));
  }

  empty(t, text) {
    return div().px(12).py(16).text_size(12.5).text_color(t.dim).child(text);
  }

  overview(t, s) {
    const parts = [
      this.section(t, "待你", s.needs, t.blocked, (r) => (r.esc_kind ? r.esc_kind : r.question ? "有問題待回答" : r.stage)),
      this.section(t, "待審", s.review, t.done),
      this.section(t, "執行中", s.running, t.working),
      this.section(t, "剛完成", s.recent),
    ].filter(Boolean);
    return parts.length ? parts : [this.empty(t, "目前沒有需要你處理的事。在上方輸入標題開一張票，或到右邊跟協調者說。")];
  }

  tile(t, label, value, color) {
    return v_flex().flex_1().min_w(84).p(8).gap(2).rounded(8).bg(t.surface).border_1().border_color(t.border)
      .child(div().text_size(16).font_semibold().text_color(color ?? t.foreground).child(value))
      .child(div().text_size(11).text_color(t.dim).child(label));
  }

  review(t, rv) {
    const tot = rv.tot ?? {};
    const done = tot.done ?? 0;
    const durs = rv.durs ?? [];
    const head = h_flex().px(12).pt(10).pb(6).gap(6).items_center().text_size(11.5)
      .child(div().text_color(t.muted).font_semibold().child("期間"))
      .children(WINDOWS.map((w, i) => div().id(`w-${i}`).px(8).h(22).rounded(6).cursor_pointer().bg(i === this.win ? t.selected : t.chrome)
        .text_color(i === this.win ? t.foreground : t.dim).hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => { this.win = i; this.refresh(cx); cx.notify(); }).child(div().pt(3).child(w))));
    if (!tot.runs) return [head, this.empty(t, "這段期間沒有結束的執行。")];
    const daily = rv.daily ?? [];
    const top = Math.max(1, ...daily);
    const hasTok = rv.has_tokens && (tot.tin || tot.tout);
    const out = [head,
      h_flex().px(12).gap(6).flex_wrap()
        .child(this.tile(t, "完成", String(done), t.done))
        .child(this.tile(t, "首輪通過", `${pct(tot.first, done)}`))
        .child(this.tile(t, "平均輪數", (tot.rounds ?? 0).toFixed(1)))
        .child(this.tile(t, "問過你", String(rv.asked ?? 0), rv.asked ? t.blocked : undefined)),
      h_flex().px(12).pt(6).gap(6).flex_wrap()
        .child(this.tile(t, "花費", money(tot.cost ?? 0)))
        .child(this.tile(t, "每張", done ? money((tot.cost ?? 0) / done) : "—"))
        .child(this.tile(t, "執行時間", ago(tot.secs)))
        .child(this.tile(t, "中位數", durs.length ? ago(durs[Math.floor(durs.length / 2)]) : "—")),
      h_flex().px(12).pt(6).gap(6).flex_wrap()
        .child(this.tile(t, "輸入 token", hasTok ? tokens(tot.tin) : "未記錄"))
        .child(this.tile(t, "輸出 token", hasTok ? tokens(tot.tout) : "未記錄"))
        .child(this.tile(t, "未通過", String(tot.failed ?? 0), tot.failed ? t.ansi1 : undefined))
        .child(this.tile(t, "取消", String(rv.cancelled ?? 0))),
      v_flex().px(12).pt(12).gap(4)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child("近 14 天完成數"))
        .child(h_flex().h(44).gap(3).items_end().children(daily.map((n, i) =>
          div().flex_1().h(n ? Math.max(4, Math.round((40 * n) / top)) : 2).rounded(2).bg(n ? t.done : t.border)))),
    ];
    const projs = rv.projects ?? [];
    if (projs.length) {
      const cell = (text, w, color) => div().w(w).text_size(11.5).text_color(color ?? t.muted).child(text);
      out.push(v_flex().px(12).pt(12).gap(3)
        .child(h_flex().gap(4).child(div().flex_1().text_size(11.5).text_color(t.muted).font_semibold().child("依專案"))
          .child(cell("完成", 36, t.dim)).child(cell("首輪", 40, t.dim)).child(cell("花費", 56, t.dim)).child(cell("時間", 52, t.dim)))
        .children(projs.map((p) => h_flex().gap(4)
          .child(div().flex_1().truncate().text_size(12).text_color(t.foreground).child(p.project))
          .child(cell(String(p.done ?? 0), 36)).child(cell(pct(p.first, p.done), 40)).child(cell(money(p.cost ?? 0), 56)).child(cell(ago(p.secs), 52)))));
    }
    const rw = REWORK.filter(([k]) => rv.rework?.[k]);
    if (rw.length) {
      out.push(v_flex().px(12).pt(12).gap(3)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child("重工與失敗原因"))
        .child(div().text_size(12).text_color(t.blocked).child(rw.map(([k, name]) => `${name} ${rv.rework[k]}`).join(" · "))));
    }
    const fk = Object.entries(rv.failures ?? {}).filter(([, n]) => n > 0);
    if (fk.length) {
      out.push(v_flex().px(12).pt(12).gap(3)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child("失敗分類"))
        .child(div().text_size(12).text_color(t.blocked).child(fk.map(([k, n]) => `${k} ${n}`).join(" · "))));
    }
    const tr = [["triage-attempted", "嘗試"], ["triage-resolved", "已修復"], ["triage-escalated", "轉交人工"]].filter(([k]) => rv.triage?.[k]);
    if (tr.length) {
      out.push(v_flex().px(12).pt(12).gap(3)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child("異常分診"))
        .child(div().text_size(12).text_color(t.muted).child(tr.map(([k, name]) => `${name} ${rv.triage[k]}`).join(" · "))));
    }
    const rp = [...(rv.repeats?.checks ?? []).map((r) => ["檢查", r]), ...(rv.repeats?.files ?? []).map((r) => ["檔案", r])];
    if (rp.length) {
      out.push(v_flex().px(12).pt(12).gap(3)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child("重複出現"))
        .children(rp.map(([kind, r]) => h_flex().gap(6).text_size(11.5)
          .child(div().w(30).text_color(t.dim).child(kind))
          .child(div().flex_1().truncate().text_size(12).text_color(t.blocked).child(r.name))
          .child(div().w(40).text_color(t.dim).child(`${r.tickets} 張`)))));
    }
    const les = rv.lessons ?? [];
    out.push(v_flex().px(12).pt(12).gap(6)
      .child(div().text_size(11.5).text_color(t.muted).font_semibold().child(`心得 ${les.length}`))
      .when(!les.length, (el) => el.child(div().text_size(12).text_color(t.dim).child("這段期間沒有提出心得。")))
      .children(les.map((e) => v_flex().p(8).gap(3).rounded(8).bg(t.surface).border_1().border_color(t.border)
        .child(div().text_size(12).text_color(t.foreground).child(e.detail ?? ""))
        .child(div().text_size(11).text_color(t.dim).child(`${e.project}/${e.task} · ${clock(e.at)}`)))));
    const rec = rv.recent ?? [];
    if (rec.length) {
      out.push(v_flex().px(12).pt(12).pb(12).gap(3)
        .child(div().text_size(11.5).text_color(t.muted).font_semibold().child(`完成的工單 ${done}`))
        .children(rec.map((r) => h_flex().gap(6).text_size(11.5)
          .child(div().w(96).truncate().text_color(t.muted).child(`${r.project}/${r.task}`))
          .child(div().flex_1().truncate().text_size(12).text_color(t.foreground).child(r.title || ""))
          .child(div().w(22).text_color((r.round ?? 1) > 1 ? t.blocked : t.dim).child(`r${r.round ?? 1}`))
          .child(div().w(40).text_color(t.dim).child(ago(r.secs)))
          .child(div().w(44).text_color(t.dim).child(money(r.cost)))
          .child(div().w(34).text_color(t.dim).child(tokens(r.tout))))));
    }
    return out;
  }

  body(t) {
    const snap = this.snap;
    if (!snap) return [this.empty(t, this.error ? `讀取失敗：${this.error}` : "讀取中…")];
    if (!snap.ready) return [this.empty(t, "還沒有狀態資料。開第一張票後這裡會出現內容。")];
    const s = snap.sections ?? {};
    if (this.tab === "overview") return this.overview(t, s);
    if (this.tab === "backlog") return [this.section(t, "待辦", s.backlog, undefined, (r) => `P${r.priority} ${STATUS[r.status] ?? ""}`) ?? this.empty(t, "沒有草稿或排隊中的工單。")];
    if (this.tab === "history") return [this.section(t, "歷史", s.history, undefined, (r) => (r.status === "cancelled" ? "已取消" : r.result === "approved" || !r.result ? "通過" : "未通過")) ?? this.empty(t, "還沒有結案或取消的工單。")];
    return this.review(t, snap.review ?? {});
  }

  render() {
    const t = theme();
    const c = this.snap?.counts ?? { needs: 0, running: 0, today: 0, cost: 0 };
    const chip = (text, color) => div().text_size(11.5).text_color(color).child(text);
    const showNew = this.tab === "overview" || this.tab === "backlog";
    const [pick, list] = showNew ? this.picker(t) : [];
    return v_flex().size_full().bg(t.chrome).text_color(t.foreground)
      .child(h_flex().px(12).h(40).gap(10).items_center().border_b(1).border_color(t.border)
        .child(div().text_size(13).font_semibold().child("控制中心"))
        .child(chip(`${c.needs} 待你`, c.needs ? t.blocked : t.dim))
        .child(chip(`${c.running} 執行中`, c.running ? t.working : t.dim))
        .child(chip(`${c.today} 今日完成`, c.today ? t.done : t.dim))
        .child(div().flex_1())
        .child(chip(`今日 ${money(c.cost)}`, t.dim)))
      .child(h_flex().px(8).h(34).gap(2).items_center()
        .children(TABS.map(([id, name]) => div().id(`tab-${id}`).px(10).h(24).rounded(6).cursor_pointer().text_size(12)
          .bg(this.tab === id ? t.selected : t.chrome).text_color(this.tab === id ? t.foreground : t.muted)
          .hover((s) => s.bg(t.hover)).on_click((_e, cx) => { this.tab = id; this.mode = null; cx.notify(); })
          .child(div().pt(4).child(name))))
        .child(div().flex_1())
        .child(this.button(t, "tidy", "清理分頁", (cx) => this.act(cx, ["tidy"], null, "清理")))
        .child(this.button(t, "tick", this.busy ? "處理中…" : "啟動下一張", (cx) => this.act(cx, ["tick"], null, "排程"))))
      .when(showNew, (el) => el.child(h_flex().px(12).pb(6).gap(6).items_center()
        .when(Boolean(pick), (row) => row.child(pick))
        .child(Input.new(this.newInput).flex_1().h(30).px(8).rounded(7).border_1().border_color(t.input).bg(t.background).text_size(12.5).text_color(t.foreground))
        .child(this.button(t, "new", "開票", (cx) => this.create(cx)))))
      .when(Boolean(list), (el) => el.child(list))
      .when(Boolean(this.flash), (el) => el.child(div().px(12).pb(4).text_size(11.5).text_color(this.flash?.ok ? t.muted : t.ansi1).truncate().child(this.flash?.text ?? "")))
      .when(Boolean(this.error && this.snap), (el) => el.child(div().px(12).pb(4).text_size(11.5).text_color(t.ansi1).truncate().child(`更新失敗：${this.error}`)))
      .child(v_flex().id("tc-body").flex_1().min_h(0).overflow_y_scrollbar().children(this.body(t)));
  }
}
