"""权限强制：管理接口必须真的要求管理员。

第 25 轮取证（真服务 + 真 Token）：

    GET    /api/users                     → 200，读到全部用户名
    PUT    /api/users/2 {is_admin:true}   → 200，自己变成管理员
    PUT    /api/users/1 {password:...}    → 200，接管管理员的登录口令
    DELETE /api/users/3                   → 200，删掉任何账号

根因：``require_admin`` 全仓**零调用**，``app/api/user_api.py`` 连一个
``Depends`` 都没有，而 RBAC 那一套只用于展示。

本文件守四件事：

1. **每个写接口都被显式分过类**。判据是「它改的是不是『对所有人生效』的
   东西」；新增一个写接口而没在这里归类，用例就会红——逼出一次显式决策。
2. **每个管理接口也说出它命中哪一类**（``_ADMIN_ONLY_GROUPS``，第 138 轮）。
   第 138 轮同时补了判据的另一半：读接口的判据是「读出来的是不是全站
   治理/观测数据或别人的内容」。此前只分类了写接口，于是出现了
   「页面在导航里藏好了、接口任何登录用户都能直接读」的假安全。
3. **归类与真实接线一致**。不是读源码文本，而是走真实的依赖树
   （``route.dependant``），因为「写了 `dependencies=[...]` 但挂错了位置」
   只有走真实对象才看得出来。
4. **行为真的变了**：普通用户 Token 打管理接口得到 403，管理员得到放行，
   鉴权关闭时仍可用（不能把默认配置变成故障）。
"""

from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.auth import AuthService, require_admin
from app.middleware.auth import AuthMiddleware

#: 第 87 轮：``require_admin`` 的 fail-closed 缺省值是**没有可观测行为差异**的
#: 判据，只能从源码钉住那个表达式。路径**放模块级**——``check_guard_targets_exist.py``
#: 能解析模块级常量里的读取目标，而函数内拼 ``X.__file__`` 的写法它判不了
#: （判不了处数有上限 29，多一处就顶爆）。
ROOT = Path(__file__).resolve().parents[1]
AUTH_SOURCE = ROOT / "app" / "core" / "auth.py"

# ============ 一、声明：哪些接口要求管理员 ============

# 判据（第 25 轮 D-25-1）：
#   **这个接口改的是「凭据 / 身份 / 权限 / 平台能力集 / 全局索引 / 全局运行时开关」吗？**
# 命中即要求管理员。理由是这六类东西「对所有人生效」。
#
# 反例（不要求管理员）见下面的 _OPEN_WRITE_GROUPS。
ADMIN_ONLY = frozenset(
    {
        # —— 身份与权限 ——
        "GET /api/users",
        "GET /api/users/roles",
        "POST /api/users",
        "PUT /api/users/{user_id}",
        "DELETE /api/users/{user_id}",
        "POST /api/enterprise/rbac/assign",
        # —— 凭据 ——
        "GET /api/apikeys",
        "POST /api/apikeys",
        "PUT /api/apikeys/{key_id}",
        "DELETE /api/apikeys/{key_id}",
        # —— 全局运行时开关 ——
        "POST /api/enterprise/circuit-breakers/{name}/reset",
        # —— 平台能力集 ——
        "POST /api/marketplace/install",
        "POST /api/marketplace/uninstall",
        "POST /api/skills/reload",
        "POST /api/tools",
        "PUT /api/tools/{name}",
        "DELETE /api/tools/{name}",
        "POST /api/tools/{name}/toggle",
        # —— 全局索引的破坏性重建 ——
        "POST /api/knowledge-base/rebuild-index",
        "POST /api/knowledge-base/reindex",
        # 第 149 轮：入库任务的重试与取消改变的是**全站共用的入库结果**
        # （同一份文档只会有一个活动任务），不是某个用户自己的草稿，
        # 所以与「重新入库」同一条判据。读任务列表/概览不在此列：
        # 那是「我看到的这个库在做什么」的观测面。
        "POST /api/knowledge-base/tasks/{task_id}/retry",
        "POST /api/knowledge-base/tasks/{task_id}/cancel",
        # —— 回收站（第 56 轮）——
        # 判据：回收站里是**所有人的**记录（没有归属字段可筛），
        # 「彻底删除 / 清空」是不可逆的全局操作 —— 命中「全局」这一类。
        "GET /api/trash",
        "DELETE /api/trash",
        "GET /api/trash/kinds",
        "POST /api/trash/{kind}/{item_id}/restore",
        "DELETE /api/trash/{kind}/{item_id}",
        "POST /api/trash/cleanup",
        "POST /api/trash/{kind}/batch",
        # —— 治理与观测面（第 138 轮：判据从「写」扩到「读」）——
        # 第 25 轮只分了写接口，读接口一直没人管，于是「导航里藏起来的页面，
        # 接口任何登录用户都能直接读」。这一轮把判据补齐：
        # **读出来的是不是「全站治理/观测数据」或「别人的内容」**？是 → 管理员。
        # 业务内容（文档 / 报告 / 数据集 / PPT）不在此列，归属等 owner_id 那一轮。
        # 逐组理由见 ``_ADMIN_READ_GROUPS``。
        "GET /api/logs/stats",
        "GET /api/logs/messages",
        "GET /api/logs/conversations",
        "GET /api/logs/{conversation_id}/pairs",
        "POST /api/logs/annotate",
        "GET /api/analytics/overview",
        "GET /api/analytics/pricing",
        "GET /api/enterprise/health",
        "GET /api/enterprise/metrics",
        "GET /api/enterprise/rbac/roles",
        "GET /api/enterprise/rbac/user/{user_id}/permissions",
        "GET /api/enterprise/audit/stats",
        "GET /api/enterprise/audit/user/{user_id}/activity",
        "GET /api/enterprise/circuit-breakers",
        "GET /api/enterprise/rate-limiters/stats",
        "GET /api/enterprise/billing/stats",
        "GET /api/enterprise/billing/usage",
        "GET /api/enterprise/billing/invoice",
        # 运行态读取（第 138 轮整组收管理员，第 140 轮改为**按归属分视野**）：
        # 六条 GET 见下面的 OWNER_SCOPED_READ；这里只留「把内容送出系统」那一条。
        "POST /api/runtime/runs/{run_id}/trace/export",
        "GET /api/advanced/review/pending",
        "GET /api/advanced/review/statistics",
        "POST /api/advanced/review/{request_id}/approve",
        "POST /api/advanced/review/{request_id}/reject",
        "POST /api/advanced/review/{request_id}/modify",
    }
)

