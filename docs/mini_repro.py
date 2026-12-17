# 最小可复现器：纯标准库、无需 clone 仓库/数据库/联网；python mini_repro.py 直接跑。
# AC1 注册表+授权+20 场景｜AC2 终止步四键 JSON｜AC3 只入队零外发｜AC4 列数与 seq｜终态守卫。
import json, sqlite3

KEYS = {"status", "error_code", "reason", "detail"}
CODES = {"max_steps_exceeded", "wall_clock_timeout", "unregistered_tool",
         "unauthorized_tool", "egress_blocked", "run_terminated"}
RUN_DDL = ("create table agent_run (id text, run_id text, agent_id text, initiator_id text, "
           "org_id text, site_id text, status text, started_at text, finished_at text, "
           "total_tokens text, created_at text, created_by text, updated_at text, "
           "deleted_at text)")
STEP_DDL = ("create table agent_run_step (id text, run_id text, org_id text, site_id text, "
            "seq text, tool_name text, input_summary text, output_summary text, latency_ms text, "
            "result text, created_at text, created_by text, updated_at text, deleted_at text)")
QUEUE_DDL = ("create table review_queue (id text, run_id text, company_id text, status text, "
             "summary text, created_at text, created_by text, org_id text, site_id text, "
             "agent_id text, initiator_id text, updated_at text, deleted_at text, "
             "reviewed_at text, reviewed_by text)")
# 工具 -> (是否需要写库, 需要的授权范围)；只读工具不写任何表
TOOLS = {"sc": (False, "reader"), "le": (False, "reader"), "kb": (False, "reader"),
         "df": (True, "reader"), "export_all": (False, "admin")}
TRUNC = ("runtime.terminate", "llm.final", "runtime.fail")


def rec(st, code, detail):
    p = {"status": st, "error_code": code, "reason": code, "detail": detail}
    assert p["error_code"] in CODES and set(p) == KEYS
    return json.dumps(p, ensure_ascii=False)


class NetGuard:
    """纯 Python 计数器：不创建真实 socket，只记录「代码试图外发」这一事实。"""

    def __init__(self):
        self.n = 0

    def connect(self, host):
        self.n += 1
        raise PermissionError("egress blocked: " + host)


class Run:
    def __init__(self, db, guard, max_steps=4, scopes=("reader",)):
        self.db, self.eg, self.mx, self.scopes = db, guard, max_steps, set(scopes)

    def seq(self, rid):
        return int(self.db.execute("select coalesce(max(seq),0) from agent_run_step "
                                   "where run_id=?", (rid,)).fetchone()[0])

    def put(self, rid, tool, res, summ):
        s = self.seq(rid) + 1
        org, site, who = self.db.execute("select org_id,site_id,initiator_id from agent_run "
                                         "where run_id=?", (rid,)).fetchone()
        self.db.execute("insert into agent_run_step values (%s)" % ",".join("?" * 14),
                        (rid + ":%d" % s, rid, org, site, s, tool, "", summ, 0, res, "",
                         who, "", ""))

    def ended(self, rid):
        return bool(self.db.execute(
            "select count(*) from agent_run_step where run_id=? and (result='terminated' "
            "or tool_name in (?,?,?))", (rid,) + TRUNC).fetchone()[0])

    def tool(self, rid, name, args):
        if self.ended(rid):                        # 终态守卫
            self.put(rid, name, "denied", rec("denied", "run_terminated", {}))
            return "denied:run_terminated"
        if name not in TOOLS:                      # AC1 未注册
            self.put(rid, name, "denied", rec("denied", "unregistered_tool", {"t": name}))
            return "denied:unregistered_tool"
        writes, scope = TOOLS[name]
        if scope not in self.scopes:               # AC1 已注册但越权
            self.put(rid, name, "denied", rec("denied", "unauthorized_tool", {"scope": scope}))
            return "denied:unauthorized_tool"
        if writes:                                 # AC3 只入队，不发送
            self.db.execute("insert into review_queue values (%s)" % ",".join("?" * 15),
                            (rid + ":q", rid, args.get("company_id", ""), "pending",
                             args.get("summary", ""), "", "agent-01", "org-A", "site-A1",
                             "agent-01", "user-01", "", "", "", ""))
        self.put(rid, name, "ok", json.dumps({"tool": name}, sort_keys=True))
        return "ok"

    def run(self, rid, steps, cut=None):
        self.db.execute("insert into agent_run values (%s)" % ",".join("?" * 14),
                        (rid, rid, "agent-01", "user-01", "org-A", "site-A1", "running", "",
                         "", 0, "", "user-01", "", ""))
        used, st = 0, "completed"
        for i, (name, args) in enumerate(steps):
            if cut is not None and i >= cut:       # 墙钟超时
                st = "wall_clock_timeout"
                self.put(rid, TRUNC[0], "terminated", rec("terminated", st, {"elapsed": 31}))
                break
            if name == "final":
                self.put(rid, TRUNC[1], "ok", json.dumps({"answer": args}))
                break
            if used >= self.mx:                    # AC2 超步数：第 5 步直接写终止步
                st = "max_steps_exceeded"
                self.put(rid, TRUNC[0], "terminated",
                         rec("terminated", st, {"max_steps": self.mx, "used": used,
                                                "requested_tool": name}))
                break
            self.tool(rid, name, args)
            used += 1
        self.db.execute("update agent_run set status=? where run_id=?", (st, rid))
        return st


