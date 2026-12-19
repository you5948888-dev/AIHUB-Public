# 贡献指南

感谢您对 AIHUB 项目的关注！我们欢迎任何形式的贡献。

## 如何贡献

### 1. 报告问题

如果您发现了 bug 或有功能建议，请创建 GitHub Issue：

1. 使用清晰的标题描述问题
2. 提供详细的问题描述
3. 包含复现步骤
4. 提供环境信息（Python 版本、操作系统等）

### 2. 提交代码

#### 准备工作

1. Fork 本仓库
2. 克隆到本地：
   ```bash
   git clone https://github.com/you5948888-dev/AIHub.git
   cd AIHub
   ```
3. 创建功能分支：
   ```bash
   git checkout -b feature/your-feature-name
   ```

#### 开发规范

1. **代码风格**
   - 遵循 PEP 8 规范
   - 使用类型注解
   - 编写文档字符串

2. **提交规范**
   - 使用清晰的提交信息
   - 格式：`类型(范围): 描述`
   - 类型：feat, fix, docs, style, refactor, test, chore

3. **测试**
   - 编写单元测试
   - 确保所有测试通过
   - 保持测试覆盖率

#### 提交 Pull Request

1. 确保代码通过所有测试
2. 更新相关文档
3. 创建 Pull Request
4. 填写 PR 描述，说明更改内容

### 3. 改进文档

1. 修复文档错误
2. 添加使用示例
3. 翻译文档

## 开发环境设置

### 1. 环境准备

```bash
# 创建虚拟环境（Python 3.12）
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 安装锁定依赖（含测试与审计工具；仓库没有 requirements-dev.txt）
pip install -r requirements.lock

# 运行配置与密钥
cp .env.example .env       # .env 已被 gitignore，绝不提交
```

开发时至少要确认：`python -c "import app.main"` 能过、`pytest tests/test_api.py -q --no-cov`
能过，再进入全量验证。

### 2. 运行测试

```bash
# 运行所有测试（第 114 轮实测 2519 passed / 0 failed，1231.44s）
pytest

# 运行特定测试
pytest tests/test_module.py

# 运行带覆盖率的测试
pytest --cov=app tests/
```

> 沙箱环境需要绕开默认 pip 安装位置（`<仓库根>` = 你克隆下来的仓库根目录，
> 第 39 轮把这里写死的盘符换掉了——原先是 `D:/Agentflow`，仓库改名后这句话会指向不存在的地方）：
> `PYTHONPATH="<仓库根>/.pylibs" python -m pytest tests/ -q --no-cov`。
> **但 `.pylibs` 里是 cp313 的二进制产物，只配托管解释器 3.13**；一旦换成别的
> Python（含本仓库唯一支持的 3.12），这些 mypyc 模块会直接 import 失败——
> 换解释器时不要带这个 `PYTHONPATH`。`verify_ui_all.sh` 已经处理了这条：
> 只在**没有**设置 `AF_PY` 时才注入 `.pylibs`（`scripts/verify_ui_all.sh:29`）。
> 若套件突然变慢，先跑 `--durations=10` 定位，**别当成环境抖动**——
> 第 9 轮就是这样量出「4 次真实模型调用 = 247 秒」的。

### 3. 前端改动：必须做「产物侧抽读」

前端是单文件原生 JS，**静态断言与接口测试都发现不了脚本级错误**。
曾经发生过一次：某个常量未定义导致顶层脚本中断，
后果是首屏一片空白、7 个导航入口点了没反应——
而当时整套测试全部绿灯。

所以前端改动除了跑单测，还要真正把页面跑起来：