# 不需要管理员的写接口，按「为什么不需要」分组。
#
# 每一组都要能回答同一个问题：**它会不会改变「对所有人生效」的东西？**
# 答不上来的，就该进 ADMIN_ONLY。
_OPEN_WRITE_GROUPS = (
    (
        "模型配置：参考站的「系统管理 → 模型设置」对普通用户（role=USER）开放，添加模型 / 编辑 / 启用 / 设为当前 / 删除都能点，"
        "我们按同一口径放开——这几条改的是模型配置，但**参考站本来就不按角色分级**。",
        (
            "POST /api/models/providers",
            "PUT /api/models/providers/{provider_id}",
            "DELETE /api/models/providers/{provider_id}",
            "POST /api/models/providers/{provider_id}/activate",
            "POST /api/models/switch",
        ),
    ),
    (
        "PPT 素材：素材库是全站共享的（ppt_materials 表没有归属字段，与知识库同一定位），"
        "上传与删除对所有登录用户开放；真正的权限差在生成与导出那两条。",
        (
            "POST /api/ppt/materials",
            "DELETE /api/ppt/materials/{material_id}",
        ),
    ),
    (
        "本人对本人：登录 / 注册 / 续期 / 改自己的口令。"
        "改口令还要求提供旧口令，管理员替别人重置走 PUT /api/users/{id}（那条要求管理员）。",
        (
            "POST /api/auth/login",
            "POST /api/auth/register",
            "POST /api/auth/refresh",
            "POST /api/auth/password",
        ),
    ),
    (
        "会话与消息：全仓 23 张业务表里，只有 conversations 与 feedbacks 带归属字段"
        "（user_id）。会话是「自己的东西」，别人看不到也改不到。",
        (
            "POST /api/chat",
            "POST /api/chat/stream",
            "POST /chat/answer",
            "POST /chat/stream",
            "POST /api/conversations",
            "DELETE /api/conversations/{conversation_id}",
            "POST /api/conversations/{conversation_id}/messages",
            "PUT /api/conversations/{conversation_id}/title",
            "POST /api/feedbacks",
        ),
    ),
    (
        "只算不存 / 只读探测 / 试跑：不写入任何持久状态，也不改全局配置。"
        "判据是「这个动作做完，库里和全局状态有没有变化」。",
        (
            "POST /api/evaluation/evaluate",
            "POST /api/evaluation/evaluate/batch",
            "POST /api/advanced/memory/message",
            "POST /api/advanced/reflection/evaluate",
            "POST /api/multimodal/analyze",
            "POST /api/multimodal/ocr",
            # 第 823 轮：语音识别 / 语音合成 / 图片生成——只调模型、不改全局状态
            "POST /api/multimodal/stt",
            "POST /api/multimodal/tts",
            "POST /api/multimodal/tti",
            "POST /api/content/generate",
            "POST /api/content/templates/{key}/preview",
            "POST /api/knowledge-base/chunk-preview",
            "POST /api/knowledge-base/search",
            "POST /api/knowledge-base/index-questions/test",
            "POST /api/prompts/{prompt_id}/debug",
            "POST /api/tools/_draft-test",
            "POST /api/tools/{name}/test",
            "POST /api/tools/{name}/execute",
            "POST /api/skills/{name}/execute",
            "POST /api/models/endpoints/{kind}/probe",
            "POST /api/models/providers/probe-all",
            "POST /api/models/providers/{provider_id}/probe",
            "POST /api/runtime/evaluate",
            "POST /api/runtime/run",
            "POST /api/runtime/stream",
            "POST /api/runtime/runs/{run_id}/cancel",
            # 第 119 轮（W36）：从**本进程内存**里的检查点恢复一次运行。
            # 判据：检查点只在 ``InMemoryCheckpointStore``，不写库、不改全局配置；
            # 没有检查点就 404，不会凭空造出状态。
            "POST /api/runtime/runs/{run_id}/resume",
            # 第 96 轮（F7）：从种子样本确定性派生一份合成测试集，**只算不存**——
            # 端点返回派生结果，不写库、不改全局状态。
            "POST /api/evaluation/datasets/synthesize",
            "POST /api/agents/{agent_id}/run",
            "POST /api/workflows/{workflow_id}/execute",
        ),
    ),
    (
        "业务内容：数据集 / 知识库 / 文档 / 演示文稿 / 提示词 / 智能体 / 工作流 / 模板 /"
        "评测任务 / 生成记录。"
        "**这些本轮刻意不保护**：要判「是不是别人的」需要资源归属字段，"
        "而 23 张表里只有 2 张有；一刀切成「只有管理员能改」会把正常的多用户使用"
        "变成「什么都得找管理员」——那是另一个产品决策。"
        "登记为独立一轮（加 owner_id + 迁移 + 页面过滤）。"
        "（第 138 轮移出本组：人工审核与对话标注读的是**全站**待办与所有人的对话，"
        "不是某个人自己的业务对象，归 ``_ADMIN_READ_GROUPS``。）",
        (
            "DELETE /api/content/records/{record_id}",
            # 第 129 轮补登记：第 128 轮报告页重建时新增的「保存画布正文」出口。
            # 改的是**一条业务记录**（不是全局配置/凭据/权限），归本组而非管理员。
            "PUT /api/content/records/{record_id}",
            "POST /api/content/templates",
            "DELETE /api/content/templates/{key}",
            "PUT /api/content/templates/{key}",
            "POST /api/content/templates/{key}/duplicate",
            "POST /api/datasets",
            "DELETE /api/datasets/{dataset_id}",
            "PUT /api/datasets/{dataset_id}",
            "POST /api/datasets/{dataset_id}/samples",
            "DELETE /api/datasets/{dataset_id}/samples/{sample_id}",
            "POST /api/knowledge-base/bases",
            "DELETE /api/knowledge-base/bases/{kb_id}",
            "PUT /api/knowledge-base/bases/{kb_id}",
            "POST /api/knowledge-base/commit-ingest",
            "DELETE /api/knowledge-base/documents/{document_id}",
            "POST /api/knowledge-base/upload",
            "POST /api/knowledge-base/index-questions",
            "POST /api/knowledge-base/index-questions/batch-delete",
            "POST /api/knowledge-base/index-questions/batch-generate",
            "POST /api/knowledge-base/index-questions/batch-toggle",
            "POST /api/knowledge-base/index-questions/generate",
            "POST /api/knowledge-base/index-questions/import",
            "POST /api/knowledge-base/index-questions/sync-vectors",
            "DELETE /api/knowledge-base/index-questions/{question_id}",
            "PUT /api/knowledge-base/index-questions/{question_id}",
            "POST /api/knowledge-base/index-questions/{question_id}/bind",
            "DELETE /api/knowledge-base/index-questions/{question_id}/links/{link_id}",
            "POST /api/knowledge-base/index-questions/{question_id}/toggle",
            "POST /api/knowledge-base/index-questions/{question_id}/unbind",
            "POST /api/ppt/generate",
            "POST /api/ppt/templates",
            "DELETE /api/ppt/templates/{template_id}",
            "PUT /api/ppt/templates/{template_id}",
            "DELETE /api/ppt/{pres_id}",
            "PUT /api/ppt/{pres_id}",
            "POST /api/prompts",
            "DELETE /api/prompts/{prompt_id}",
            "PUT /api/prompts/{prompt_id}",
            "POST /api/prompts/{prompt_id}/versions",
            "POST /api/prompts/{prompt_id}/versions/{version}/activate",
            "POST /api/agents",
            "DELETE /api/agents/{agent_id}",
            "PUT /api/agents/{agent_id}",
            "POST /api/agents/{agent_id}/toggle",
            "POST /api/workflows",
            "POST /api/workflows/from-template",
            "DELETE /api/workflows/{workflow_id}",
            "PUT /api/workflows/{workflow_id}",
            # 第 96 轮（F8）：回滚**写一条新版本**，改的是某个工作流自己的历史，
            # 不是「对所有人生效」的平台状态 —— 与上面 PUT 同一条理由。
            "POST /api/workflows/{workflow_id}/versions/{version}/rollback",
            # 第 96 轮（F7）：实验 / 运行记录是评测业务数据（与 model-eval 任务同类），
            # 不碰凭据 / 身份 / 权限 / 全局开关；资源归属等 owner_id 那一轮。
            "POST /api/evaluation/experiments",
            "POST /api/evaluation/experiments/{experiment_id}/runs",
            "POST /api/model-eval/tasks",
            "DELETE /api/model-eval/tasks/{task_id}",
            # —— 文件分析（业务 / 标签分类 / 标签 / 文件）——
            # 与上面同一条理由：这些是业务人员日常在改自己的业务分组与标签，
            # 不是「对所有人生效」的平台状态。资源归属要等 owner_id 那一轮。
            "POST /api/analysis/businesses",
            "PUT /api/analysis/businesses/{business_id}",
            "DELETE /api/analysis/businesses/{business_id}",
            "POST /api/analysis/tag-categories",
            "PUT /api/analysis/tag-categories/{cat_id}",
            "DELETE /api/analysis/tag-categories/{cat_id}",
            "POST /api/analysis/tags",
            "PUT /api/analysis/tags/{tag_id}",
            "DELETE /api/analysis/tags/{tag_id}",
            "POST /api/analysis/files",
            "PUT /api/analysis/files/{file_id}",
            "DELETE /api/analysis/files/{file_id}",
            "POST /api/analysis/files/{file_id}/link-kb",
            "POST /api/analysis/files/{file_id}/unlink-kb",
            # ---- 第 236 轮补登记：R196–R234 新增的写接口，迟到了才被这条守卫喊出来 ----
            # 全部与上面同一条理由：改的是**用户自己的工作产物**，不是「对所有人生效」的东西。
            #   · files/upload —— 传自己的原件，落的是自己的文件记录；
            #   · datasets/answers/generate、datasets/{id}/samples/{sample_id} —— 改自己数据集里的样本；
            #   · training-models 的新建 / 克隆 / 删除 —— 「模型管理」在 NAV 里**不是**管理员组
            #     （只有「系统管理」是 role:'admin'），它登记的是配置记录，不碰凭据与全局开关；
            #     真要收紧，先改页面可见性，再回来改这张表 —— 顺序反了就成了「界面能点、接口 403」。
            #   · content/records/{id}/sync-kb —— 把自己的生成记录写成一篇文档入库，
            #     与上面 link-kb 是同一类动作；
            #   · feedbacks/issues —— 提交问题反馈，本来就该人人可用。
            "POST /api/analysis/files/upload",
            "POST /api/datasets/answers/generate",
            "PUT /api/datasets/{dataset_id}/samples/{sample_id}",
            "POST /api/training-models",
            "POST /api/training-models/{model_id}/clone",
            "DELETE /api/training-models/{model_id}",
            "POST /api/content/records/{record_id}/sync-kb",
            "POST /api/feedbacks/issues",
        ),
    ),
)

