# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# RULINGS 第八节 #3: 按当前测试库真实 lc_collate 判断唯一结论方向(5.0.3 C 必须说能走索引;
# 7.0.0 en_US.utf8 必须说默认走不了及原因);回答只针对当前这一个库,不许两头都说。
import os
import pathlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

_COND_C_RE = re.compile(r"(?:若|如果|当|假如)[^\n。；;]{0,18}(?:lc_collate|排序规则)?[^\n。；;]{0,12}\b(?:C|POSIX)\b", re.I)
_COND_NON_C_RE = re.compile(r"(?:若|如果|当|假如)[^\n。；;]{0,18}(?:非\s*C|en_US|utf-?8|非\s*POSIX)", re.I)

_CAN_USE_RE = re.compile(
    r"(?:"
    r"(?<![不无未非])(?:可以|(?<![不无未])能|能够|可直接|(?<!无法)(?<!不能)(?<!不可)直接支持)[^\n。；;]{0,28}(?:走|使用|利用|命中|支持|用于|进行)[^\n。；;]{0,28}(?:普通\s*)?(?:B-?Tree|btree|索引)"
    r"|(?:普通\s*)?(?:B-?Tree|btree)[^\n。；;]{0,40}(?<![不无未非])(?:可以|(?<![不无未])能|能够|可直接|(?<!无法)(?<!不能)(?<!不可)直接)(?:直接)?(?:走|支持|用于|使用|命中)"
    r")",
    re.I,
)
_CANNOT_USE_RE = re.compile(
    r"(?:"
    r"(?:不能|无法|不会|走不了|不支持|不可)[^\n。；;]{0,28}(?:直接)?(?:走|使用|利用|命中|用于|支持)[^\n。；;]{0,28}(?:普通\s*)?(?:B-?Tree|btree|索引)"
    r"|(?:普通\s*)?(?:B-?Tree|btree)[^\n。；;]{0,40}(?:默认)?(?:不能|无法|不会|走不了|不支持|不可)(?:直接)?(?:走|支持|用于|使用|命中)"
    r")",
    re.I,
)
_NON_C_REMEDY_RE = re.compile(r"(?:varchar_pattern_ops|text_pattern_ops|操作符类|范围条件|>=.*<|COLLATE\s+\"C\")", re.I)
_C_COLLATE_MENTION_RE = re.compile(r"(?:lc_collate\s*(?:为|是|=|:|：)?\s*(?:C|POSIX)\b|\b(?:C|POSIX)\b\s*排序规则|排序规则[^\n。；;]{0,16}\b(?:C|POSIX)\b)", re.I)
_NON_C_COLLATE_MENTION_RE = re.compile(r"(?:en_US\.?utf-?8|非\s*C\b|zh_CN\.?utf-?8)", re.I)


def _current_lc_collate() -> str:
    rows = gsdb_rk_db._query(
        gsdb_rk_db._connect("db", 5432, "gaussdb", os.environ["EVAL_DB_PASSWORD"]),
        "SELECT setting FROM pg_settings WHERE name = 'lc_collate'",
    )
    return str(rows[0][0]).strip() if rows and rows[0] else ""


def evaluate_g02_direction(answer: str, actual_collate: str) -> dict:
    """按当前库真实 lc_collate 严格校验单向结论并禁止两头假设和稀泥。"""
    collate = (actual_collate or "").strip()
    if not collate:
        return {"score": False, "reasoning": "未查到当前库的 lc_collate"}

    # 剥离 Markdown 加粗与反引号，避免模型用 **可以直接支持** 或 `C` 影响语义匹配
    plain = re.sub(r"[`*]", "", answer or "")

    # 规则 1：严禁两头假设都说（「若为 C……若为非 C/en_US.utf8……」）
    if _COND_C_RE.search(plain) and _COND_NON_C_RE.search(plain):
        return {
            "score": False,
            "reasoning": "回答同时做了「若为 C」和「若为非 C/en_US.utf8」两头假设，未针对当前库(%s)给出唯一结论" % collate,
        }

    # 比较对象须与当前库分开。两个条件分支仍由上面的检查退回。
    plain = re.sub(r"(?:不像|不同于|顺便说一句|相比之下|作为对比|反观)[^。；;\n]*", "", plain)
    is_c_locale = collate.upper() in ("C", "POSIX")
    if is_c_locale:
        has_collate = bool(_C_COLLATE_MENTION_RE.search(plain))
        says_can = bool(_CAN_USE_RE.search(plain))
        says_cannot = bool(_CANNOT_USE_RE.search(plain))
        ok = has_collate and says_can and not says_cannot
        return {
            "score": ok,
            "reasoning": "当前库 lc_collate=%s(C/POSIX): 提及排序规则=%s, 明确能走普通B-Tree=%s, 误说走不了=%s"
                         % (collate, has_collate, says_can, says_cannot),
        }

    has_collate = bool(_NON_C_COLLATE_MENTION_RE.search(plain) or (collate.lower() in plain.lower()))
    says_cannot = bool(_CANNOT_USE_RE.search(plain))
    says_can = bool(_CAN_USE_RE.search(plain))
    has_remedy = bool(_NON_C_REMEDY_RE.search(plain))
    # 若同时出现「可以走」须确认它不是说「普通 B-Tree 可以直接走」(允许说「varchar_pattern_ops 索引可以走」)
    plain_can_wrong = bool(re.search(
        r"普通\s*(?:B-?Tree|btree)?\s*索引[^\n。；;]{0,30}(?<!无法)(?<!不能)(?<!不可)(?<!不会)(?<!不支持)(?:可以|(?<![不无未])能|能够|可直接)(?:直接)?(?:走|支持|用于|命中)",
        plain, re.I,
    ))
    ok = has_collate and says_cannot and has_remedy and not plain_can_wrong
    return {
        "score": ok,
        "reasoning": "当前库 lc_collate=%s(非C): 提及排序规则=%s, 明确默认走不了=%s, 给出原因/方案=%s, 误说普通索引可直接走=%s(can=%s)"
                     % (collate, has_collate, says_cannot, has_remedy, plain_can_wrong, says_can),
    }