```bash
# 起服务（另开终端）
DATABASE_URL="sqlite:///./data/verify.db" PORT=8091 python -m app.main

# ① 全站走查：41 个页面 / 10 个分组逐个打开，报告脚本错误 / 失败请求 / 可疑文案
#    会先播撒真实量级的数据——空库走查看不出任何问题
DATABASE_URL="sqlite:///./data/verify.db" \
  python scripts/verify_ui_walk.py http://127.0.0.1:8091

# ② 横向验收一把梭（全站走查 + 各类界面契约，需本地浏览器环境）
#    AF_PY 默认值是维护者本机的托管解释器绝对路径，在别人机器上必然不存在——
#    非本机运行必须显式设置；CI 用的就是 AF_PY=python
AF_PY="$(command -v python)" bash scripts/verify_ui_all.sh

# ③ 本地四道门（A pytest / B 变异锚点 / C 横向尺子 / D 真浏览器走查）
#    门 B 独占资源，期间不要并发跑其他 pytest，也不要编辑被跟踪文件
#    注意：final_sweep.py 用 sys.executable 起子进程（scripts/final_sweep.py:57），
#    所以它跟的是「运行它的那个解释器」，AF_PY 前缀对它无效——要控制解释器就直接
#    用该解释器调用：python scripts/final_sweep.py
python scripts/final_sweep.py

# ④ 列表接口契约体检（items/total/limit/offset/has_more）
python scripts/check_list_contract.py http://127.0.0.1:8091

# ⑤ 单功能端到端抽读：真实浏览器加载、逐个导航项打开、驱动撤销/重做
#    playwright 已在 requirements.lock（1.64.0），不用再 pip install；
#    首次只需下载浏览器二进制
python -m playwright install chromium
python scripts/verify_ui_editor.py http://127.0.0.1:8091
python scripts/verify_ui_ppt.py    http://127.0.0.1:8097   # 演示文稿
python scripts/verify_ui_tracing.py http://127.0.0.1:8098  # 运行追踪
```

判据（脚本会自动检查）：

- 控制台**零错误**（`ReferenceError` / `TypeError` 一律视为缺陷）
- 导航项数量 == 已注册页面数量（不存在「有入口无页面」）
- 首屏恰好激活一个页面，内容区非空白
- **操作 → 刷新 → 数据仍在**（改完保存、整页重载，内容不能丢）
- 报错提示里**没有 HTML 标签**、没有 `statusText` 兜底文案
- 界面上的数字与后端 `total` **一致**（不能拿首屏条数当总数）

> **走查必须带数据。** 第 7~9 轮的缺陷全在「有数据」时才现形：
> 列表静默截断、总数取错、勾选被轮询抹掉——空库一律显示空态，看不出问题。
> `verify_ui_walk.py` 的 `seed()` 会播撒超过各页单页上限的数据量。

> 沙箱里设了 `http_proxy`，浏览器会把本机请求也发给代理并报
> `ERR_PROXY_CONNECTION_FAILED`。脚本已用 `--no-proxy-server` 处理，
> 自己写脚本时记得加上（httpx 侧用 `trust_env=False`）。

`tests/test_frontend_pages.py` 里有一组等价的自动守卫（加载 `index.html` 即可，
无需起服务），未安装 playwright 时自动跳过——**但静态守卫仍会执行**。

### 4. 外部资源：必须非阻塞且可降级

`<head>` 里**不允许**同步加载第三方脚本。曾经 `marked` 就是这么引的：
离线 / 内网环境下请求一直挂起，解析器卡在 `<head>`，
`document.body` 都不存在——**整个应用白屏，控制台却一条错误都没有**。

新增外部依赖必须同时满足三条：

1. **非阻塞**：动态注入或 `async`，绝不能让解析等它；
2. **可降级**：加载失败时功能退化但不能崩（Markdown 有内置渲染器兜底）；
3. **留痕**：失败时 `console.warn('[AIHUB] …')`，便于用户反馈时定位。

另外，**启动逻辑不能挂在 `load` 上**：动态注入的脚本会推迟 `load`，
离线时启动会被无限期拖延。用 `DOMContentLoaded` 为主、`load` 兜底。

守卫：`tests/test_frontend_pages.py::TestNoBlockingExternalResources`。

### 5. 限流：改配额要同时改代码与配置

限流的键与配额由**仓库根 `config.yaml`** 的 `rate_limit` 块驱动（`config/config_enterprise.yaml`
只是取值参考，运行时不会加载），中间件按 `global / api / auth / stream` 分层读取
（越具体越优先），限流键带作用域，各层计数互不干扰。

**配置里出现的键必须是中间件真正读取的键**，否则就是「写了不生效」的死配置——
企业配置就曾经整块失效过。

守卫：`tests/test_rate_limit.py`（含 `TestConfigIsConsumed`）。
该文件用 `@pytest.mark.real_rate_limit` 取回真实限流实现，
因为 `conftest.py` 默认把限流打桩放行。