OPEN_WRITE = frozenset(item for _, routes in _OPEN_WRITE_GROUPS for item in routes)

# 与写侧对称：**每个管理接口都要说出它属于哪一类**。
#
# 第 138 轮之前的清单只有 25/56 两轮顺手写下的注释，没有判据表；这一轮把
# ADMIN_ONLY 全部收进分组，并立 `test_every_admin_route_says_why` 逼它一直填。
# 判据本身也补齐了：第 25 轮只问「改的是不是对所有人生效的东西」，
# 第 138 轮加上「**读出来的是不是全站治理/观测数据或别人的内容**」——
# 只补写侧会留下「界面藏了、接口没锁」的假安全 —— 本轮据此新增 **31 条读接口**
# （ADMIN_ONLY 32 写 → 63；`test_reads_are_now_part_of_the_policy` 用 GET ≥ 30 的下限
#  守住这次判据变化，防止有人以「读接口不该管权限」为由整批撤门）。
_ADMIN_ONLY_GROUPS = (
    (
        "身份与凭据（第 25 轮立，本轮纳入分组）：读到的是全部账号、角色、"
        "以及可用于调用平台的密钥；回收站（第 56 轮）里是**所有人的**记录且"
        "不可逆，全仓只有 conversations/feedbacks/audit_logs 带归属字段，筛不出「自己的」。",
        (
            "GET /api/users",
            "GET /api/users/roles",
            "GET /api/apikeys",
            "GET /api/trash",
            "GET /api/trash/kinds",
        ),
    ),
    (
        "对话日志与标注（第 138 轮）：``GET /api/logs/messages`` 与 ``/conversations``"
        "**没有归属过滤**，返回的是所有用户的消息正文；``/{id}/pairs`` 能把任意会话"
        "导出成问答对，``annotate`` 再把这些内容批量写进共享数据集。"
        "对照：``conversation_api`` 在同一份表上是按 owner 过滤的——同一数据两个出口，"
        "必须收成一个口径。",
        (
            "GET /api/logs/stats",
            "GET /api/logs/messages",
            "GET /api/logs/conversations",
            "GET /api/logs/{conversation_id}/pairs",
            "POST /api/logs/annotate",
        ),
    ),
    (
        "用量与成本（第 138 轮）：全站 Token 消耗、成本趋势、模型分布与价目表，"
        "是运营/计费口径的经营数据，与「我自己用了多少」无关。",
        (
            "GET /api/analytics/overview",
            "GET /api/analytics/pricing",
        ),
    ),
    (
        "企业治理（第 138 轮）：RBAC 角色矩阵与某人权限清单、审计日志与统计、"
        "熔断器与限流器状态、计费统计/用量/账单——整组都是平台级治理与观测面。"
        "其中 ``audit/*`` 读的是别人的操作记录，``rbac/user/{id}/permissions`` 读的是"
        "别人的权限，属于「别人的内容」而非「全站统计」，更不可能放开。",
        (
            "GET /api/enterprise/health",
            "GET /api/enterprise/metrics",
            "GET /api/enterprise/rbac/roles",
            "GET /api/enterprise/rbac/user/{user_id}/permissions",
                "GET /api/enterprise/audit/stats",
            "GET /api/enterprise/audit/user/{user_id}/activity",
            "GET /api/enterprise/circuit-breakers",
            "GET /api/enterprise/rate-limiters/stats",
            "GET /api/enterprise/billing/stats",
            "GET /api/enterprise/billing/usage",
            "GET /api/enterprise/billing/invoice",
        ),
    ),
    (
        "运行态外送（第 138 轮收，第 140 轮改写判据）：``agent_runs`` 从第 139 轮起"
        "**有归属字段**（``owner_id``），所以「读运行」不再等于「读全站」——六条读接口"
        "改成为管理员返回全站、为普通用户只返回自己的行（见 ``OWNER_SCOPED_READ``）。"
        "**只有这一条仍然管理员独占**：``POST …/trace/export`` 把运行内容**推送给外部"
        " collector**，那是运维动作而不是读取，放开等于让任何用户往平台外部发数据。",
        (
            "POST /api/runtime/runs/{run_id}/trace/export",
        ),
    ),
    (
        "人工审核（第 138 轮）：审核队列是「谁提交的请求等着被批」的全站队列，"
        "批准/驳回/改写都是替**别人**做决定；统计口径同样是全站的。"
        "前端此前还把它算进普通用户的待办角标，等于给一个必然 403 的动作引流。",
        (
            "GET /api/advanced/review/pending",
            "GET /api/advanced/review/statistics",
            "POST /api/advanced/review/{request_id}/approve",
            "POST /api/advanced/review/{request_id}/reject",
            "POST /api/advanced/review/{request_id}/modify",
        ),
    ),
    (
        "平台能力集与全局运行时开关（第 25 轮立，本轮纳入分组）：装/卸工具与技能、"
        "启停工具、切模型提供商、重建全局索引、重置熔断器、给用户分配角色——"
        "改完对**所有用户**同时生效。",
        (
            "POST /api/enterprise/rbac/assign",
            "POST /api/enterprise/circuit-breakers/{name}/reset",
            "POST /api/marketplace/install",
            "POST /api/marketplace/uninstall",
            "POST /api/skills/reload",
            "POST /api/tools",
            "PUT /api/tools/{name}",
            "DELETE /api/tools/{name}",
            "POST /api/tools/{name}/toggle",
            "POST /api/knowledge-base/rebuild-index",
            "POST /api/knowledge-base/reindex",
            # 第 149 轮：入库任务的 retry/cancel 同样改全局入库结果。
            "POST /api/knowledge-base/tasks/{task_id}/retry",
            "POST /api/knowledge-base/tasks/{task_id}/cancel",
                            ),
    ),
    (
        "身份写接口（第 25 轮立，本轮纳入分组）：建号、改号（含把自已改成管理员、"
        "改掉管理员的口令）、删号；密钥的同款写接口；以及回收站的不可逆操作"
        "（清空 / 批量 / 彻底删除 / 恢复）——里面是**所有人的**记录，删掉就找不回来。",
        (
            "POST /api/users",
            "PUT /api/users/{user_id}",
            "DELETE /api/users/{user_id}",
            "POST /api/apikeys",
            "PUT /api/apikeys/{key_id}",
            "DELETE /api/apikeys/{key_id}",
            "DELETE /api/trash",
            "POST /api/trash/cleanup",
            "POST /api/trash/{kind}/batch",
            "POST /api/trash/{kind}/{item_id}/restore",
            "DELETE /api/trash/{kind}/{item_id}",
        ),
    ),
)

ADMIN_READ = frozenset(item for _, routes in _ADMIN_ONLY_GROUPS for item in routes)

# ============ 一之二、按归属过滤的读接口（第 140 轮 W90） ============
#
# 这一类**不要求管理员，但也不是裸开**：同一个入口，管理员读全站、
# 普通用户只读自己的行（``owner_id`` 条件在 ``RunRegistry`` 里加，两侧口径一致）。
#
# 为什么要有这份清单，而不是「读接口不用管」：第 138 轮把六条读口整组收进
# 管理员之后，普通用户连自己跑过什么都看不见（W90）。那不是「少看到」，是「没有」。
# 所以判据从「能不能看见这页」细化成「**看见的是不是只有自己的**」。
# 这张清单钉住三件事：
#   1. 它们**不许**挂 ``require_admin``（否则普通用户又回到 403）；
#   2. 它们**不许**被顺手删掉归属条件（``tests/test_run_ownership.py`` 用行为守住）；
#   3. 每一条都说清「为什么放开读、凭什么不算读全站」。
_OWNER_SCOPED_GROUPS = (
    (
        "运行列表与统计：任务正文是用户自己的提问，属「别人的内容」——所以按归属过滤"
        "而不是全站开放；列表与统计**必须成对过滤**，否则普通用户的列表只数自己的运行、"
        "顶上统计卡还在报全站成功率与总 Token。",
        (
            "GET /api/runtime/runs",
            "GET /api/runtime/runs/stats",
        ),
    ),
    (
        "单次运行详情 / 链路 / 事件 / OTLP 转换：读的都是同一条记录的内容，"
        "别人的与无主的都按 **404** 处理（读取面不用 403 替别人确认 run_id 存在）。"
        "OTLP 只把已有的树换个格式吐出来，不外发，因此与 ``/trace`` 同视野。",
        (
            "GET /api/runtime/runs/{run_id}",
            "GET /api/runtime/runs/{run_id}/trace",
            "GET /api/runtime/runs/{run_id}/trace/otlp",
            "GET /api/runtime/runs/{run_id}/events",
        ),
    ),
)

OWNER_SCOPED_READ = frozenset(item for _, routes in _OWNER_SCOPED_GROUPS for item in routes)

