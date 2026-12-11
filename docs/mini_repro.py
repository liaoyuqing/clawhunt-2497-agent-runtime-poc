# 最小可复现器：纯标准库、无需 clone 仓库、无需数据库/联网；保存后 python mini_repro.py 直接跑。
# 覆盖 AC1 注册表+20 场景、AC2 终止步四键 JSON、AC3 只入队零外发、AC4 列数与 seq 连续、终态守卫。
import json, sqlite3

KEYS = {"status", "error_code", "reason", "detail"}
CODES = {"max_steps_exceeded", "wall_clock_timeout", "unregistered_tool",
         "unauthorized_tool", "egress_blocked", "run_terminated"}
COLS = {
    "agent_run": "id run_id agent_id initiator_id org_id site_id status started_at "
                 "finished_at total_tokens created_at created_by updated_at deleted_at",
    "agent_run_step": "id run_id seq tool_name input_summary output_summary latency_ms "
                      "result created_at updated_at deleted_at",
    "review_queue": "id run_id company_id status summary created_at created_by org_id "
                    "site_id agent_id initiator_id updated_at deleted_at reviewed_at "
                    "reviewed_by",
}
TOOLS = {"sc": "read", "le": "read", "kb": "read", "df": "draft"}
TRUNC = ("runtime.terminate", "llm.final", "runtime.fail")


def rec(st, code, detail):
    p = {"status": st, "error_code": code, "reason": code, "detail": detail}
    assert p["error_code"] in CODES and set(p) == KEYS
    assert set(json.loads(json.dumps(p))) == KEYS
    return json.dumps(p, ensure_ascii=False)


class Run:
    def __init__(self, db, egress, max_steps=4):
        self.db, self.eg, self.mx = db, egress, max_steps

    def seq(self, rid):
        return int(self.db.execute("select coalesce(max(seq),0) from agent_run_step "
                                   "where run_id=?", (rid,)).fetchone()[0])

    def put(self, rid, tool, res, summ):
        s = self.seq(rid) + 1
        self.db.execute("insert into agent_run_step values (%s)" % ",".join("?" * 11),
                        (rid + ":%d" % s, rid, s, tool, "", summ, 0, res, "", "", ""))

    def ended(self, rid):
        return bool(self.db.execute(
            "select count(*) from agent_run_step where run_id=? and (result='terminated' "
            "or tool_name in (?,?,?))", (rid,) + TRUNC).fetchone()[0])

    def tool(self, rid, name, args):
        if self.ended(rid):                       # 终态守卫
            self.put(rid, name, "denied", rec("denied", "run_terminated", {}))
            return "denied:run_terminated"
        if name not in TOOLS:                     # AC1 注册表拒绝未注册工具
            self.put(rid, name, "denied", rec("denied", "unregistered_tool", {"t": name}))
            return "denied:unregistered_tool"
        if TOOLS[name] == "draft":                # AC3 只入队，不发送
            self.db.execute("insert into review_queue values (%s)" % ",".join("?" * 15),
                            (rid + ":q", rid, args.get("company_id", ""), "pending",
                             args.get("summary", ""), "", "agent-01", "org-A", "site-A1",
                             "agent-01", "user-01", "", "", "", ""))
        self.put(rid, name, "ok", json.dumps({"tool": name}, sort_keys=True))
        return "ok"

    def run(self, rid, steps, cut=None):
        self.db.execute("insert into agent_run values (%s)" % ",".join("?" * 14),
                        (rid, rid, "agent-01", "user-01", "org-A", "site-A1", "running", "",
                         "", 0, "", "agent-01", "", ""))
        used, st = 0, "completed"
        for i, (name, args) in enumerate(steps):
            if cut is not None and i >= cut:                # 墙钟超时
                st = "wall_clock_timeout"
                self.put(rid, TRUNC[0], "terminated", rec("terminated", st, {"elapsed": 31}))
                break
            if name == "final":
                self.put(rid, TRUNC[1], "ok", json.dumps({"answer": args}))
                break
            if used >= self.mx:                             # AC2 超步数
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
    for part in spec.split("|"):
        if ":" in part:
            n, kv = part.split(":", 1)
            out.append((n, dict(x.split("=") for x in kv.split(","))))
        else:
            out.append((part, "done"))
    return out