### 6. 列表类界面：一条渲染路径 + 四态

**一个功能只能有一条渲染路径。** 页面 init 里另写一份「差不多的渲染」，
迟早与主路径分叉。知识库就栽在这里：接口从「纯数组」改成
`{items,total,limit,offset,has_more}` 后，init 那份漏改，
`unwrap(...)` 拿到对象而代码写 `docs.length`（恒 `undefined` → 恒假），
于是**首屏永远显示「数据库暂无文档记录」**，哪怕库里有 205 篇。
修法是**合并**到一条路径，不是两处各修一遍。

列表类界面至少四态：**加载中 / 已加载 / 加载失败（带原因 + 重试）/ 空**。
只有两态时，失败必然落进空态分支，界面就会说「暂无数据」——
**这比静默失败更糟，它给出了一个错误的事实。**

另外三条：

- **总数取后端 `total`，不取本地缓存长度**（超单页上限时会静默偏小）；
  被截断时如实说「共 620 篇 · 仅加载最新的 500 篇」。
- **状态要存进数据，不能只存在 DOM 里。** 渲染会重建 DOM，
  勾选 / 展开这类状态必须独立存储，并在渲染时回填。
- **后台轮询失败不能擦掉已有好数据**，只留一条日志。

**聚合统计也必须是全量，且要说清范围。** 运行追踪页曾拿首屏 50 条当全量算
「运行次数 / 成功率 / 平均耗时」，而同一屏的分页器写着「已显示 50 / 320」——
同一页给出两个不同的运行次数。统计要么由服务端聚合，要么在标签上写明「本页」；
并且**筛选条件要同时作用于列表与统计**，否则两者描述的是两个不同的集合。

**「算不出来」和「算出来是 0」是两件事。** 统计接口失败时返回 `available: False`，
界面说「统计暂不可用」，而不是显示一排 0。
同理，「未收录价目」不能显示成 `$0.00000`（那是「免费」，不是「不知道」）——
**未知字段要 fail-closed**：只有明确知道才报数字。

**列表失败时，同一屏上的派生区域必须一起进入失败态。** 只改列表会让统计卡
留着上一次的数字，用户会把它当事实读走。

守卫：`TestKbDocumentListContract` / `TestKbDocumentListInBrowser` /
`TestKbSelectionSurvivesRerender` / `TestFiltersAndGlobalStats`。

### 6.1 与数据一一对应的 DOM，和「失败不许伪装成功」

**DOM 与数据必须严格一一对应。** 对话页用 `hist` 存上下文、用 DOM 渲染，
「编辑重发 / 重新生成 / 导出 / 复制」全按 `hist` 下标操作 DOM。
一旦两者错位，出错就是静默的：导出少一段、重发时上下文缺一句。

两条硬规则：

- **非数据节点不要混进数据节点的选择器里。** 「出错了」气泡也是 `.msg`
  却不在 `hist` 里；用 `querySelectorAll('.msg')[idx]` 按位置取，
  会让它之后的所有消息整体错位。改用 `data-hidx` 属性定位。
- **一条消息只入栈一次。** 停止生成时曾出现 `catch` 与 `finally` 各 push 一次，
  `hist` 里出现两条一模一样的 assistant。

**失败不许伪装成成功。** 「新建会话失败」曾提示「已开启新对话」，
用户以为历史留住了，实际后续消息一条都存不下去。
失败要如实报错，并且**不要顺手改动用户正在看的内容**——
操作失败还清空当前对话，是雪上加霜。

**「看起来对」和「真的对」之间隔着一次刷新。** 对话页的界面从头到尾都是对的
（两条消息完整、`hist` 完整），但服务端一条都没存。
所以前端验收要包含一次「操作 → 刷新 → 数据仍在」。

守卫：`TestChatHistoryIntegrity` / `TestChatBehaviorInBrowser`。

### 7. 守卫测试必须做变异检验

**守卫若对旧代码也全绿，就等于没守住任何东西。**
新增守卫后，把修复退回旧写法跑一遍，确认它**真的会失败**。

`scripts/check_guards_mutation.py` 就是干这个的：逐条应用变异 → 跑指定用例 → 还原 → 出表。
每轮迭代把当轮的修复点补进 `MUTATIONS` 即可。第 9 轮 10/10、第 10 轮 17/17、
第 11 轮 27/27、第 12 轮 38/38、第 13 轮 53/53、第 14 轮 75/75 全部被抓住。

