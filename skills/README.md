# skills/ — 可插拔技能目录

放在这个目录里的 `.py` 文件会被自动扫描，其中的 `BaseSkill` 子类会注册成可用技能。

## 怎么加一个技能

1. 在本目录新建 `.py` 文件（文件名不要以 `_` 开头）
2. 继承 `BaseSkill`，实现 `execute`
3. 调用 `POST /api/skills/reload`，或重启服务

```python
from typing import Any, Dict
from app.skills import BaseSkill, SkillParameter

SKILL_CATEGORY = "utility"          # 可选，默认 custom

class MySkill(BaseSkill):
    name = "my_skill"               # 必填，唯一标识
    description = "这个技能做什么"
    parameters = [
        SkillParameter(name="text", type="string", description="输入文本", required=True),
    ]

    def execute(self, text: str, **kwargs) -> Dict[str, Any]:
        return {"result": text.upper()}
```

## 约定

| 项 | 说明 |
|---|---|
| `name` | 必填且唯一；重名时**跳过**（内置技能优先） |
| `description` | 显示在技能列表，也用于 Function Calling 定义 |
| `parameters` | 前端据此自动生成表单，无需改前端代码 |
| `SKILL_CATEGORY` | 模块级变量，决定分类 |
| `version` | 可选，默认 1.0.0 |

## 注意

- **加载即执行**：扫描时会 import 文件，等同于运行其顶层代码。
  所以只把信任的文件放进这个目录。
- **一个文件出错不影响其他**：加载失败会在 `POST /api/skills/reload` 的
  返回里逐条报告，不会拖垮整批。
- **依赖外部服务的技能**：未配置时应 `raise SkillNotConfiguredError(...)`，
  而不是返回空结果——空结果会被误读成「执行了但没结果」。

## 现有示例

- `example_datetime.py` — 日期时间查询与推算（无外部依赖，可直接用）
