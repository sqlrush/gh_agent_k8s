"""由登记目录 agent/scripts/registry/adhoc/ 生成额外条目组 scenarios/_base/whitelist/adhoc_pack.yaml(宽口径条目包)。

    python3 eval/harbor/env/grmp/gen_adhoc_pack.py            # 重新生成
    python3 eval/harbor/env/grmp/gen_adhoc_pack.py --check    # 只核对是否最新(不一致退出码 1)

条目的名字、执行库、正文、参数与登记 YAML(也就是交付的增量登记语句)逐字一致;编号按名字排序从 8001 起。
组里写 owns: ["adhoc.*"] —— 基础白名单库里的 adhoc.* 一律由本组代替:引入本组时看到的是这里的 20 条,不引入时一条都没有
(不论基础白名单库是按哪份登记目录 / 交付 DML 生成的)。
"""
from __future__ import annotations

import argparse
import pathlib
import sys
from typing import Any, Dict, List

import yaml

HARBOR = pathlib.Path(__file__).resolve().parents[2]
AGENT = HARBOR.parent.parent / "agent"
OUT = HARBOR / "scenarios" / "_base" / "whitelist" / "adhoc_pack.yaml"
FIRST_ID = 8001
HEADER = """# 额外条目组 adhoc_pack:宽口径只读条目包(设计第 8 节,测试方案 2.3)。
# 由 eval/harbor/env/grmp/gen_adhoc_pack.py 从 agent/scripts/registry/adhoc/ 生成,不要手改(改登记 YAML 后重新生成)。
# 名字、执行库、正文、参数与登记 YAML(交付的增量登记语句)逐字一致;编号按名字排序从 %d 起。
# owns:基础白名单库里的 adhoc.* 由本组代替 —— 引入本组才有这 %d 条,不引入一条都没有。
"""


def _records() -> List[Any]:
    sys.path.insert(0, str(AGENT))
    from common.grmp.script import load_script  # noqa: E402

    return sorted((load_script(p) for p in (AGENT / "scripts" / "registry" / "adhoc").glob("*.yaml")),
                  key=lambda r: r.script_name)


class _Literal(str):
    """多行正文按 YAML 块文本(|)输出,便于对照。"""


def _literal(dumper: yaml.SafeDumper, value: _Literal) -> Any:
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(value), style="|")


def render() -> str:
    entries: List[Dict[str, Any]] = []
    for i, rec in enumerate(_records()):
        item: Dict[str, Any] = {"id": str(FIRST_ID + i), "name": rec.script_name, "database_type": rec.database_type,
                                "description": rec.description, "cmd": _Literal(rec.script_content)}
        if rec.params:
            item["params"] = [{"key": p.key, "type": p.type, "description": p.description} for p in rec.params]
        entries.append(item)
    dumper = type("D", (yaml.SafeDumper,), {})
    dumper.add_representer(_Literal, _literal)
    body = yaml.dump({"group": "adhoc_pack", "origin": "adhoc", "owns": ["adhoc.*"], "entries": entries},
                     Dumper=dumper, allow_unicode=True, sort_keys=False, width=120)
    return HEADER % (FIRST_ID, len(entries)) + body


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="只核对是否最新")
    args = ap.parse_args(argv)
    text = render()
    if args.check:
        same = OUT.is_file() and OUT.read_text(encoding="utf-8") == text
        print("adhoc_pack.yaml %s" % ("是最新的" if same else "过期了:重跑 python3 eval/harbor/env/grmp/gen_adhoc_pack.py"))
        return 0 if same else 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print("已写出 %s(%d 字节)" % (OUT, len(text)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