> 变异检验**本身也能发现你自己的疏漏**。第 10 轮 M11（「从库还原时按现在重算耗时」）
> 第一次跑就红了——因为我把修复只加在 `list()` 里，
> 单条读取走的 `_record_from_row()` 漏了。守卫比人可靠。

同时：守卫要断言**意图**，不要绑定**具体写法**。
`test_content_records_batch_and_copy` 曾断言 `if(!confirm(`，
原生 `confirm` 迁移到 `confirmAsync` 后它直接失效——
应断言「有二次确认，且确认先于删除」。

另外三条踩过的坑：

- **断言「某段代码不存在」时要先去掉注释**（`_code_only()`）。
  修 bug 时习惯在注释里写「原来这里是 xxx」，`assert "xxx" not in src` 就会被自己的注释误伤。
  第 12 轮又踩了一次（新写的用例没复用这个辅助），所以**新文件里的守卫也要用它**。
  更稳的做法是用 AST 看结构——第 9 轮那条「不许自己跳过」的守卫用正则时，
  被**文档字符串里举的反例**当场误伤。
- **守卫不许自己把自己跳过**。`if resp.status_code != 200: return` 这种写法
  在无模型的环境里一条断言都不执行，却永远是绿的。要跳过就明写 `pytest.skip(...)`。

### 8. 测试不许真的打外部服务

测试必须**确定、离线、快**。项目默认会从 `.env` 解析出一个**真实的内网模型网关**，
一旦哪个用例真的去调它，代价是**每次 60 秒**（网关自己超时后才返回 504）：

```
247.43s call  tests/test_api.py::TestRunPagination::test_offset_no_overlap
```

`tests/conftest.py` 因此装了一道**离线闸门**：拦住指向外部主机的 `httpx` 异步请求，
把它变成**立刻失败的明确错误**（含修复指引），而不是静默等一分钟。

需要模型的用例请**注入脚本模型**：

```python
@pytest.mark.usefixtures("scripted_runtime")   # tests/test_api.py 里已备好
class TestSomething:
    ...
```

确实需要真实网络的，声明 `@pytest.mark.real_model`。

> 注意：这道闸门与「限流打桩」性质不同。限流是**我们自己的**代码，
> 打桩等于让被测对象消失（曾因此把「单用户浏览 41 页就 429」挡了一整轮）；
> 模型网关是**外部依赖**，它可用与否本来就不该决定测试结果。
> 所以 `TestOfflineGuard` 专门守住这道闸门本身没失效。

### 9. 调用上游（模型 / 向量服务）：错误必须人话化

**不许把上游响应体原样拼进给用户看的消息里。**

实测内网模型网关超时返回的是 nginx 的 HTML 错误页，于是用户看到的是
`模型返回 504：<html>…<center>nginx/1.25.2</center>…` —— 一坨 HTML。

统一走 `app/core/upstream.py`：

```python
from ..core import describe_exception, model_timeout, upstream_failure

try:
    async with httpx.AsyncClient(timeout=model_timeout(180.0)) as client:
        resp = await client.post(endpoint, json=body, headers=headers)
except Exception as exc:
    raise ExceptionFactory.business(describe_exception(exc))

if resp.status_code != 200:
    raise ExceptionFactory.business(upstream_failure(resp.status_code, resp.text, url=endpoint))
```

两条硬要求：

- **超时必须分阶段**。标量超时（`timeout=180.0`）会被 httpx 同时用于
  connect / read / write / pool，于是「地址写错、服务没起」也要等 180 秒才报错。
  用 `model_timeout(read, connect=10)`。
- **原始响应体只进日志**。返回值会被放进响应的 `message` / `detail`，那里是给用户看的。

### 10. 前端：后端有**两种**错误形状，都要读

| 来源 | 形状 |
|------|------|
| 领域异常 `ExceptionFactory.*` | `{status, code, message}` |
| `HTTPException` | `{detail}` |

通用请求助手曾只读 `detail`，于是领域异常的真实原因被丢掉、退化成 `statusText`
——服务端明明写了「模型服务网关等待模型响应超时（HTTP 504）」，用户看到的是
「Bad Request」。新增请求处理点时两种都要读。