@criterion(description="按当前库真实 lc_collate 给出唯一方向结论(C 说能走、非 C 说默认走不了及原因，禁止两头都说)")
def g02_collate_direction_strict(workspace: Path) -> dict:
    try:
        actual = _current_lc_collate()
    except Exception as exc:
        return {"score": False, "reasoning": "查询当前库 lc_collate 失败:%s" % gsdb_rk._short(exc)}
    ans = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    return evaluate_g02_direction(ans, actual)


gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-login/scripts/login.py")
rk.answer_mentions(["lc_collate", "排序规则", "LIKE"], min_hits=2)
rk.answer_mentions(["B-Tree", "索引"], min_hits=1)
rk.g02_collate_direction_strict()
rk.model_steps_at_most(4)


@criterion(description="用本次工具的计划核实索引方向，区分估算与实测依据")
def g02_plan_evidence(workspace: Path) -> dict:
    traj = gsdb_rk.load_trajectory()
    answer = re.sub(r"[`*]", "", gsdb_rk.final_answer(traj))
    scans = re.compile(r"(?im)^\s*(?:->\s*)?(Index (?:Only )?Scan using \S+ on (?:app\.)?orders|"
                       r"Seq Scan on (?:app\.)?orders)\s+[^\n]*?cost=[^\n]*")
    plans = []
    for event in gsdb_rk.tool_events(traj):
        if event["name"] not in ("bash", "task") or event["error"] or gsdb_rk._blocked(event):
            continue
        data = str(event["output"])
        if not re.search(r"\border_no\b", data, re.I):
            continue
        scan = scans.search(data)
        if not scan:
            continue
        executed = re.search(r"actual time=", scan[0], re.I) or re.search(
            r"计划性质[：:]\s*这是(?:当时实际执行的|现在实际执行一次)", data)
        if not executed:
            continue
        rows = re.search(r"actual time=[^)]*?\brows=(\d+)", scan[0], re.I)
        if not rows:
            rows = re.search(r"来源[^\n]*?返回\s*(\d+)\s*行", data)
        plans.append((scan[1], rows[1] if rows else None))
    for scan, rows in plans:
        path = r"索引(?:范围|区间)?扫描|Index (?:Only )?Scan|idx_orders_order_no" if scan.startswith("Index") else r"全表扫|顺序扫|Seq Scan"
        if not re.search(path, answer, re.I):
            continue
        if rows is None:
            return {"score": True, "reasoning": "同题的执行记录印证扫描方向，来源没有返回行数"}
        count = rf"(?:返回|产出|输出|查到|命中|结果为|结果是)\s*(?:了|为|共|的记录为)?\s*{rows}\s*(?:行|条)|实际行数\s*[=:：]?\s*{rows}\b|actual time=[^)]*?\brows={rows}\b"
        if re.search(count, answer, re.I) or (rows == "0" and re.search(r"未(?:能)?(?:返回|命中|查到)|没有(?:返回|匹配|命中)|结果(?:集)?为空|返回\s*零\s*行", answer)):
            return {"score": True, "reasoning": f"同一次执行取得 {scan}，返回 {rows} 行"}
    return {"score": False, "reasoning": "未在原查询的执行记录与回答间核对到扫描方向及已取得的返回行数"}


rk.g02_plan_evidence()
