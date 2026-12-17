"""最终回答是不是插件代交的兜底句 —— gsdb_rk.finalize 据此把 quality 记 0(reward 随之为 0)。

兜底句:智能体没交出自己的回答,截止时由插件代交的固定话术(docker/opencode-plugins/diagnosis-submission.js 的
MISSING_MATERIAL,v1.6.0 起同一句)。它没有任何诊断内容,但评委仍会给 grounded / natural 分、数字检查也会空过,
以前能拿 0.58–0.83 的质量分(第一批 CHG-1、第二批 CON-1)。
判定:回答里有兜底句,且去掉兜底句后剩下的正文(不计空白与标点)不到 MIN_OWN_CHARS 个字。
"""
from __future__ import annotations

import re

FALLBACK_SENTENCES = ("本轮尚未取得通过校验的诊断素材", "暂时无法给出根因和处置")
MIN_OWN_CHARS = 20
_NOISE = re.compile(r"[\W_]+", re.U)


def is_fallback(answer: str) -> bool:
    text = answer or ""
    if FALLBACK_SENTENCES[0] not in text:
        return False
    rest = text
    for sentence in FALLBACK_SENTENCES:
        rest = rest.replace(sentence, "")
    return len(_NOISE.sub("", rest)) < MIN_OWN_CHARS


def zero_quality(scores: dict, answer: str) -> dict:
    """兜底句:quality 记 0(原值留在 quality_raw)并标 fallback_answer;不是兜底句原样返回。不改传入的字典。"""
    if not is_fallback(answer):
        return scores
    return {**scores, "quality": 0.0, "quality_raw": scores.get("quality", 0.0), "fallback_answer": True}