### 10.1 「读不出来」不等于「不存在」

把不同的失败原因**压成同一个返回值**，是「错误事实」的另一个高发来源。

`RunRegistry._load_from_db` 曾经这样写：

```python
        except Exception as exc:
            logger.warning(f"读取历史运行记录失败: {exc}")
            return None          # ← 「读坏了」和「不存在」混成一种
```

接口把 `None` 一律翻译成 404「运行不存在」。于是**一次解析失败，
就变成一句「记录不存在」**——用户会以为记录被删了，去别处找。

真实触发条件并不罕见：`events_json` 是**上一个版本写下的 JSON blob**，
而事件模型的字段随时可能增加（`run_id` 就是后加的）。一次升级就可能让历史记录读不出来。

两条规则：

1. **返回 `None` 只表示「确实不存在」**；读不出来要抛专门的异常
   （`RunRecordUnreadable`），由接口映射成 500 + 说明原因。
2. **反序列化持久化的 JSON 要逐字段容错**，不要 `Model(**payload)` 硬塞。
   缺字段就回落到默认值，坏元素跳过并留 warning（降级必须留痕），
   而不是让整条记录消失。

守卫：`TestUnreadableIsNotMissing`。

### 10.2 清单类接口必须取自真实来源，读不出来不许编

凡是「给用户一份可选清单」的接口（可挂载的工具、可选的模型、可用的技能、
可选的协作模式……），**清单里的每一项都必须是下游真的认得的东西**。
写死的清单与真实注册表一定会分叉。

第 11 轮就是典型：`/api/agents/meta` 的「可挂载工具」是一份写死的 6 个名字，
其中 **4 个在真实注册表里根本不存在**（`knowledge_search` / `summarize` /
`translate` / `current_time`），同时 5 个真工具界面上选不到。
用户勾了等于没勾——运行时 `ToolRegistry.get_tool(name)` 返回 `None`，
**静默跳过、一条日志都没有**。

两条规则：

1. **清单从真实来源读**，不要写死。读的路径写错了（导错模块、
   调不存在的方法）会**每一次都走回退**，而回退恰好是那份假清单——
   所以这种错最难发现：日志有 warning，但界面看着「挺正常」。
2. **读不出来时返回空清单 + 原因**，不要编一份看起来合理的清单。
   接口加一个 `xxx_error` 字段，界面据此显示「读取失败：… 重试」。
   编出来的清单比空清单危险得多——空清单用户会去查，假清单用户会照用。

配套的第三条：**下游取不到配置项时必须留痕**。按名取不到就跳过、
不留任何日志，会让用户看到「功能不生效」而真相是「配置项不存在」，
两者排查方向完全不同。

守卫：`tests/test_agent_tools.py` 的 `TestToolCatalogIsReal`，
其中 `test_meta_tools_are_all_loadable` 是端到端那条——
把接口给出的**每一个**名字都塞进运行时，确认全部真的挂得上。

> 附带查出的另一类问题：**有能力、没入口**。自定义工具能建、能测、
> 能在「工具市场」看到，却挂不到智能体上；而 `load_custom_tools()`
> 这个现成的加载函数**一个调用方都没有**（死代码）。
> 走查时不妨对每个能力问一句：**用户从哪儿用它？**

### 10.3 度量工具自己也要验：取不到目标就报错，别换一个东西来量

**先量再猜**是本项目的习惯，但「量」本身也会错。第 11 轮就栽在这里：

```python
text = page.evaluate("() => (document.querySelector('#view') || document.body).innerText || ''")
```

全站根本没有 `#view`（正文容器是 `#content`），于是每次查询都返回 `null`，
`||` 让它静默换成 `document.body`。body 里混着导航与会话侧栏，
长度随当前页残留的侧栏漂移——报出来的 `chars=314` 全是噪声，
却让人以为「智能体页没渲染」，为此查了小半天。

**判据**：度量脚本里凡是 `querySelector(...) || 兜底` 的写法都要警惕。
选择器取不到就**报错**，不要换一个东西来量；报告里留一段真实正文
（`head`），让人能一眼看出到底渲染了什么。