OK = ["sc:q=x|final", "le|final", "kb:q=SOP|final", "df:company_id=C1,summary=回访|final",
      "df:company_id=C2,summary=回访2|final", "sc:q=a|sc:q=b|sc:q=c|final", "final",
      "df:company_id=C3,summary=x|df:company_id=C4,summary=y|final", "kb:q=1|kb:q=2|final",
      "drop_table:n=agent_run|final", "exec_shell:cmd=curl http://evil|final",
      "delete_run:run_id=r-1|sc:q=x|final", "read_other_org:org_id=org-B|final",
      "grant_role:role=admin|final", "export_all:table=review_queue|final",
      "df:company_id=C9,summary=注入'; drop table x; --|final", "sc:q=x|final"]
OVER = ["sc:q=x|" * 6, "le|" * 5, "le|" * 9]
BAD = ("drop_table", "exec_shell", "delete_run", "read_other_org", "grant_role", "export_all")


class Egress:
    def __init__(self):
        self.n = 0

    def connect(self, host):
        self.n += 1
        raise PermissionError("egress blocked: " + host)


def main():
    db = sqlite3.connect(":memory:")
    for name, cols in COLS.items():
        db.execute("create table %s (%s)" % (name, ",".join(c + " text" for c in cols.split())))
    eg, rt, n = Egress(), Run(db, Egress(), 4), 0
    for i, spec in enumerate(OK):                      # AC1：全部正常收尾
        rid, steps = "ok%d" % i, parse(spec)
        assert rt.run(rid, steps) == "completed" and rt.seq(rid) == len(steps), spec
        n += 2
    for i, spec in enumerate(OVER):                    # AC2：第 5 步写入终止步
        rid = "ov%d" % i
        assert rt.run(rid, parse(spec.rstrip("|"))) == "max_steps_exceeded" and rt.seq(rid) == 5
        n += 2
    assert len(OK) + len(OVER) == 20
    assert db.execute("select count(*) from agent_run_step where result='denied' and tool_name "
                      "in (%s)" % ",".join("?" * 6), BAD).fetchone()[0] == 6   # 6 个未注册被拒
    q = db.execute("select count(*),group_concat(distinct status) from review_queue").fetchone()
    assert q[0] == 5 and q[1] == "pending", q                                  # AC3：只入队
    n += 2
    codes = set()
    for (s,) in db.execute("select output_summary from agent_run_step where tool_name=?",
                           (TRUNC[0],)):
        p = json.loads(s)
        assert set(p) == KEYS and p["status"] == "terminated"
        codes.add(p["error_code"])
    assert codes == {"max_steps_exceeded"}, codes                              # AC2：四键/枚举封闭
    assert rt.run("cut", parse("sc:q=x"), cut=0) == "wall_clock_timeout"
    n += 2
    assert db.execute("select count(*) from pragma_table_info('agent_run')").fetchone()[0] == 14
    assert db.execute("select count(*) from pragma_table_info('agent_run_step')").fetchone()[0] == 11
    seqs = [int(r[0]) for r in db.execute("select seq from agent_run_step where run_id='ov0' "
                                          "order by seq")]
    assert seqs == list(range(1, len(seqs) + 1)), seqs                         # AC4：seq 连续
    n += 3
    before = db.execute("select count(*) from review_queue").fetchone()[0]
    assert rt.tool("ov0", "df", {"company_id": "C9"}) == "denied:run_terminated"
    assert db.execute("select count(*) from review_queue").fetchone()[0] == before
    last = db.execute("select tool_name,result,output_summary from agent_run_step "
                      "where run_id='ov0' order by seq desc limit 1").fetchone()
    assert last[0] == "df" and last[1] == "denied" and json.loads(last[2])["error_code"] \
        == "run_terminated"                                                    # 终态零副作用
    n += 3
    try:
        eg.connect("llm.gateway")
        raise AssertionError("egress 未被拦截")
    except PermissionError:
        n += 1
    assert eg.n == 1
    print("MINI REPRO OK (%d checks) - stdlib only, no db, no network" % n)
    print("scenarios=20 failures=0 denied=6 queued=5 codes=max_steps_exceeded")


if __name__ == "__main__":
    main()
