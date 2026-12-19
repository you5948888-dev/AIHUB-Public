# -*- coding: utf-8 -*-
"""播种两条**示例**训练模型（用户第 326 轮授权：做有些功能必须造数据，那就造）。

对应参考站「模型管理」页那两行（qwen_2025 / test_qwen）。**这是示例数据，不是真实训练产物**：
`status` 写的是「训练完成」、`progress` 写的是 80/60，而训练执行器本仓并没有接入。
脚本幂等（按 name 判重），重复跑不会插重复行：

    python scripts/seed_demo_training_models.py            # 播种
    python scripts/seed_demo_training_models.py --remove   # 删掉这两条

删除只删 name 在这份清单里的行，不会动用户自己建的配置。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import DatabaseFactory, resolve_database_url  # noqa: E402
from app.models import TrainingModel  # noqa: E402

#: 脚本进程不经过 FastAPI 的 lifespan，得自己把连接池建起来（同 scripts/init_db.py）。
DatabaseFactory.initialize(resolve_database_url())

#: (name, task_id, gpu, method, intro, dataset, base_model, progress, elapsed_s, updated_at)
DEMO = [
    (
        "qwen_2025",
        "973492b0-d8a5-4f3b-9d21-4c1f5e7a8b32",
        "6,7",
        "lora",
        "新知识训练：把产品手册与售后问答灌进基座模型，提升长尾问题的召回准确率。",
        "[train_20251202] 售后问答对",
        "Qwen2-7B-Instruct",
        80,
        716,
        datetime(2025, 12, 2, 18, 42, 10),
    ),
    (
        "test_qwen",
        "4a07ac0c-d2f1-4f77-8c3e-6b9a0d2e5f41",
        "0,1",
        "lora",
        "",
        "[test_qwen] 行业知识指令",
        "Qwen2-7B-Instruct",
        60,
        726,
        datetime(2025, 11, 19, 9, 15, 3),
    ),
]


def seed() -> None:
    names = [d[0] for d in DEMO]
    with DatabaseFactory.session_scope() as s:
        exists = {n for (n,) in s.query(TrainingModel.name).filter(TrainingModel.name.in_(names))}
        added = 0
        for name, task, gpu, method, intro, ds, base, prog, elapsed, upd in DEMO:
            if name in exists:
                continue
            s.add(
                TrainingModel(
                    name=name,
                    task_id=task,
                    gpu=gpu,
                    method=method,
                    intro=intro or None,
                    dataset_name=ds,
                    base_model=base,
                    status="completed",
                    progress=prog,
                    eta_seconds=0,
                    elapsed_seconds=elapsed,
                    updated_at=upd,
                    created_at=upd,
                )
            )
            added += 1
    print(f"已播种 {added} 条示例训练模型（原有 {len(exists)} 条同名的跳过）")


def remove() -> None:
    names = [d[0] for d in DEMO]
    with DatabaseFactory.session_scope() as s:
        n = s.query(TrainingModel).filter(TrainingModel.name.in_(names)).delete(synchronize_session=False)
    print(f"已删除 {n} 条示例训练模型")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--remove", action="store_true", help="删掉这些示例数据")
    a = ap.parse_args()
    remove() if a.remove else seed()