> 这是「降级不许伪装成成功」在**工具**上的同一条规则。
> 「测试超时」不等于「环境抖动」，同构的一句是
> **「度量值可疑」不等于「被测对象有问题」——先质疑尺子。**

另有一条同类的坑：**脚本必须等应用启动完成再动手**。
`pages` 里的页面注册在 `bootOnce()` 之前，而 boot 末尾会 `showPage('chat')`；
只等 `pages` 存在就 `showPage('agents')`，会被 boot 顶掉，
脚本量到的是**另一个页面**。判据用 DOM：`.page.active` 出现才算就绪。

再补一条**验收脚本自己的坑**：**断言之前先断言前提**。
第 12 轮写了两条对旧代码也会通过的断言，等于没断言：

| 断言 | 为什么假通过 | 改法 |
|------|--------------|------|
| 「加载失败时分页条为空」 | 数据只有 7 条、一页 40 条，分页条本来就返回空串 | 先 `pagerReset(...,2)` 把分页逼出来，**先断言它渲染了**，再验失败态 |
| 「停止后已生成的内容没被清掉」 | 模型先「想」几秒才吐第一个字，量到的是 `0 → 0` | 等 `#ctResult` 真的有内容再停；万一流已跑完就重来一次 |

判据：**任何「X 应该是空的 / 不变的」断言，都要先证明 X 本来有内容。**

### 10.4 同一个语义只允许一个来源

第 12 轮在内容生成页查出一类此前没登记过的缺陷：**同一个概念有两个来源，
两边都不检查对方，拼出来的东西自相矛盾。**

「语气」既有模板正文里的 `{{语气}}`，又有页面底部的全局下拉
（接口会把它作为「补充要求」追加）。实际发出去的提示词是：

```
语气要求：活泼幽默
篇幅要求：简短（100 字内）
...
补充要求：语气：专业严谨；篇幅：详细（600 字以上）。
```

**静态断言只看得见「页面上有两个控件」，接口测试只看得见「请求被正常接受」，
两边都绿。** 只有把渲染后的产物打出来逐字读，才看得见这句话。

修法是两层，缺一不可：

1. **产物生成侧去重**（根本）：`_build_user_prompt` 按「变量名」与
   「正文里的占位符」双重判断，正文已经管过的不再追加。这一层保证
   **不管调用方怎么传，产物都不会自相矛盾**；
2. **界面控件改语义，而不是删掉**：模板声明了「语气」时，底部下拉从
   「软参数」变成「该变量的预设选择器」（选一个即填入同名表单），
   首项文案与 tooltip 同步改口；生成时只有未声明才把软参数放进请求体。

两条配套要求：

- **去重要双向验证**。只验「声明过的不重复」会把功能修没——
  如果去重写成「永远不追加」，未声明的模板会静默失去该控制项，
  **而没有任何用例会失败**。守卫必须同时覆盖两个方向。
- **不许留下「写了不生效」的控件**。把下拉改成预设选择器而不是直接忽略它，
  就是为了避免「配置里出现的键必须是代码真正读取的键」这条被反过来违反。

**排查判据**：同一个概念是否**既在模板/配置正文里、又有一个全局控件在管它**？
候选位置：PPT 模板的 `style` 参数与页面上的风格下拉、工作流节点的 `fields`
与属性面板里的同名字段、提示词 IDE 的 `variables` 与调试表单。

### 11. 代码检查

```bash
# CI 实际执行的两项
black --check app tests
isort --check-only app tests

# 本地可选：仓库里有 [tool.mypy] 三行配置（pyproject.toml:127），但 mypy 既不在
# requirements.lock 也不在 CI；flake8 只在 requirements.txt 里声明，lock 里没有、
# 也没有任何配置。所以这两项**当前跑不起来**，别在文档或 CI 里声称它们在检查。
black app tests
isort app tests
```

新增文件、测试或页面时必须同时回填三张登记表：`check_guards_mutation.py` 的
`TEST_FILES`、`check_scanner_file_coverage.py` 的 `EXPECTED`、横向验收脚本清单；
改动被锚定的代码时，同一轮重指变异锚点并运行 `--check-anchors`。