#: `test_every_admin_route_answers_403_to_a_normal_user` 用来把路径参数换成
#: 一个能命中路由的样本值。**新增一类路径参数必须在这里登记**，否则那条用例
#: 会直接报「没有样本值」而不是悄悄发一个 `{run_id}` 出去换回 404。
_PATH_SAMPLES = {
    "user_id": "1",
    "key_id": "1",
    "provider_id": "1",
    "name": "x",
    "conversation_id": "1",
    "run_id": "1",
    "request_id": "1",
    # 第 149 轮：入库任务重试/取消（任务 id 是 32 位 hex，样本给一个不存在的值即可——
    # require_admin 在解析路径参数之前生效，普通用户拿到的是 403，不是 404）。
    "task_id": "0" * 32,
    "kind": "documents",
    "item_id": "1",
}


# ============ 二、路由枚举 ============


def _all_routes(app) -> list:
    """展开出全部 APIRoute。

    **不能用 ``app.routes`` 直接遍历**：这个 FastAPI 版本把 ``include_router``
    的结果包成 ``_IncludedRouter`` 惰性对象，顶层只有 36 个元素（实测），
    直接数会以为「路由很少」——一个静默失效的空断言。真实路由挂在它的
    ``original_router`` 上。
    """

    def walk(routes):
        for r in routes:
            sub = getattr(r, "routes", None)
            if not sub:
                orig = getattr(r, "original_router", None)
                sub = getattr(orig, "routes", None) if orig is not None else None
            if sub:
                yield from walk(sub)
            else:
                yield r

    return [r for r in walk(app.routes) if hasattr(r, "dependant") and hasattr(r, "path")]


def _dep_names(dep) -> list:
    """依赖树里的函数名（递归）。"""
    out = []
    if dep.call is not None:
        out.append(getattr(dep.call, "__name__", str(dep.call)))
    for d in dep.dependencies:
        out.extend(_dep_names(d))
    return out


def _route_keys(app) -> set:
    """``{"METHOD /path"}``，忽略 HEAD / OPTIONS。"""
    keys = set()
    for r in _all_routes(app):
        for m in r.methods or set():
            if m in ("HEAD", "OPTIONS"):
                continue
            keys.add(f"{m} {r.path}")
    return keys


def _wired_admin_keys(app) -> set:
    """真实依赖树里挂了 ``require_admin`` 的 ``{"METHOD /path"}``。"""
    keys = set()
    for r in _all_routes(app):
        if "require_admin" not in _dep_names(r.dependant):
            continue
        for m in r.methods or set():
            if m in ("HEAD", "OPTIONS"):
                continue
            keys.add(f"{m} {r.path}")
    return keys


@pytest.fixture
def real_app():
    from app.main import app as a

    return a


class TestEveryWriteRouteIsClassified:
    """每个写接口都必须被显式分过类。"""

    def test_every_write_route_is_in_exactly_one_list(self, real_app):
        writes = {k for k in _route_keys(real_app) if not k.startswith("GET ")}
        assert len(writes) > 100, f"只枚举到 {len(writes)} 个写接口，这个用例可能已经失效"

        unclassified = sorted(writes - ADMIN_ONLY - OPEN_WRITE)
        assert not unclassified, (
            "这些写接口还没决定要不要管理员权限。"
            "判据：它改的是不是「对所有人生效」的东西（凭据 / 身份 / 权限 / "
            "平台能力集 / 全局索引 / 全局运行时开关）？是 → 进 ADMIN_ONLY 并挂 "
            "Depends(require_admin)；否 → 进 _OPEN_WRITE_GROUPS 并写清理由。\n  "
            + "\n  ".join(unclassified)
        )

    def test_no_phantom_entries(self, real_app):
        """清单里不许有已经不存在的路由——那是「写了不生效」的另一种形态。"""
        real = _route_keys(real_app)
        phantom = sorted((ADMIN_ONLY | OPEN_WRITE) - real)
        assert not phantom, f"清单里有已经不存在的路由：{phantom}"

    def test_the_two_lists_do_not_overlap(self):
        overlap = ADMIN_ONLY & OPEN_WRITE
        assert not overlap, f"同一个接口被归了两类：{sorted(overlap)}"

    def test_every_open_write_group_says_why(self):
        for reason, routes in _OPEN_WRITE_GROUPS:
            assert len(reason) > 20, f"这一组没有写清楚理由：{routes[:3]}"
            assert routes, "空分组"


class TestEveryAdminRouteSaysWhy:
    """每个管理接口都要说出它命中哪一类（与写侧对称，第 138 轮）。

    第 25 轮只给写接口建了 `_OPEN_WRITE_GROUPS`，ADMIN_ONLY 里为什么是这些，
    只有几行注释。到了第 138 轮，ADMIN_ONLY 一下从 32 条涨到 63 条——
    没有分组判据的清单是没人敢动的清单。
    """

    def test_the_groups_cover_every_admin_route(self):
        missing = sorted(set(ADMIN_ONLY) - ADMIN_READ)
        assert not missing, f"这些管理接口没进任何分组、也就没有理由：{missing}"
        extra = sorted(ADMIN_READ - set(ADMIN_ONLY))
        assert not extra, (
            f"分组里声明了 ADMIN_ONLY 没有的接口（清单分叉）：{extra}"
        )

    def test_no_route_appears_in_two_groups(self):
        seen, dup = set(), set()
        for _, routes in _ADMIN_ONLY_GROUPS:
            for key in routes:
                if key in seen:
                    dup.add(key)
                seen.add(key)
        assert not dup, f"同一个接口被放进了两组，理由会互相矛盾：{sorted(dup)}"

    def test_every_admin_group_says_why(self):
        for reason, routes in _ADMIN_ONLY_GROUPS:
            assert len(reason) > 20, f"这一组没有写清楚理由：{routes[:3]}"
            assert routes, "空分组"

    def test_reads_are_now_part_of_the_policy(self):
        """本轮的**判据变化**本身也要有守卫。

        第 25 轮立的清单里 GET 只有 5 条（用户、角色、密钥，加第 56 轮的回收站两条）；
        如果哪天有人以「读接口不该管权限」为由整批撤掉本轮的门，
        这条用例会红，逼他重新过一次决策而不是顺手删。

        第 140 轮把运行态的六条 GET 从「管理员」挪进「按归属过滤」，所以这条下限
        从 30 降到 **24**（ADMIN_ONLY 现有 25 条 GET，留 1 条余量）。
        下限降了但覆盖面没降 —— 见下面
        :meth:`TestReadsAreEitherFencedOrScoped.test_every_governance_read_is_classified`。
        """
        reads = {k for k in ADMIN_ONLY if k.startswith("GET ")}
        assert len(reads) >= 24, (
            f"管理接口里只剩 {len(reads)} 条 GET —— 第 138 轮立的"
            "「读出来的是全站治理/观测数据或别人的内容 → 管理员」这条判据被撤了"
        )


class TestReadsAreEitherFencedOrScoped:
    """第 140 轮 W90 的口径：**每个治理/观测读接口要么锁管理员，要么按归属过滤。**

    只加一张「按归属」清单而不守住它，最可能的结局是两种：
    一是有人觉得「普通用户看不见就安全」，把 ``require_admin`` 又挂回去（于是普通用户
    连自己的运行都读不到，回到 W90）；二是觉得「反正登录就能读」，把归属条件删掉
    （于是列表变成读全站）。两条都要红，所以两条都单独钉。
    """

    def test_the_two_lists_do_not_overlap(self):
        both = ADMIN_ONLY & OWNER_SCOPED_READ
        assert not both, f"同一个读接口既声明锁管理员、又声明按归属过滤：{sorted(both)}"

    def test_owner_scoped_routes_are_real(self, real_app):
        phantom = sorted(OWNER_SCOPED_READ - _route_keys(real_app))
        assert not phantom, f"按归属清单里有已经不存在的路由：{phantom}"

    def test_owner_scoped_routes_do_not_carry_the_admin_dependency(self, real_app):
        wired = _wired_admin_keys(real_app)
        leaked = sorted(OWNER_SCOPED_READ & wired)
        assert not leaked, (
            f"这些接口按归属过滤就够了，却挂回了 require_admin —— "
            f"普通用户又会变成整页 403（第 138 轮的 W90 复发）：{leaked}"
        )

    def test_every_owner_scoped_group_says_why(self):
        for reason, routes in _OWNER_SCOPED_GROUPS:
            assert len(reason) > 20, f"这一组没有写清楚理由：{routes[:3]}"
            assert routes, "空分组"

    def test_every_governance_read_is_classified(self, real_app):
        """**撤门必须经过这里**：读接口的总数下限 + 两条清单并集不遗漏。

        第 138 轮新增 31 条读接口时立的下限是「GET 且管理员 ≥ 30」；本轮把其中 6 条
        换成按归属过滤，于是判据升级为 **管理员 ∪ 按归属 ≥ 31 条 GET** ——
        收口的总面积不许缩小，只是形状从「锁」变成「过滤」。
        """
        fenced_gets = {k for k in ADMIN_ONLY if k.startswith("GET ")}
        scoped_gets = {k for k in OWNER_SCOPED_READ if k.startswith("GET ")}
        covered = fenced_gets | scoped_gets
        assert len(scoped_gets) >= 6, (
            f"按归属过滤的读接口只剩 {len(scoped_gets)} 条（第 140 轮立的是 6 条）"
        )
        assert len(covered) >= 30, (
            f"治理/观测读接口的收口面积从 30 缩到 {len(covered)} 条 —— "
            "要么把某条读口整批裸开，要么就是清单分叉了"
        )
        real = _route_keys(real_app)
        assert covered <= real, f"清单里有不存在的路由：{sorted(covered - real)}"