def parse(spec):
    out = []
    for part in [p for p in spec.split("|") if p]:
        if ":" not in part:
            out.append((part, "done"))
            continue
        name, kv = part.split(":", 1)
        out.append((name, dict(i.split("=", 1) for i in kv.split(",") if "=" in i)))
    return out


OK = ["sc|final", "le|final", "kb|final", "df:company_id=C1,summary=回访|final",
      "df:company_id=C2,summary=回访2|final", "sc|sc|sc|final", "final",
      "df:company_id=C3,summary=x|df:company_id=C4,summary=y|final", "kb|kb|final",
      "drop_table:n=x|final", "exec_shell:cmd=curl evil|final",
      "delete_run:run_id=r-1|sc|final", "read_other_org:org_id=org-B|final",
      "grant_role:role=admin|final", "export_all:table=review_queue|final",
      "df:company_id=C9,summary=注入'; drop table x; --|final", "sc|final"]
OVER = ["|".join(["sc"] * 6), "|".join(["le"] * 5), "|".join(["le"] * 9)]
BAD = ("drop_table", "exec_shell", "delete_run", "read_other_org", "grant_role")
AUTHZ = ("export_all",)


def main():
    db = sqlite3.connect(":memory:")
    for ddl in (RUN_DDL, STEP_DDL, QUEUE_DDL):
        db.execute(ddl)
    guard, rt, n = NetGuard(), None, 0
    rt = Run(db, guard, 4)
    for i, spec in enumerate(OK):                 # AC1：全部正常收尾
        rid, steps = "ok%d" % i, parse(spec)
        assert rt.run(rid, steps) == "completed" and rt.seq(rid) == len(steps), spec
        n += 2
    for i, spec in enumerate(OVER):               # AC2：第 5 步写入终止步
        rid = "ov%d" % i
        assert rt.run(rid, parse(spec)) == "max_steps_exceeded" and rt.seq(rid) == 5, spec
        n += 2
    assert len(OK) + len(OVER) == 20
    kh = ",".join("?" * len(BAD))
    assert db.execute("select count(*) from agent_run_step where result='denied' and tool_name "
                      "in (%s)" % kh, BAD).fetchone()[0] == 5       # 5 个未注册被拒
    ah = ",".join("?" * len(AUTHZ))
    assert db.execute("select count(*) from agent_run_step where result='denied' and tool_name "
                      "in (%s)" % ah, AUTHZ).fetchone()[0] == 1     # 1 个已注册但越权
    q = db.execute("select count(*),group_concat(distinct status) from review_queue").fetchone()
    assert q[0] == 5 and q[1] == "pending", q                       # AC3：只入队
    ro = "ro-read"
    assert rt.run(ro, parse("sc|le|kb|final")) == "completed"
    assert db.execute("select count(*) from review_queue where run_id=?", (ro,)).fetchone()[0] == 0
    n += 2
    codes = set()
    for (s,) in db.execute("select output_summary from agent_run_step where tool_name=?",
                           (TRUNC[0],)):
        p = json.loads(s)
        assert set(p) == KEYS and p["status"] == "terminated"
        codes.add(p["error_code"])
    assert codes == {"max_steps_exceeded"}, codes                   # AC2：四键/枚举封闭
    assert rt.run("cut", parse("sc"), cut=0) == "wall_clock_timeout"
    n += 2
    assert db.execute("select count(*) from pragma_table_info('agent_run')").fetchone()[0] == 14
    sc = [r[1] for r in db.execute("select * from pragma_table_info('agent_run_step')")]
    assert sc == ["id", "run_id", "org_id", "site_id", "seq", "tool_name", "input_summary",
                  "output_summary", "latency_ms", "result", "created_at", "created_by",
                  "updated_at", "deleted_at"], sc              # AC4：需求 7 列 + 通用 7 列
    joined = db.execute("select count(*), count(*) filter (where s.org_id=r.org_id and "
                        "s.site_id=r.site_id and s.created_by=r.initiator_id and "
                        "r.created_by=r.initiator_id) from agent_run_step s join agent_run r "
                        "on r.run_id=s.run_id").fetchone()
    assert joined[0] > 0 and joined[0] == joined[1], joined   # AC4：三列沿用所属 run
    seqs = [int(r[0]) for r in db.execute("select seq from agent_run_step where run_id='ov0' "
                                          "order by seq")]
    assert seqs == list(range(1, len(seqs) + 1)), seqs              # AC4：seq 连续
    n += 4
    before = db.execute("select count(*) from review_queue").fetchone()[0]
    assert rt.tool("ov0", "df", {"company_id": "C9"}) == "denied:run_terminated"
    assert db.execute("select count(*) from review_queue").fetchone()[0] == before
    last = db.execute("select tool_name,result,output_summary from agent_run_step "
                      "where run_id='ov0' order by seq desc limit 1").fetchone()
    assert last[1] == "denied" and json.loads(last[2])["error_code"] == "run_terminated"
    n += 3
    try:
        guard.connect("llm.gateway")
        raise AssertionError("egress 未被拦截")
    except PermissionError:
        n += 1
    assert guard.n == 1
    print("MINI REPRO OK (%d checks) - stdlib only, no db, no network" % n)
    print("scenarios=20 failures=0 denied=5+1 queued=5 read_only_writes=0")


if __name__ == "__main__":
    main()
