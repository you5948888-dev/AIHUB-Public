"""数据库模型模块。

统一导出所有 ORM 模型，供服务层与 API 层使用：
    from app.models import User, Conversation, Message, Feedback, Document
"""

from .agent import AGGREGATE_MODES, COLLAB_MODES, Agent
from .agent_run import AgentRun
from .analysis import STATUS_TEXT as ANALYSIS_STATUS_TEXT
from .analysis import AnalysisFile, Business, Tag, TagCategory
from .api_key import ApiKey, generate_key, hash_key
from .audit_log import AuditLogRecord
from .content_record import ContentRecord
from .content_template import TEMPLATE_SOURCES, ContentTemplate
from .conversation import Conversation
from .custom_tool import TOOL_SOURCES, TOOL_TYPES, CustomTool
from .dataset import DATASET_KINDS, Dataset, DatasetSample
from .document import Document
from .ppt_material import (
    MATERIAL_EXTENSIONS,
    MAX_MATERIAL_BYTES,
    MAX_MATERIAL_CHARS,
    MAX_MATERIALS,
    PptMaterial,
)
from .training_model import TRAINING_STATUS_TEXT, TrainingModel
from .eval_task import EVAL_METRICS, EvalTask
from .experiment import Experiment, ExperimentRun
from .feedback import Feedback
from .ingest_task import ACTIVE_STATUSES, INGEST_STATUS_TEXT, TERMINAL_STATUSES, IngestTask
from .issue_feedback import IssueFeedback
from .kb_index_question import INDEX_QUESTION_SOURCES, KBIndexQuestion
from .kb_index_question_link import KBIndexQuestionLink
from .kb_tag_link import KBCTagLink
from .knowledge_base import DEFAULT_KB_ID, KnowledgeBase
from .message import Message
from .model_provider import MODEL_KINDS, MODEL_PROVIDERS, PROBE_STATUS, ModelProvider
from .ppt_template import (
    BUILTIN_TEMPLATES,
    SLIDE_LAYOUTS,
    PPTTemplate,
    builtin_templates,
    find_template,
)
from .presentation import PPT_THEMES, Presentation
from .prompt import Prompt, PromptVersion
from .user import User
from .workflow import Workflow
from .workflow_version import WorkflowVersion

__all__ = [
    "User",
    "Conversation",
    "Message",
    "Feedback",
    "IssueFeedback",
    "Document",
    "IngestTask",
    "ACTIVE_STATUSES",
    "TERMINAL_STATUSES",
    "INGEST_STATUS_TEXT",
    "ContentRecord",
    "CustomTool",
    "TOOL_TYPES",
    "TOOL_SOURCES",
    "ContentTemplate",
    "TEMPLATE_SOURCES",
    "Dataset",
    "DatasetSample",
    "DATASET_KINDS",
    "EvalTask",
    "EVAL_METRICS",
    "Experiment",
    "ExperimentRun",
    "ApiKey",
    "generate_key",
    "hash_key",
    "Presentation",
    "PPT_THEMES",
    "Workflow",
    "WorkflowVersion",
    "AgentRun",
    "Prompt",
    "PromptVersion",
    "INDEX_QUESTION_SOURCES",
    "KBIndexQuestion",
    "KBIndexQuestionLink",
    "KnowledgeBase",
    "DEFAULT_KB_ID",
    "Agent",
    "COLLAB_MODES",
    "AGGREGATE_MODES",
    "PPTTemplate",
    "SLIDE_LAYOUTS",
    "BUILTIN_TEMPLATES",
    "builtin_templates",
    "find_template",
    "ModelProvider",
    "MODEL_KINDS",
    "MODEL_PROVIDERS",
    "PROBE_STATUS",
    # 第 50 轮：文件分析
    "Business",
    "TagCategory",
    "Tag",
    "AnalysisFile",
    "ANALYSIS_STATUS_TEXT",
    # 第 121 轮 W25：审计日志落库
    "AuditLogRecord",
    # 第 216 轮：训练模型配置登记
    "TrainingModel",
    "TRAINING_STATUS_TEXT",
    # 第 248 轮：PPT 生成素材
    "PptMaterial",
    "MATERIAL_EXTENSIONS",
    "MAX_MATERIAL_CHARS",
    "MAX_MATERIAL_BYTES",
    "MAX_MATERIALS",
]