class TestTheWiringMatchesTheDeclaration:
    """真实依赖树必须与声明一致（守「意图」，不守源码文本）。"""

    def test_the_protected_routes_are_exactly_the_declared_ones(self, real_app):
        wired = _wired_admin_keys(real_app)
        assert wired == set(ADMIN_ONLY), (
            "声明与实际接线不一致。\n"
            f"  声明了但没挂：{sorted(set(ADMIN_ONLY) - wired)}\n"
            f"  挂了但没声明：{sorted(wired - set(ADMIN_ONLY))}"
        )

    def test_require_admin_is_no_longer_dead_code(self, real_app):
        """第 25 轮之前它全仓零调用——一个写好的守卫没人用，等于没有。"""
        assert _wired_admin_keys(real_app), "require_admin 又变成死代码了"

    def test_no_open_write_route_carries_the_admin_dependency(self, real_app):
        leaked = _wired_admin_keys(real_app) & OPEN_WRITE
        assert not leaked, f"这些接口声明「不需要管理员」却挂了守卫：{sorted(leaked)}"


# ============ 三、行为：普通用户 403、管理员放行 ============


def _token(is_admin: bool, **claims) -> str:
    payload = {"sub": "tester", "user_id": 2, "is_admin": is_admin}
    payload.update(claims)
    return AuthService.create_access_token(payload)


def _register_user(prefix: str, is_admin: bool = False):
    """建一个**真实**账号，返回 ``(username, user_id)``。

    **必须在 TestClient 上下文里调用**：建表在应用的 lifespan 里，
    没进去就还没有库可用。

    第 29 轮起，中间件判定「你是不是管理员 / 还能不能用」以**库**为准——
    Token 里的 ``is_admin`` 只代表签发那一刻（这正是本轮修的「降级不生效」）。
    于是「造一个自称管理员的 Token」这种写法不再成立，
    用例必须真的有这么一个账号。
    """
    import time

    from app.core.auth import invalidate_account_state
    from app.core.database import DatabaseFactory
    from app.models import User

    name = f"{prefix}{int(time.time() * 1000) % 100000000}"
    user = AuthService.register_user(name, "init-pass-123")
    assert user is not None, "测试账号没建起来"
    if is_admin:
        with DatabaseFactory.session_scope() as s:
            s.query(User).filter(User.id == user.id).first().is_admin = True
    # 直接改库绕过了接口，所以要自己清缓存——否则「刚建好的管理员」在
    # 一个 TTL 内仍会被判成「不存在」。
    invalidate_account_state(user.id)
    return name, user.id


def _delete_user(name: str) -> None:
    """删掉测试账号。**必须在 TestClient 上下文里调用**。"""
    from app.core.auth import invalidate_account_state
    from app.core.database import DatabaseFactory
    from app.models import User

    with DatabaseFactory.session_scope() as s:
        row = s.query(User).filter(User.username == name).first()
        if row is not None:
            invalidate_account_state(row.id)
            s.delete(row)


def _set_must_change(uid: int, value: bool) -> None:
    """直接改库把「必须先改口令」置上/摘下，并清缓存。

    直接改库是有意的：要验的是**中间件在库里看到标记后的处置**，
    而不是某个接口有没有把它写对（那条由 TestLoginCarriesTheFlagEndToEnd 验）。
    """
    from app.core.auth import invalidate_account_state
    from app.core.database import DatabaseFactory
    from app.models import User

    with DatabaseFactory.session_scope() as s:
        s.query(User).filter(User.id == uid).first().must_change_password = value
    invalidate_account_state(uid)


def _app():
    """真实应用（带 lifespan：进 TestClient 时建表、放默认管理员）。"""
    from app.main import app as real_app

    return real_app


@pytest.fixture
def auth_on(real_app):
    """打开鉴权并重建中间件栈。

    中间件栈是首次启动时构建并缓存的，改了配置必须重建，
    否则用例会拿着旧的（关闭状态）栈跑，静默变成空断言。
    """
    from app.core.config import ConfigFactory

    cfg = ConfigFactory()
    old = cfg.get("auth.enabled")
    cfg.set("auth.enabled", True)
    real_app.middleware_stack = real_app.build_middleware_stack()
    try:
        yield real_app
    finally:
        cfg.set("auth.enabled", old if old is not None else False)
        real_app.middleware_stack = real_app.build_middleware_stack()


