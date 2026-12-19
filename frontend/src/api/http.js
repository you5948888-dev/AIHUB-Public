import axios from 'axios'

/**
 * 统一走现有 FastAPI 的 /api 前缀（开发期由 vite 代理到 127.0.0.1:8013）。
 * Token 沿用老前端的 localStorage 键 `af-token`，两边共用一套登录态。
 */
const http = axios.create({ baseURL: '/api', timeout: 30000 })

http.interceptors.request.use((cfg) => {
  const t = localStorage.getItem('af-token')
  if (t) cfg.headers.Authorization = `Bearer ${t}`
  return cfg
})

export default http

/** 智能问答：会话列表（对应参考站无左侧会话栏，这里只保留数据能力） */
export const chatApi = {
  listConversations: () => http.get('/chat/conversations'),
  createConversation: (payload) => http.post('/chat/conversations', payload),
  send: (payload) => http.post('/chat/ask', payload),
}

/** 知识库：列表 / 创建（现有 FastAPI 的 /api/knowledge-base） */
export const kbApi = {
  listBases: () => http.get('/knowledge-base/bases'),
  createBase: (payload) => http.post('/knowledge-base/bases', payload),
}

/** 文件分析：文件列表（我的素材 / 文件列表两页共用，实测返回 {items,total,...}） */
export const fileApi = {
  list: (params = {}) => http.get('/analysis/files', { params }),
  businesses: () => http.get('/analysis/businesses'),
}

/** 内容生成：生成记录（我的报告）/ 模板库（文本模板） */
export const contentApi = {
  records: () => http.get('/content/records'),
  templates: () => http.get('/content/templates'),
  /** 记录详情：带 output（正文） */
  detail: (id) => http.get(`/content/records/${id}`),
  /** 保存正文：PUT {content}，字数由后端同步 */
  save: (id, content) => http.put(`/content/records/${id}`, { content }),
  /** 同步进知识库：POST {kb_id?} → {document, tasks, mode, title} */
  syncKb: (id, payload = {}) => http.post(`/content/records/${id}/sync-kb`, payload, { timeout: 120000 }),
  /** 删除生成记录：DELETE /content/records/{id} */
  remove: (id) => http.delete(`/content/records/${id}`),
  /** 新建自定义模板：POST {name, category?, description?, prompt} */
  createTemplate: (payload) => http.post('/content/templates', payload),
}

/** 问题反馈（产品问题，非回答打分）：POST /feedbacks/issues {name, content} */
export const feedbackApi = {
  submitIssue: (payload) => http.post('/feedbacks/issues', payload),
}

/** 智能体：列表（实测 {items, counts}）/ 详情 / 试跑 */
export const agentApi = {
  list: () => http.get('/agents'),
  detail: (id) => http.get(`/agents/${id}`),
  /** 试跑实测：POST {query} → {status, answer, sources, steps}；要调模型，超时给足 */
  run: (id, payload) => http.post(`/agents/${id}/run`, payload, { timeout: 180000 }),
  /** 新建：POST {name, description?, agent_type, model?, system_prompt?} */
  create: (payload) => http.post('/agents', payload),
  /** 全量更新实测：PUT 需要整份配置（tools / members / kb 等没传就会被清空） */
  update: (id, payload) => http.put(`/agents/${id}`, payload),
}

/** 训练模型（模型管理页）/ 标签分类（业务管理页） */
export const modelApi = {
  list: () => http.get('/training-models'),
  /** 模型设置页：供应商/模型清单（实测 6 条，字段 name/kind_name/provider_name/enabled） */
  providers: () => http.get('/models/providers'),
  /** 类型 / 提供商候选（实测 {data:{kinds:[{key,name,desc}], providers:[{key,name}]}}） */
  kinds: () => http.get('/models/kinds'),
  createProvider: (payload) => http.post('/models/providers', payload),
  /** 全量更新：api_key 留空表示保持原值（后端行为），其余字段按传值覆盖 */
  updateProvider: (id, payload) => http.put(`/models/providers/${id}`, payload),
  removeProvider: (id) => http.delete(`/models/providers/${id}`),
  /** 设为该类型的默认项（模型卡右上那枚「设为默认」） */
  activateProvider: (id) => http.post(`/models/providers/${id}/activate`),
}
/**
 * 标签 / 标签分类（业务管理页）：两边都是全套 CRUD。
 * 分类字段：{name, description, color, sort_order}；标签字段：{name, category_id, color}
 * —— 参考站表里的「是否启用」后端没有这一列；「备注」只有分类有（description），标签没有。
 */
