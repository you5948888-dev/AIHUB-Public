# -*- coding: utf-8 -*-
"""播种几个**示例知识库**（用户第 326 轮授权「必须造数据那就造」）。

参考站「知识库」页左树是「全部 10」、表格 7 行；本机只有 3 个库，所以按参考图的
标签名补 4 个空库（不起向量索引、不塞文档）。幂等（按名字判重），可 `--remove` 撤销。

    python scripts/seed_demo_kbs.py
    python scripts/seed_demo_kbs.py --remove
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request

BASE = "http://127.0.0.1:8013"
NAMES = [
    ("腾讯", "腾讯集团相关材料（示例数据）"),
    ("华为", "华为项目与规范（示例数据）"),
    ("字节跳动", "字节跳动合作资料（示例数据）"),
    ("yyq", "个人草稿库（示例数据）"),
]

for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"


def req(path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as f:
        return json.loads(f.read().decode())


def main(remove: bool) -> None:
    items = (req("/api/knowledge-base/bases").get("data") or {}).get("items") or []
    by_name = {i.get("name"): i for i in items}
    if remove:
        n = 0
        for name, _ in NAMES:
            kb = by_name.get(name)
            if kb and not kb.get("is_default"):
                req("/api/knowledge-base/bases/%s" % kb["id"], "DELETE")
                n += 1
        print(f"已删除 {n} 个示例知识库")
        return
    added = 0
    for name, desc in NAMES:
        if name in by_name:
            continue
        req("/api/knowledge-base/bases", "POST", {"name": name, "description": desc})
        added += 1
    print(f"已新增 {added} 个示例知识库（同名跳过 {len(NAMES) - added} 个）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    main(a.remove)