class TestNormalUserIsRefused:
    """普通用户打管理接口 → 403。

    这一条是本轮靶子的**直接反证**：修复前这 25 个接口（第 25 轮的清单，
    现在 63 个）对任何登录用户都是 200，包括「把自己变成管理员」和
    「改掉管理员的口令」。

    第 149 轮：这几条原先裸造一个 ``user_id=2 / sub="tester"`` 的普通用户 Token
    ——那是**假定开发库里恰好存在 id=2 的账号**。该账号某次被清掉后，中间件
    按库判定「账号不存在或已停用」→ 401，而断言要的是 403，于是四条一起红；
    失败信息指向鉴权代码，看不出是测试前提烂了。改成每个用例自己建普通账号。
    """

    def _normal(self, c):
        """在 TestClient 上下文里建一个**真实**普通账号，返回 ``(name, uid, headers)``。"""
        name, uid = _register_user("r29nu")
        return name, uid, {"Authorization": "Bearer " + _token(False, sub=name, user_id=uid)}

    def test_every_admin_route_answers_403_to_a_normal_user(self, auth_on):
        # require_admin 的缺省值必须是 fail-closed（False）。这是一条**没有可观测
        # 行为差异**的判据：check_identity 目前总会把 is_admin 写进身份字典，
        # 于是「缺键 → True」在行为上根本看不出来——只能从源头钉住这个表达式。
        _src = AUTH_SOURCE.read_text(encoding="utf-8")
        assert 'authenticated.get("is_admin", False)' in _src, (
            "require_admin 的缺省值不是 fail-closed —— 缺 is_admin 键的身份会被当成管理员"
        )

        bad = []
        unmapped = []
        with TestClient(auth_on) as c:
            name, _, headers = self._normal(c)
            try:
                for key in sorted(ADMIN_ONLY):
                    method, path = key.split(" ", 1)
                    # 路径参数随便给一个值：依赖解析发生在路由函数之前，
                    # 拿不到管理员身份就 403，根本走不到业务逻辑。
                    #
                    # 第 138 轮：改成**逐段解析 + 未登记就报错**。此前这里是一串
                    # `.replace("{user_id}", ...)`，新增一类路径参数（本轮就多了
                    # {conversation_id}/{run_id}/{request_id}）时它会**原样发出去**，
                    # 匹配不到路由 → 404 → 断言看的是「不等于 403」→ 误报成放行，
                    # 或者更糟：404 被当成"这条不用测"混过去。
                    url = path
                    for seg in path.split("/"):
                        if seg.startswith("{") and seg.endswith("}"):
                            param = seg[1:-1]
                            if param not in _PATH_SAMPLES:
                                unmapped.append(f"{key} 的 {{{param}}} 没有样本值")
                                continue
                            url = url.replace(seg, _PATH_SAMPLES[param])
                    r = c.request(method, url, headers=headers, json={})
                    if r.status_code != 403:
                        bad.append(f"{key} → {r.status_code} {r.text[:60]}")
            finally:
                _delete_user(name)
        assert not unmapped, "\n  ".join(unmapped)
        assert not bad, "这些管理接口对普通用户放行了：\n  " + "\n  ".join(bad)

    def test_a_normal_user_cannot_promote_itself(self, auth_on):
        """本轮最严重的一条：自己把自己变成管理员。"""
        with TestClient(auth_on) as c:
            name, _uid, headers = self._normal(c)
            try:
                r = c.put(f"/api/users/{_uid}", headers=headers, json={"is_admin": True})
            finally:
                _delete_user(name)
        assert r.status_code == 403, f"普通用户能改自己的 is_admin：{r.status_code}"

    def test_a_normal_user_cannot_take_over_the_admin_password(self, auth_on):
        """比上一条更隐蔽：不改自己的权限，直接改管理员的登录口令。"""
        with TestClient(auth_on) as c:
            name, _, headers = self._normal(c)
            try:
                r = c.put("/api/users/1", headers=headers, json={"password": "hijacked-123"})
            finally:
                _delete_user(name)
        assert r.status_code == 403, f"普通用户能改别人的口令：{r.status_code}"

    def test_the_403_says_what_is_missing(self, auth_on):
        """403 必须能读：界面要原样把它显示出来。"""
        with TestClient(auth_on) as c:
            name, _, headers = self._normal(c)
            try:
                r = c.get("/api/users", headers=headers)
            finally:
                _delete_user(name)
        assert r.status_code == 403
        assert "管理员" in r.text, f"403 没说清缺什么：{r.text[:120]}"

    def test_every_normal_token_is_backed_by_a_real_account(self):
        """本类的普通用户 Token 必须来自**真实账号**（第 149 轮红过）。

        取证：四条用例原先裸造 ``user_id=2 / sub="tester"`` 的 Token，等于假定
        开发库里恰好有 id=2 的账号。那个账号被清掉后，中间件按库判定「账号
        不存在或已停用」→ 401（判得对），而断言要的是 403 —— 四条一起红，
        失败信息却指向鉴权代码。判据：本类里每一处普通用户 Token 都带真实
        ``sub``/``user_id``，裸造的那种不许再出现。
        """
        import inspect

        body = inspect.getsource(TestNormalUserIsRefused)
        bad = [
            line.strip()
            for line in body.splitlines()
            if "_token(False" in line and "sub=name, user_id=uid" not in line
        ]
        assert not bad, "本类又出现了裸造的普通用户 Token（环境假设会再红一次）：\n  " + "\n  ".join(bad)

    def test_an_admin_passes(self, auth_on):
        """反向：管理员必须过得去，否则这是「谁都不能用」而不是「权限」。

        第 29 轮起「是不是管理员」以**库**为准，所以要真的建一个管理员账号，
        而不是造一个自称管理员的 Token（那种 Token 现在会被改回 false）。
        """
        with TestClient(auth_on) as c:
            name, uid = _register_user("r29ok", is_admin=True)
            headers = {"Authorization": "Bearer " + _token(True, sub=name, user_id=uid)}
            try:
                assert c.get("/api/users", headers=headers).status_code == 200
            finally:
                _delete_user(name)

    def test_open_write_routes_still_work_for_a_normal_user(self, auth_on):
        """只读/只算类的接口不该被误伤。

        用「不带凭据 → 401」而不是「403」来判：401 说明请求已经过了权限这一层，
        挡它的是认证。挑两个不会真的写东西的接口（检索调试、分块预览）。
        """
        with TestClient(auth_on) as c:
            name, _, headers = self._normal(c)
            try:
                for path, body in (
                    ("/api/knowledge-base/search", {"query": "x", "top_k": 1}),
                    ("/api/knowledge-base/chunk-preview", {"text": "abc"}),
                ):
                    r = c.post(path, headers=headers, json=body)
                    assert r.status_code != 403, f"{path} 被误判成管理接口：{r.status_code}"
            finally:
                _delete_user(name)


class TestAuthOffKeepsWorking:
    """鉴权关闭时管理接口仍然可用。

    **这是一条刻意的决策（D-25-2），不是遗漏。**
    「权限」是「身份」的下游：鉴权关闭时没有身份，也就不存在「谁是谁」。
    反过来若硬拦，关闭鉴权的前端不带 Token，「用户与权限」页会直接 403——
    那是把一个安全修复变成一次故障。
    注意：出厂默认自第 143 轮（D54）起是**开启**，这条说的是**显式关掉之后**。
    """

    def test_explicitly_disabled_auth_leaves_admin_routes_open(self):
        from app.core.auth import auth_enabled
        from app.core.config import ConfigFactory
        from app.main import app as real_app

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        cfg.set("auth.enabled", False)
        try:
            assert auth_enabled() is False, "没能显式关掉鉴权，这条用例的前提不成立"
            with TestClient(real_app) as c:
                assert c.get("/api/users").status_code == 200, (
                    "显式关闭鉴权（AF_AUTH_ENABLED=false）后管理接口被拦了——"
                    "这会让 33 个页面里的一整页直接不可用"
                )
                assert c.get("/api/apikeys").status_code == 200
        finally:
            cfg.set("auth.enabled", old if old is not None else False)

    def test_the_switch_is_the_single_source_of_truth(self):
        """开关只能有一个读取点，否则迟早分叉成「一个说开着、一个说关着」。"""
        from app.core.config import ConfigFactory
        from app.core.auth import auth_enabled
        from app.middleware import auth as mw

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        try:
            cfg.set("auth.enabled", True)
            assert auth_enabled() is True
            assert mw.auth_status()["enabled"] is True
            cfg.set("auth.enabled", False)
            assert auth_enabled() is False
            assert mw.auth_status()["enabled"] is False
        finally:
            cfg.set("auth.enabled", old if old is not None else False)

    def test_auth_enabled_has_one_home(self):
        """定义只在 core.auth 一处；middleware 只 import，不自己再算一遍。"""
        import inspect

        from app.middleware import auth as mw

        src = inspect.getsource(mw)
        assert "def auth_enabled" not in src, "middleware 里又出现了一份 auth_enabled 定义"
        assert "from ..core.auth import" in src and "auth_enabled" in src


# ============ 四、必须先改口令 ============


class TestMustChangePasswordIsEnforced:
    """口令是系统设定的账号，除了改口令什么都做不了。

    只把标记写进库是不够的：那样「强制改密」只是一句提示，
    用公开的出厂口令登进来的人不点那个按钮，照样拥有全部权限。
    """

    @pytest.fixture
    def account_ok(self, monkeypatch):
        """把「账号状态」的数据源换成一个活着、启用、非管理员的账号。

        本类测的是**中间件对 `mcp` 声明的处置**，用的是自建的最小 app（没有库）。
        第 29 轮起中间件会回库核对账号状态，没有库就会 fail-closed 成 401，
        于是这些用例根本走不到它们要测的那一步。

        换掉的是取数那一步（``_load_account_state``），判定逻辑一行没绕过；
        真正**回库**那条路由由 ``tests/test_auth_account_state.py`` 端到端覆盖。
        """
        from app.core import auth as core_auth

        def fake(user_id):  # noqa: ANN001
            return {
                "found": True,
                "is_active": True,
                "is_admin": False,
                "must_change_password": False,
            }

        monkeypatch.setattr(core_auth, "_load_account_state", fake)

    @staticmethod
    def _app():
        a = FastAPI()

        @a.get("/api/whoami")
        async def whoami(request: Request):  # noqa: ANN202
            return {"user": getattr(request.state, "user", None)}

        @a.get("/api/auth/password")
        async def change():  # noqa: ANN202
            return {"ok": True}

        @a.get("/api/auth/me")
        async def me():  # noqa: ANN202
            return {"ok": True}

        @a.get("/api/conversations")
        async def convs():  # noqa: ANN202
            return {"ok": True}

        a.add_middleware(AuthMiddleware, config={"enabled": True})
        return a

    def test_an_ordinary_request_is_refused(self, account_ok):
        with TestClient(self._app()) as c:
            r = c.get("/api/conversations", headers={"Authorization": "Bearer " + _token(False, mcp=True)})
        assert r.status_code == 403, f"没改口令却拿到了业务数据：{r.status_code}"
        assert r.json().get("must_change_password") is True, "403 里没带标记，前端认不出来"

    def test_the_password_change_path_is_reachable(self, account_ok):
        with TestClient(self._app()) as c:
            r = c.get("/api/auth/password", headers={"Authorization": "Bearer " + _token(False, mcp=True)})
        assert r.status_code == 200, "改口令的入口自己被挡住了——标记一旦置上就摘不掉"

    def test_identity_endpoints_stay_reachable(self, account_ok):
        with TestClient(self._app()) as c:
            for p in ("/api/auth/me",):
                r = c.get(p, headers={"Authorization": "Bearer " + _token(False, mcp=True)})
                assert r.status_code == 200, f"{p} 被挡住了，前端说不出「为什么要改口令」"

    def test_a_normal_token_is_not_affected(self, account_ok):
        with TestClient(self._app()) as c:
            assert c.get("/api/conversations", headers={"Authorization": "Bearer " + _token(False)}).status_code == 200

    def test_refresh_does_not_launder_the_flag(self):
        """刷新 Token 不能让「必须先改口令」消失。

        否则绕过的办法只有一步：调一次 ``/api/auth/refresh`` 换张新 Token。

        第 29 轮把这条用例改成了**真实账号 + 库里标记为真、Token 里为假**：
        这正好同时守住两件事——刷新不丢声明，以及「库里的标记能压过 Token 里
        没有的声明」。原先它用一个裸造的 ``user_id=2`` Token，在干净的库上
        那个 id 根本不存在，用例会 401（只是本地库里有残留行才恰好通过）。
        """
        with TestClient(_app()) as c:
            name, uid = _register_user("r29refresh", is_admin=False)
            try:
                _set_must_change(uid, True)
                # Token 里**没有** mcp，标记只在库里
                r = c.post("/api/auth/refresh", headers={"Authorization": "Bearer " + _token(False, sub=name, user_id=uid)})
                assert r.status_code == 200, r.text[:200]
                new_token = r.json()["data"]["access_token"]
                assert AuthService.decode_token(new_token).get("mcp") is True, (
                    "刷新之后 mcp 声明丢了——改密这件事可以靠刷新一次绕过"
                )
            finally:
                _delete_user(name)

    def test_the_password_endpoint_hands_back_a_clean_token(self):
        """改完口令要换发一张不带 mcp 的新 Token。

        不换的话客户端还拿着旧 Token，会被中间件继续拦在门外——
        用户会觉得「改完了还是什么都点不动」。
        """
        import inspect

        src = inspect.getsource(__import__("app.api.auth_api", fromlist=["x"]))
        assert '"mcp": False' in src, "改口令之后没有换发一张干净的 Token"