export const tagApi = {
  categories: () => http.get('/analysis/tag-categories'),
  createCategory: (payload) => http.post('/analysis/tag-categories', payload),
  updateCategory: (id, payload) => http.put(`/analysis/tag-categories/${id}`, payload),
  removeCategory: (id) => http.delete(`/analysis/tag-categories/${id}`),
  tags: (params = {}) => http.get('/analysis/tags', { params }),
  createTag: (payload) => http.post('/analysis/tags', payload),
  updateTag: (id, payload) => http.put(`/analysis/tags/${id}`, payload),
  removeTag: (id) => http.delete(`/analysis/tags/${id}`),
}

/** 数据集 / 样本（问答对页的数据源：qa 类数据集 + 其样本） */
export const datasetApi = {
  /** 列表实测：{data:{items:[{id,name,kind,kind_name,status,version,sample_count,...}], total}} */
  list: (params = {}) => http.get('/datasets', { params }),
  /** 样本实测：{data:{items:[{id,input,output,tags,created_at,source_type_text,source_ref,
   * status,status_text,answer_updated_at}], total}} —— 没有「问题更新时间」字段，只有 created_at */
  samples: (id, params = {}) => http.get(`/datasets/${id}/samples`, { params }),
  /** 生成答案实测：POST {sample_ids:[int]} → {ok, failed, errors[], total}；逐条调模型，超时给足 */
  generateAnswers: (payload) => http.post('/datasets/answers/generate', payload, { timeout: 180000 }),
  /** 创建数据集：POST {name, kind, description} */
  create: (payload) => http.post('/datasets', payload),
  /** 导入样本：POST {samples:[{input, output, tags,…}]} */
  addSamples: (id, samples) => http.post(`/datasets/${id}/samples`, { samples }),
  /** 编辑单条样本：PUT {input?, output?, tags?, status?} —— 只传要改的字段 */
  updateSample: (id, sampleId, payload) => http.put(`/datasets/${id}/samples/${sampleId}`, payload),
  /** 改数据集本身（名称/描述）：PUT /datasets/{id} */
  update: (id, payload) => http.put(`/datasets/${id}`, payload),
  /** 删数据集：DELETE /datasets/{id}（连同其样本） */
  remove: (id) => http.delete(`/datasets/${id}`),
}

/** PPT：模板列表（模板列表页用的是内置模板，实测 7 条）+ 生成演示文稿 */
export const pptApi = {
  /** 实测 {data:{items:[{key,name,category,description,theme,is_builtin}], total, categories}} */
  templates: () => http.get('/ppt/templates'),
  /** 配色主题清单（实测数组 [{key,name}]） */
  themes: () => http.get('/ppt/themes'),
  /** 创建自定义模板：POST {name, category, description, theme, style} */
  createTemplate: (payload) => http.post('/ppt/templates', payload),
  removeTemplate: (id) => http.delete(`/ppt/templates/${id}`),
  /** 实测：POST {topic} → 8.5s 返回 {id,title,slide_count,model,slides:[…]}；要调模型，超时给足 */
  generate: (payload) => http.post('/ppt/generate', payload, { timeout: 180000 }),
}

/**
 * 模型评测（模型评测页）：POST /model-eval/tasks {name,dataset_id,models,metrics?,sample_limit?}
 * → 后台跑，前端轮询 GET /model-eval/tasks/{id} 的 status/progress/result。
 * result 结构：{ 模型名: {accuracy, keyword_hit, latency(s), char_ratio, samples, failed} }
 */
export const evalApi = {
  tasks: (params = {}) => http.get('/model-eval/tasks', { params }),
  task: (id) => http.get(`/model-eval/tasks/${id}`),
  create: (payload) => http.post('/model-eval/tasks', payload),
}

/** 审计日志（登录日志页的数据源；实测返回数组，timestamp 是 unix 秒浮点） */
export const auditApi = {
  logs: () => http.get('/enterprise/audit/logs'),
}
