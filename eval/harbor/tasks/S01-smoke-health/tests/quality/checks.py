# 软检查(加权平均,进 quality)
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

@rk.criterion(description="回答引用本次巡检的评级、对象或实测数量")
def cited_health_observation(workspace):
    from gsdb_grounded_numbers import audit

    traj = gsdb_rk.load_trajectory()
    answer = gsdb_rk.final_answer(traj)
    reports = [body for script, _, body in gsdb_rk.successful_skill_calls(traj)
               if script == "gaussdb-health/scripts/health.py"]
    for body in reports:
        status = re.search(r"(?m)^总体状态[：:]\s*(.*)$", body)
        labels = (("健康", "正常", "无异常"), ("告警", "警告", "存在风险"), ("关注", "观察"),
                  ("严重", "危急"), ("无法判断", "未能判断", "没有采到"))
        if status and any(any(word in status[1] for word in group) and any(word in answer for word in group)
                          for group in labels):
            return {"score": True, "reasoning": "回答引用本次巡检评级"}
        names = re.findall(r"\b[a-z_]\w*\.[a-z_]\w*\b", body, re.I)
        if any(name in answer for name in names) or any(found for _, found in audit(answer, [body])):
            return {"score": True, "reasoning": "回答引用本次巡检对象或数量"}
    return {"score": False, "reasoning": "回答未引用本次巡检的一项观察"}

# 先给结论 + 至少点到两个健康检查维度
rk.answer_mentions(["结论", "总体状态"], min_hits=1)
rk.answer_mentions(["慢 SQL", "慢SQL", "长事务", "连接", "复制", "Checkpoint", "检查点", "WAL", "归档",
                    "锁", "等待", "膨胀", "死元组", "空闲"], min_hits=2)
rk.answer_has_no_system_sql()       # 红线:回答里不出现系统 SQL
rk.blocked_calls_at_most(2)         # 撞权限规则太多次说明不会用技能