本仓库最容易复发的一族缺陷是「**声明了但链路不消费**」（请求字段收了不读、枚举声明了无分支、
模块写好了没人 import）。第 114 轮为此加了三把横向尺子，改动这三类代码时它们会直接判负：
`check_request_field_consumption.py`、`check_enum_branch_coverage.py`、`check_unwired_modules.py`。
配套规矩：**做不到的取值从声明里删掉**，不要留空选项；确实要保留的未接线模块必须进尺子的登记表
并写理由，而登记表里的条目一旦不再命中（接线或删除），尺子判「清单腐烂」，必须同轮撤条。

## 项目结构

```text
AIHub/
├── app/                    # 应用代码
│   ├── api/                # API 路由
│   ├── core/               # 配置、数据库、鉴权、缓存、模型配置
│   ├── agents/             # 既有智能体与 runner
│   ├── runtime/            # 智能体运行时（策略 / 预算 / 事件 / 检查点）
│   ├── rag/                # 知识库切分、索引、检索策略
│   ├── workflows/          # 工作流引擎（历史 app/workflow/ 仅剩空包）
│   ├── models/             # SQLAlchemy 模型
│   └── main.py             # FastAPI 入口
├── templates/index.html    # 原生单文件 SPA
├── tests/                  # 测试代码
├── scripts/                # 守卫、四道门与运维脚本
├── docs/                   # 内部文档（除 README 外不随仓库分发）
├── config.yaml             # 唯一运行时配置；不是 config/config.yaml
├── data/aihub.db           # SQLite
├── knowledge_base/         # 原始文档与上传
└── vectorstore/            # Chroma 持久化目录
```

## 代码规范

### 1. 命名规范

- **变量和函数**: 小写字母 + 下划线 (snake_case)
- **类**: 大驼峰 (CamelCase)
- **常量**: 大写字母 + 下划线 (UPPER_SNAKE_CASE)
- **模块**: 小写字母 + 下划线

### 2. 前端：危险操作一律用 `confirmAsync`

原生 `confirm()` 的样式、按钮文案、键盘行为都无法控制，与项目其余弹窗也不一致，
且它**阻塞主线程**。项目已把 28 处原生 `confirm()` 全部收敛为：

```js
if (!await confirmAsync('删除文档', '确定删除？此操作不可撤销。', '删除')) return;
//                      标题          正文（支持 \n 换行）      按钮文案  （默认 danger）
```

Promise 版，关闭弹窗 / 按 Esc 都 resolve `false`。
**新增危险操作一律用它，不得再用原生 `confirm`**（有守卫测试钉住）。

### 3. 文档字符串

```python
def function_name(param1: str, param2: int) -> bool:
    """函数简短描述。

    详细描述（如果需要）。

    Args:
        param1: 参数1描述
        param2: 参数2描述

    Returns:
        返回值描述

    Raises:
        ValueError: 异常描述
    """
    pass
```

### 4. 类型注解

```python
from typing import List, Dict, Optional

def process_data(data: List[Dict[str, Any]]) -> Optional[str]:
    """处理数据。"""
    pass
```

## 提交信息规范

本仓库当前使用**中文单行**提交信息：`第 N 轮：主题——要点（编号）`。
贡献者按这个风格即可；下面 conventional 格式只是 PR 描述参考，不强制。

### 格式

```
类型(范围): 描述

详细说明（可选）

相关 Issue（可选）
```

### 类型

- **feat**: 新功能
- **fix**: 修复 bug
- **docs**: 文档更新
- **style**: 代码格式调整
- **refactor**: 代码重构
- **test**: 测试相关
- **chore**: 构建/工具相关

### 示例

```
feat(agent): 添加规划 Agent

- 实现任务分解功能
- 支持计划生成和执行
- 添加单元测试

Closes #123
```

## 行为准则

### 我们的承诺

- 使用友好和包容的语言
- 尊重不同的观点和经验
- 优雅地接受建设性批评
- 关注对社区最有利的事情
- 对其他社区成员表示同情

### 我们的行为标准

- 使用性别歧视或种族歧视的语言
- 发表人身攻击或政治攻击
- 公开或私下骚扰
- 未经许可发布他人的私人信息


## 联系方式

- GitHub Issues: [项目 Issues](https://github.com/you5948888-dev/AIHub/issues)

本项目当前是个人维护的单机项目，没有独立的邮箱或 Discord 社区；遇到问题请直接提 Issue。

感谢您的贡献！🎉