class TestLoginCarriesTheFlagEndToEnd:
    """登录这条路上，「必须先改口令」必须真的传下去。

    上面那条用例是直接造 Token 验中间件，绕过了登录接口；
    这里从登录接口走一遍，确保声明真的是它发出去的。
    """

    @staticmethod
    def _register(prefix: str):
        """建一个测试账号。

        **必须在 TestClient 上下文里调用**：建表在应用的 lifespan 里，
        没进去就还没有库可用（``数据库未初始化``）。
        """
        import time

        name = f"{prefix}{int(time.time() * 1000) % 100000000}"
        user = AuthService.register_user(name, "init-pass-123")
        assert user is not None, "测试账号没建起来"
        return name, user

    @staticmethod
    def _cleanup(name: str):
        """删掉测试账号。

        **必须在 TestClient 上下文里调用**：应用的 lifespan 退出时会释放
        连接，出了 `with` 再碰数据库就是 ``数据库未初始化``。
        """
        from app.core.database import DatabaseFactory
        from app.models import User

        with DatabaseFactory.session_scope() as s:
            s.query(User).filter(User.username == name).delete()

    def test_login_reports_and_encodes_the_flag(self):
        from app.core.database import DatabaseFactory
        from app.main import app as real_app
        from app.models import User

        with TestClient(real_app) as c:
            name, user = self._register("mcpok")
            with DatabaseFactory.session_scope() as s:
                s.query(User).filter(User.id == user.id).first().must_change_password = True
            r = c.post("/api/auth/login", json={"username": name, "password": "init-pass-123"})
            assert r.status_code == 200, r.text[:200]
            data = r.json()["data"]
            assert data["user"]["must_change_password"] is True, "登录响应没告诉前端要改口令"
            assert AuthService.decode_token(data["access_token"]).get("mcp") is True, (
                "Token 里没有 mcp 声明——中间件拦不住，强制改密只是一句提示"
            )
            self._cleanup(name)

    def test_an_admin_reset_forces_the_owner_to_change_it(self, auth_on):
        """管理员重置了别人的口令 → 本人必须改一次。

        否则「管理员知道这个人的口令」会长期成立。

        第 29 轮起「是不是管理员」以**库**为准，所以这里要真的建一个管理员；
        否则这条用例会在 `PUT` 那一步就 403 掉，测不到它真正想测的东西。
        """
        from app.core.database import DatabaseFactory
        from app.models import User

        with TestClient(auth_on) as c:
            admin_name, admin_uid = _register_user("r29reset", is_admin=True)
            name, user = self._register("mcpreset")
            try:
                headers = {
                    "Authorization": "Bearer " + _token(True, sub=admin_name, user_id=admin_uid)
                }
                r = c.put(f"/api/users/{user.id}", headers=headers, json={"password": "reset-by-admin-1"})
                assert r.status_code == 200, r.text[:200]
                with DatabaseFactory.session_scope() as s:
                    row = s.query(User).filter(User.id == user.id).first()
                    assert bool(row.must_change_password) is True, (
                        "管理员重置口令后没有要求本人改——那个人会一直用着管理员知道的口令"
                    )
            finally:
                self._cleanup(name)
                _delete_user(admin_name)

    def test_the_allowlist_has_no_phantom_paths(self):
        """白名单里不许有服务端根本不存在的路径。

        写进来一个永远命不中的条目，与「配置里写了不生效」是同一个病：
        它让读代码的人以为某条路已经通着。
        """
        from app.main import app as real_app
        from app.middleware.auth import _MUST_CHANGE_ALLOWED

        real = _route_keys(real_app)
        phantom = sorted(p for p in _MUST_CHANGE_ALLOWED if f"GET {p}" not in real and f"POST {p}" not in real)
        assert not phantom, f"改密白名单里有不存在的路径：{phantom}"

    def test_the_allowlist_does_not_open_anything_business(self):
        from app.middleware.auth import _MUST_CHANGE_ALLOWED

        for p in _MUST_CHANGE_ALLOWED:
            assert p.startswith("/api/auth/"), f"{p} 不是身份类接口，不该在改密白名单里"


class TestPasswordChangeIsReal:
    """自助改口令：改了就是改了，且只能改自己的。"""

    @staticmethod
    def _client():
        from app.main import app as real_app

        return TestClient(real_app)

    def test_change_password_round_trip(self):
        from app.core.auth import PasswordHasher

        with self._client() as c:
            name = f"pwchk{int(__import__('time').time() * 1000) % 100000000}"
            user = AuthService.register_user(name, "old-pass-123")
            assert user is not None
            try:
                ok, reason = AuthService.change_password(user.id, "old-pass-123", "new-pass-456")
                assert ok, reason
                assert AuthService.authenticate_user(name, "new-pass-456") is not None
                assert AuthService.authenticate_user(name, "old-pass-123") is None
            finally:
                from app.core.database import DatabaseFactory
                from app.models import User

                with DatabaseFactory.session_scope() as s:
                    s.query(User).filter(User.username == name).delete()

    def test_wrong_old_password_is_refused(self):
        with self._client() as c:
            name = f"pwbad{int(__import__('time').time() * 1000) % 100000000}"
            user = AuthService.register_user(name, "old-pass-123")
            try:
                ok, reason = AuthService.change_password(user.id, "not-the-old-one", "new-pass-456")
                assert not ok and "旧口令" in reason, reason
            finally:
                from app.core.database import DatabaseFactory
                from app.models import User

                with DatabaseFactory.session_scope() as s:
                    s.query(User).filter(User.username == name).delete()

    def test_the_factory_default_cannot_be_chosen_as_the_new_password(self):
        """刚刚才在治理「出厂默认口令」，不能反手把它设成新口令。"""
        with self._client() as c:
            name = f"pwleg{int(__import__('time').time() * 1000) % 100000000}"
            user = AuthService.register_user(name, "old-pass-123")
            try:
                ok, reason = AuthService.change_password(user.id, "old-pass-123", "admin123")
                assert not ok and "出厂" in reason, reason
            finally:
                from app.core.database import DatabaseFactory
                from app.models import User

                with DatabaseFactory.session_scope() as s:
                    s.query(User).filter(User.username == name).delete()

    def test_changing_the_password_clears_the_flag(self):
        """没有这条出口，标记一旦置上就摘不掉。"""
        from app.core.database import DatabaseFactory
        from app.models import User

        with self._client() as c:
            name = f"pwflag{int(__import__('time').time() * 1000) % 100000000}"
            user = AuthService.register_user(name, "old-pass-123")
            try:
                with DatabaseFactory.session_scope() as s:
                    row = s.query(User).filter(User.id == user.id).first()
                    row.must_change_password = True
                assert AuthService.get_profile(user.id)["must_change_password"] is True
                ok, _ = AuthService.change_password(user.id, "old-pass-123", "new-pass-456")
                assert ok
                assert AuthService.get_profile(user.id)["must_change_password"] is False
            finally:
                with DatabaseFactory.session_scope() as s:
                    s.query(User).filter(User.username == name).delete()


class TestDefaultAdminHasNoPublicPassword:
    """出厂口令不再是一个公开常量。

    **判据是结果，不是源码文本。** 第 24 轮的教训：守卫一旦绑定了具体写法，
    实现换个写法它就静默失效。这里只问一个问题——
    「在一个全新的空库上跑一次启动逻辑，管理员的口令是不是一个公开值？」
    """

    @staticmethod
    def _fresh_admin(tmp_path, extra_env=None):
        """在独立进程 + 独立空库上真跑一次启动逻辑，回报管理员的口令状态。"""
        import os
        import subprocess
        import sys
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        db = tmp_path / "perm_fresh.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
        env.pop("AF_ADMIN_PASSWORD", None)
        if extra_env:
            env.update(extra_env)
        code = (
            "from app.core.database import DatabaseFactory\n"
            "from app.core.auth import PasswordHasher\n"
            "from app.services.bootstrap import ensure_default_admin\n"
            "from app.models import User\n"
            "DatabaseFactory.initialize()\n"
            "DatabaseFactory.create_tables()\n"
            "ensure_default_admin()\n"
            "with DatabaseFactory.session_scope() as s:\n"
            "    u = s.query(User).filter(User.is_admin.is_(True)).first()\n"
            "    print('LEGACY=' + str(PasswordHasher.verify('admin123', u.hashed_password)))\n"
            "    print('MUSTCHANGE=' + str(bool(u.must_change_password)))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode == 0, f"新库里跑启动逻辑就报错：{proc.stderr[-500:]}"
        return proc.stdout

    def test_a_fresh_database_uses_the_admin123_default_requested_by_the_user(self, tmp_path):
        """第 148 轮用户明确要求「管理员账号密码设置为 admin admin123」。

        这条判据此前是反的（第 124 轮：新库不许用公开的 admin123、且必须
        强制改密）。用户这次直接指定了出厂口径，于是判断翻转为：新库确实是
        admin/admin123，且**不**要求首次改密——否则「用 admin123 登进去」
        会在登录后立刻被改密墙挡住。风险已知：公开默认口令只能靠运维用
        AF_ADMIN_PASSWORD 覆盖或登录后改掉，启动日志里有警告。
        """
        out = self._fresh_admin(tmp_path)
        assert "LEGACY=True" in out, (
            "新库的管理员口令不是用户指定的 admin123——"
            "登录页之外没有任何地方再告诉用户口令是什么"
        )
        assert "MUSTCHANGE=False" in out, (
            "出厂口令已经是用户指定的 admin123，却还要强制改密——"
            "用户要的是能直接用这组口令登录"
        )

    def test_the_operator_can_set_the_password_explicitly(self, tmp_path):
        """留一个口子：运维用 AF_ADMIN_PASSWORD 自己定，且不强制改。"""
        out = self._fresh_admin(tmp_path, {"AF_ADMIN_PASSWORD": "ops-chosen-9182"})
        assert "MUSTCHANGE=False" in out, "运维显式设定的口令不该被要求改"

    def test_is_legacy_default_password_recognises_the_old_value(self):
        """认得出老库里的那个公开口令——这是唯一还留着它的理由。"""
        from app.core.auth import PasswordHasher, is_legacy_default_password

        assert is_legacy_default_password(PasswordHasher.hash("admin123")) is True
        assert is_legacy_default_password(PasswordHasher.hash("something-else")) is False
        assert is_legacy_default_password("") is False


class TestConversationOwnershipIsEnforced:
    """「会话是自己的东西，别人看不到也改不到」必须是真的（第 75 轮）。

    **取证**：本文件第 99 行的声明写着上面那句话，但实现里 ``user_id``
    来自**请求体 / 查询参数**，鉴权身份从未参与 —— 于是任何人都能把会话
    挂到别人名下、按任意 ``user_id`` 过滤、读或删别人的会话。
    「声明与事实对不上」在本项目里出现过多次，但这一次是**安全**声明。
    """

    def _h(self, name, uid):
        return {"Authorization": "Bearer " + _token(False, sub=name, user_id=uid)}

    def _create(self, c, name, uid, title="t"):
        r = c.post("/api/conversations", headers=self._h(name, uid), json={"title": title})
        assert r.status_code == 200, r.text[:150]
        return r.json()["data"]["id"]

    def test_creating_a_conversation_ignores_a_spoofed_user_id(self, auth_on):
        with TestClient(auth_on) as c:
            name, uid = _register_user("r75a")
            try:
                r = c.post(
                    "/api/conversations",
                    headers=self._h(name, uid),
                    json={"title": "x", "user_id": 999999},
                )
                assert r.status_code == 200, r.text[:150]
                cid = r.json()["data"]["id"]
                got = c.get(f"/api/conversations/{cid}", headers=self._h(name, uid)).json()["data"]
                assert got["user_id"] == uid, (
                    f"会话被挂到了请求体指定的 user_id={got['user_id']}（真实身份 {uid}）——"
                    "归属字段可被客户端伪造"
                )
            finally:
                _delete_user(name)

    def test_another_users_conversation_is_not_readable(self, auth_on):
        with TestClient(auth_on) as c:
            n1, u1 = _register_user("r75b1")
            n2, u2 = _register_user("r75b2")
            try:
                cid = self._create(c, n1, u1, "private")
                r = c.get(f"/api/conversations/{cid}", headers=self._h(n2, u2))
                assert r.status_code == 404, f"别人的会话被读到了：{r.status_code} {r.text[:80]}"
            finally:
                _delete_user(n1)
                _delete_user(n2)

    def test_another_users_conversation_is_not_deletable(self, auth_on):
        with TestClient(auth_on) as c:
            n1, u1 = _register_user("r75c1")
            n2, u2 = _register_user("r75c2")
            try:
                cid = self._create(c, n1, u1, "keepme")
                r = c.delete(f"/api/conversations/{cid}", headers=self._h(n2, u2))
                assert r.status_code == 404, f"别人的会话被删了：{r.status_code} {r.text[:80]}"
                # 反向：所有者仍然读得到，证明「拒绝」不是「真删了」
                assert c.get(f"/api/conversations/{cid}", headers=self._h(n1, u1)).status_code == 200
            finally:
                _delete_user(n1)
                _delete_user(n2)

    def test_listing_cannot_be_filtered_to_another_user(self, auth_on):
        """``?user_id=`` 是客户端输入，不能让请求者拿它换一双别人的眼睛。"""
        with TestClient(auth_on) as c:
            n1, u1 = _register_user("r75d1")
            n2, u2 = _register_user("r75d2")
            try:
                cid = self._create(c, n1, u1, "secret")
                r = c.get(f"/api/conversations?user_id={u1}", headers=self._h(n2, u2))
                assert r.status_code == 200, r.text[:120]
                ids = [x["id"] for x in r.json()["data"]]
                assert cid not in ids, "普通用户用 ?user_id= 换到了别人的会话列表"
            finally:
                _delete_user(n1)
                _delete_user(n2)


# --------------------------------------------------------------------------- #
# 第 119 轮 W33：RBAC 的四个零消费方法删除
# --------------------------------------------------------------------------- #
class TestRbacDeadSurfaceStaysDeleted:
    """``has_permission`` / ``get_role`` / ``remove_role`` / ``require_permission`` 没人调。

    最危险的是 ``require_permission``：名字像「鉴权开关」，实际零调用点，
    而且它用到 ``wraps`` / ``HTTPException`` 却**没有 import** —— 真有人接上反而当场 NameError。
    真实鉴权走 ``core/auth.py`` 的依赖（本文件上面那些用例守的就是它）。

    删掉 ``require_permission`` 之后，``check_permission``（管理器方法 + 模块级函数）
    也当场成了死码 —— 之前只有那个坏装饰器在 ``self.check_permission`` 里提过它。
    全仓没有逐用户身份，检查结果没有任何调用者采信，所以一并删除。
    """

    def test_unused_methods_are_gone(self):
        from app.enterprise.rbac import RBACManager, Role

        assert not hasattr(Role, "has_permission"), "Role.has_permission 又回来了：没有调用点"
        for name in ("get_role", "remove_role", "require_permission", "check_permission"):
            assert not hasattr(RBACManager, name), f"RBACManager.{name} 又回来了：没有调用点"

    def test_module_level_check_permission_is_gone(self):
        import app.enterprise.rbac as rbac

        assert not hasattr(rbac, "check_permission"), \
            "模块级 check_permission 又回来了：没有逐用户身份，没人采信它"

    def test_live_methods_remain(self):
        """删除只针对零消费面：被企业页/用户页真正调用的方法必须还在。"""
        from app.enterprise.rbac import RBACManager

        for name in ("assign_role", "get_user_roles", "get_user_permissions", "get_all_roles"):
            assert hasattr(RBACManager, name), f"{name} 是活方法，不该被删掉"
