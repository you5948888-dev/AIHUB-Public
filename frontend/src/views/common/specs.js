/**
 * 各页列表配置 —— 列名 / 按钮名 / 占位符逐条抄自参考站实测（r227 逐页取证），
 * 不是自己起的名。『操作』列由组件统一渲染，所以不写进 columns；
 * 首个空表头 "" 是勾选列，由 selection 控制。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  agentApi, auditApi, contentApi, datasetApi, feedbackApi, fileApi, kbApi, modelApi, pptApi, tagApi,
} from '../../api/http'
import {
  deleteFile, deleteMany, downloadFile, downloadMany, uploadFiles, uploadFromPicker,
} from '../../utils/fileOps'
import { browserOf, osOf } from '../../utils/ua'
import { askWithQuestion } from '../../stores/nav'

/** 字节数 → 人类可读（参考站「大小」列显示 KB/MB） */
function sizeText(n) {
  if (!n && n !== 0) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
const dash = (v) => (v === null || v === undefined || v === '' ? '—' : v)

/** ISO 时间 → 「2026-11-09 08:29」（参考站显示到分钟） */
function fmtDate(v) {
  if (!v) return '—'
  const s = String(v).replace('T', ' ')
  return s.length >= 16 ? s.slice(0, 16) : s
}

/**
 * 「文本模板 · 新增模板」的四级标题格式（参考站 E-02）：
 * 每级 标题格式 / 字体字号 / 首行缩进(字符) / 行间距(倍)，
 * 默认值照弹窗正文里的示例：一级 宋体 三号，二~四级 宋体 四号。
 */
const TEXT_FORMAT_LEVELS = [
  { key: 'h1', title: '一级标题格式', formats: ['第一章', '第二章', '第三章'], font: '宋体 三号' },
  { key: 'h2', title: '二级标题格式', formats: ['第一节', '第二节', '第三节'], font: '宋体 四号' },
  { key: 'h3', title: '三级标题格式', formats: ['一、', '二、', '三、'], font: '宋体 四号' },
  { key: 'h4', title: '四级标题格式', formats: ['（一）', '（二）', '（三）'], font: '宋体 四号' },
]

const TEXT_FORMAT_FIELDS = TEXT_FORMAT_LEVELS.flatMap((lv) => [
  { type: 'section', text: lv.title },
  { label: `${lv.key}·标题格式`, type: 'select', options: lv.formats },
  { label: `${lv.key}·字体字号`, type: 'text', placeholder: '如：宋体 三号' },
  { label: `${lv.key}·首行缩进`, type: 'text', placeholder: '字符' },
  { label: `${lv.key}·行间距`, type: 'text', placeholder: '倍' },
])

const TEXT_FORMAT_VALUES = Object.fromEntries(
  TEXT_FORMAT_LEVELS.flatMap((lv) => [
    [`${lv.key}·标题格式`, lv.formats[0]],
    [`${lv.key}·字体字号`, lv.font],
  ]),
)

/** 表单值 → format_spec：{h1:{format,font,size,indent,line}, …}（后端按自由 dict 存） */
function buildFormatSpec(v) {
  const spec = {}
  for (const lv of TEXT_FORMAT_LEVELS) {
    const [font, size] = String(v[`${lv.key}·字体字号`] || '').trim().split(/\s+/, 2)
    spec[lv.key] = {
      format: v[`${lv.key}·标题格式`] || '',
      font: font || '',
      size: size || '',
      indent: String(v[`${lv.key}·首行缩进`] || '').trim(),
      line: String(v[`${lv.key}·行间距`] || '').trim(),
    }
  }
  return spec
}

/**
 * 解析「数据导入」选中的 JSON 文件并导入成样本。
 * 参考站 E-05 写的是「语言模型数据集格式为 json」，没给字段名，这里兼容常见写法：
 *   [{input, output}] / [{question, answer}] / [{q, a}] / {samples:[…]}
 * 认不出就明确报错，不静默导入空样本。
 */
async function importSamplesJson(file, datasetId) {
  let raw
  try {
    raw = JSON.parse(await file.text())
  } catch {
    throw new Error(`「${file.name}」不是合法 JSON`)
  }
  const list = Array.isArray(raw) ? raw : (raw.samples || raw.data || [])
  if (!Array.isArray(list) || !list.length) {
    throw new Error('JSON 里没有样本数组（支持 [{input, output}] 或 {samples:[…]}）')
  }
  const samples = list
    .map((x) => ({
      input: String(x.input ?? x.question ?? x.q ?? '').trim(),
      output: String(x.output ?? x.answer ?? x.a ?? '').trim(),
    }))
    .filter((x) => x.input)
  if (!samples.length) throw new Error('样本里没有可用的「问题 / input」字段')
  await datasetApi.addSamples(datasetId, samples)
  return samples.length
}

/**
 * 参考站 E-05「创建数据集」：数据集名称(必填) / 数据集描述 / 数据导入(选 json) + 「开始导入」。
 * 先建数据集再导入样本：后端没有「带文件的建库」接口，两步走失败时也能说清卡在哪一步。
 */
function createDatasetDialog(kind) {
  return {
    title: '创建数据集',
    confirmText: '开始导入',
    fields: [
      { label: '数据集名称', type: 'text', required: true, placeholder: '请输入数据集名称' },
      { label: '数据集描述', type: 'textarea', rows: 3, placeholder: '请输入数据集描述' },
      {
        label: '数据导入',
        type: 'file',
        accept: '.json',
        placeholder: '支持 json：[{input, output}] 或 {samples:[…]}，可留空先建空库',
      },
    ],
    submit: async (v, ctx) => {
      const res = await datasetApi.create({
        name: String(v['数据集名称']).trim(),
        kind,
        description: String(v['数据集描述'] || '').trim() || null,
      })
      const ds = res?.data?.data || {}
      const file = (ctx?.files?.['数据导入'] || [])[0]
      if (!file) return `已创建数据集「${ds.name}」`
      const n = await importSamplesJson(file, ds.id)
      return `已创建「${ds.name}」并导入 ${n} 条样本`
    },
  }
}

export const TABLE_PAGES = {
  // 「我的素材」「文件列表」在参考站是同源数据（文件列表），这里直接接真实接口
  我的素材: {
    columns: [
      { label: '文件名', key: 'file_name' },
      { label: '上传日期', key: 'created_at', format: fmtDate },
      { label: '大小', key: 'file_size', format: sizeText },
      { label: '状态', key: 'status_text', format: dash },
    ],
    actions: ['上传文件'],
    searchButtons: [],
    rowActions: ['下载', '删除'],
    fetcher: () => fileApi.list({ limit: 200 }),
    // 上传 / 下载 / 删除都走后端真实接口（见 utils/fileOps.js）
    handlers: { 上传文件: () => uploadFromPicker() },
    rowHandlers: {
      下载: (row) => downloadFile(row.id, row.file_name),
      删除: (row) => deleteFile(row.id, row.file_name),
    },
  },
  // 生成记录接口实测：{data:{items:[{template_name, params:{topic}, created_at}]}}
  我的报告: {
    columns: [
      { label: '标题', key: 'title', format: dash },
      { label: '最近编辑', key: 'edited', format: fmtDate },
    ],
    actions: [],
    searchButtons: [],
    // R228 实测（05 号）：行内三枚 —— 同步知识库 88×24（primary）、编辑 40×24（primary）、
    // 删除 40×24（danger），都是文字按钮；分页 small、「10条/页」
    rowActions: ['同步知识库', '编辑', '删除'],
    fetcher: async () => {
      const res = await contentApi.records()
      const items = res?.data?.data?.items || []
      return items.map((r) => ({
        id: r.id,
        title: r.params?.topic || r.template_name,
        edited: r.created_at,
      }))
    },
    // 两个行内动作都吃现成接口：PUT /content/records/{id}（保存正文）、
    // POST /content/records/{id}/sync-kb（后端新补：把正文落成知识库文档并走入库队列）。
    dialogs: {
      编辑: (row) => ({
        title: `编辑「${row.title}」`,
        // 列表接口不带正文，打开弹窗前先拉一次详情
        before: async () => {
          const res = await contentApi.detail(row.id)
          return { 正文: res?.data?.data?.output || '' }
        },
        fields: [{ label: '正文', type: 'textarea' }],
        submit: async (v) => {
          await contentApi.save(row.id, String(v['正文'] || ''))
          return '已保存'
        },
      }),
      同步知识库: (row) => ({
        title: `同步「${row.title}」到知识库`,
        fields: [
          {
            label: '知识库',
            type: 'select',
            placeholder: '不选则进默认库',
            load: async () => {
              const res = await kbApi.listBases()
              return (res?.data?.data?.items || []).map((b) => ({ label: b.name, value: b.id }))
            },
          },
        ],
        submit: async (v) => {
          const res = await contentApi.syncKb(row.id, v['知识库'] ? { kb_id: v['知识库'] } : {})
          return res?.data?.message || '已同步到知识库'
        },
      }),
    },
    // 「删除」走 DELETE /content/records/{id}（后端有，前端之前没接）
    rowHandlers: {
      删除: async (row) => {
        try {
          await ElMessageBox.confirm(`确认删除报告「${row.title}」？`, '提示',
            { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
        } catch {
          return false
        }
        await contentApi.remove(row.id)
        ElMessage.success('已删除')
        return true
      },
    },
  },
  // 模板库接口实测：{data:{templates:[...], categories, tones, ...}}
  文本模板: {
    columns: [
      { label: '名称', key: 'name', format: dash },
      { label: '最近编辑', key: 'edited', format: fmtDate },
    ],
    actions: ['新建模版'],
    searchButtons: [],
    rowActions: ['查看'],
    // 列表里保留模板正文与分类，供「查看」直接展示（后端没有单模板详情接口）。
    // 接口把内置模板排前面、自定义排最后，分页 10 条的话新建的模板直接看不到，
    // 所以这里把自定义（source=custom）提到前面，内置之间保持原顺序。
    fetcher: async () => {
      const res = await contentApi.templates()
      const list = (res?.data?.data?.templates || []).slice()
      const custom = list.filter((r) => r.source === 'custom')
      const builtin = list.filter((r) => r.source !== 'custom')
      return [...custom, ...builtin].map((r) => ({
        id: r.id,
        name: r.name || r.title,
        edited: r.updated_at || r.created_at,
        category: r.category,
        description: r.description,
        prompt: r.prompt,
        variables: (r.variables || []).join('、'),
      }))
    },
    // 「新建模版」= POST /api/content/templates（name / category / description / prompt，见 TemplateRequest）
    dialogs: {
      查看: (row) => ({
        title: `查看「${row.name}」`,
        readonly: true,
        values: {
          名称: row.name,
          分类: row.category,
          说明: row.description,
          变量: row.variables,
          提示词: row.prompt,
        },
        fields: [
          { label: '名称', type: 'text' },
          { label: '分类', type: 'text' },
          { label: '说明', type: 'text' },
          { label: '变量', type: 'text' },
          { label: '提示词', type: 'textarea', rows: 8 },
        ],
        submit: async () => '',
      }),
      // 参考站 E-02「新增模板」：1240×773，正文按「一级/二级/三级/四级标题格式」分四块，
      // 每块都是 标题格式 / 字体字号 / 首行缩进(字符) / 行间距(倍)。
      // 格式按 format_spec 存（后端 content_templates.format_spec_json 就为这件事留的），
      // 名称 / 分类 / 说明 / 提示词仍是模板本身必填的东西（后端 TemplateRequest 要 prompt）。
      新建模版: {
        title: '新增模板',
        width: '760px',
        confirmText: '保存',
        fields: [
          { label: '模板名称', type: 'text', required: true, placeholder: '例如：公文通知' },
          {
            label: '分类',
            type: 'select',
            placeholder: '不选则归入未分类',
            load: async () => {
              const res = await contentApi.templates()
              return res?.data?.data?.categories || []
            },
          },
          { label: '说明', type: 'text', placeholder: '选填，一句话描述用途' },
          { label: '提示词', type: 'textarea', rows: 5, required: true, placeholder: '用 {{主题}} 这类占位符声明变量' },
          ...TEXT_FORMAT_FIELDS,
        ],
        values: TEXT_FORMAT_VALUES,
        submit: async (v) => {
          const res = await contentApi.createTemplate({
            name: String(v['模板名称']).trim(),
            category: v['分类'] || null,
            description: String(v['说明'] || '').trim() || null,
            prompt: String(v['提示词']),
            format_spec: buildFormatSpec(v),
          })
          return `已创建模板「${res?.data?.data?.name || v['模板名称']}」`
        },
      },
    },
  },
  // 智能体接口实测：{data:{items:[{name, description, agent_type}]}}
  智能体编排: {
    columns: [
      { label: '智能体名称', key: 'name', format: dash },
      { label: '智能体描述', key: 'description', format: dash },
      { label: '类型', key: 'type', format: dash },
    ],
    actions: ['导入应用', '创建应用'],
    searchPlaceholder: '输入名称搜索',
    searchButtons: ['查询'],
    rowActions: ['运行', '编排', '编辑', '更多操作'],
    fetcher: async () => {
      const res = await agentApi.list()
      const items = res?.data?.data?.items || []
      return items.map((r) => ({
        id: r.id,
        name: r.name,
        description: r.description,
        type: r.agent_type,
        enabled: r.enabled,
      }))
    },
    // 「运行」= 真的执行一次：POST /api/agents/{id}/run {query} → {status,answer,sources,steps}。
    // 答案可能很长，用弹窗（ElMessageBox）整段展示，不塞进 toast。
    dialogs: {
      // 参考站 E-03「创建应用」：应用名称(必填) / 应用描述 / 选择应用类型(聊天助手·工作流)
      创建应用: {
        title: '创建应用',
        confirmText: '创建',
        fields: [
          { label: '应用名称', type: 'text', required: true, placeholder: '请输入应用名称' },
          {
            label: '应用描述',
            type: 'textarea',
            rows: 4,
            placeholder: '描述该应用的应用场景及用途，如：AIHUB 小助手回答用户提出的 AIHUB 产品使用问题',
          },
          {
            label: '选择应用类型',
            type: 'radio',
            options: [
              { label: '聊天助手', value: 'single', desc: '适合新手创建小助手' },
              { label: '工作流', value: 'workflow', desc: '适合高级用户自定义小助手的工作流' },
            ],
          },
        ],
        values: { 选择应用类型: 'single' },
        submit: async (v) => {
          const res = await agentApi.create({
            name: String(v['应用名称']).trim(),
            description: String(v['应用描述'] || '').trim() || null,
            agent_type: v['选择应用类型'] || 'single',
          })
          return `已创建应用「${res?.data?.data?.name || v['应用名称']}」`
        },
      },
      运行: (row) => ({
        title: `运行「${row.name}」`,
        fields: [{ label: '问题', type: 'textarea', required: true, placeholder: '输入要问这个智能体的问题' }],
        submit: async (v) => {
          const res = await agentApi.run(row.id, { query: String(v['问题']).trim() })
          const d = res?.data?.data || {}
          if (d.status === 'error' || d.error) throw new Error(d.error || '运行失败')
          ElMessageBox.alert(d.answer || '（模型没有返回内容）', `「${row.name}」的回答`, {
            confirmButtonText: '关闭',
            customStyle: { maxWidth: '640px' },
          })
          const steps = (d.steps || []).length
          return `已运行（${steps} 步，${(d.sources || []).length} 个来源）`
        },
      }),
      // 「编辑」：PUT /api/agents/{id} 是**全量**更新，先把详情读出来，
      // 提交时把用户没在弹窗里改的配置（工具 / 成员 / 知识库 / 协作模式…）原样带回，
      // 否则一次「改个描述」就会把挂载项清空。
      编辑: (row) => {
        let detail = null
        return {
          title: `编辑「${row.name}」`,
          before: async () => {
            detail = (await agentApi.detail(row.id))?.data?.data || {}
            return {
              名称: detail.name,
              描述: detail.description,
              系统提示词: detail.system_prompt,
              模型: detail.model,
            }
          },
          fields: [
            { label: '名称', type: 'text', required: true },
            { label: '描述', type: 'text' },
            {
              label: '模型',
              type: 'select',
              placeholder: '不选则用全局默认模型',
              load: async () => {
                const res = await modelApi.providers()
                return (res?.data?.data?.items || [])
                  .filter((p) => p.kind === 'text' && p.model)
                  .map((p) => ({ label: `${p.name}（${p.model}）`, value: p.model }))
              },
            },
            { label: '系统提示词', type: 'textarea', rows: 6 },
          ],
          submit: async (v) => {
            const base = detail || {}
            const res = await agentApi.update(row.id, {
              name: String(v['名称']).trim(),
              description: v['描述'] || null,
              agent_type: base.agent_type || 'single',
              model: v['模型'] || null,
              system_prompt: v['系统提示词'] || null,
              prompt_id: base.prompt_id ?? null,
              prompt_version: base.prompt_version ?? null,
              temperature: base.temperature ?? 0.7,
              max_steps: base.max_steps ?? 6,
              tools: base.tools || [],
              skills: base.skills || [],
              knowledge_base_ids: base.knowledge_base_ids || [],
              members: base.members || [],
              collaboration_mode: base.collaboration_mode || 'sequential',
              aggregate_mode: base.aggregate_mode || 'summary',
              max_rounds: base.max_rounds ?? 3,
              enabled: !!base.enabled,
            })
            return `已保存「${res?.data?.data?.name || v['名称']}」`
          },
        }
      },
    },
  },
  // 业务管理不在这里：R282~R284 在参考站实测它是「分段切换（标签分类管理 / 标签管理）+ 两套表 +
  // 两个弹窗」，已改为独立页面 views/analysis/EventAnalyze.vue（BESPOKE 注册）。
  // 与「我的素材 / 文件列表」同源（/api/analysis/files）。后端没有「翻译进度 / 标签进度 /
  // 剩余时间」这三个字段 → 保持 —；「分析进度」用 status_text（待分析/已解析…）。
  文件管理: {
    columns: [
      { label: '任务名称', key: 'task_name', format: dash },
      { label: '文件名', key: 'file_name', format: dash },
      { label: '创建时间', key: 'created_at', format: fmtDate },
      { label: '翻译进度', key: 'translate', format: dash },
      { label: '分析进度', key: 'status_text', format: dash },
      { label: '标签进度', key: 'tag_progress', format: dash },
      { label: '解析详情', key: 'parsed_text', format: dash },
      { label: '来源', key: 'source_text', format: dash },
      { label: '剩余时间(单位：秒)', key: 'eta', format: dash },
    ],
    actions: ['上传文件', '批量删除'],
    searchPlaceholder: '请输入任务名称',
    searchButtons: ['查 询', '重置'],
    rowActions: ['详情'],
    handlers: {
      批量删除: (rows) => deleteMany(rows),
    },
    // 「详情」：列表接口已经把整行字段都返回了（任务名/状态/解析/分块/来源…），
    // 后端没有单独的单文件详情接口，所以这里直接只读展示这一行，不多发请求。
    // 「上传文件」按参考站 E-04：任务名称（占位「请输入任务名称」）+ 文件上传区，底部「取消 / 确认」。
    // 弹窗里还有「优先翻译」勾选，但后端上传接口没有对应参数，暂时不做（不造不存在的开关）。
    dialogs: {
      上传文件: {
        title: '上传文件',
        confirmText: '确认',
        fields: [
          { label: '任务名称', type: 'text', placeholder: '请输入任务名称' },
          {
            label: '文件',
            type: 'file',
            required: true,
            multiple: true,
            accept: '.docx,.pdf,.zip,.rar,.txt',
            placeholder: '支持格式：docx, pdf, zip, rar，每次最多 50 个',
          },
          {
            label: '业务',
            type: 'select',
            placeholder: '（不归业务）',
            load: async () => {
              const res = await fileApi.businesses()
              return (res?.data?.data?.items || []).map((b) => ({ label: b.name, value: b.id }))
            },
          },
          {
            label: '标签',
            type: 'multiselect',
            placeholder: '可多选',
            load: async () => {
              const res = await tagApi.tags()
              return (res?.data?.data?.items || []).map((t) => ({ label: t.name, value: t.id }))
            },
          },
        ],
        submit: async (v, ctx) => {
          const picked = ctx?.files?.['文件'] || []
          const d = await uploadFiles(picked, {
            taskName: String(v['任务名称'] || '').trim(),
            businessId: v['业务'],
            tagIds: v['标签'] || [],
          })
          const n = Array.isArray(d) ? d.length : (d?.items?.length ?? picked.length)
          const notes = (d?.items || []).filter((x) => x.parse_note)
          if (notes.length) ElMessage.warning(`${notes.length} 个文件没解析出文本：${notes[0].parse_note}`)
          return `已上传 ${n} 个文件`
        },
      },
      详情: (row) => ({
        title: `文件详情：${row.file_name}`,
        readonly: true,
        values: {
          任务名称: row.task_name,
          文件名称: row.file_name,
          文件类型: row.file_type,
          文件大小: sizeText(row.file_size),
          分析状态: row.status_text,
          解析状态: row.parse_status_text,
          分块数: row.chunk_count ? `${row.chunk_count}` : '',
          解析字数: row.parsed_chars ? `${row.parsed_chars}` : '',
          来源: row.source_text,
          创建时间: fmtDate(row.created_at),
        },
        fields: [
          { label: '任务名称', type: 'text' },
          { label: '文件名称', type: 'text' },
          { label: '文件类型', type: 'text' },
          { label: '文件大小', type: 'text' },
          { label: '分析状态', type: 'text' },
          { label: '解析状态', type: 'text' },
          { label: '分块数', type: 'text' },
          { label: '解析字数', type: 'text' },
          { label: '来源', type: 'text' },
          { label: '创建时间', type: 'text' },
        ],
        submit: async () => '',
      }),
    },
    fetcher: async () => {
      const res = await fileApi.list({ limit: 200 })
      return (res?.data?.data?.items || []).map((r) => ({
        ...r,
        parsed_text: r.parsed_chars ? `${r.parsed_chars} 字` : '',
      }))
    },
  },
  文件列表: {
    columns: [
      { label: '原文件名称', key: 'file_name' },
      // 后端目前没有「语种」字段 —— 显示 —，不编
      { label: '原文件语种', key: 'language', format: dash },
      { label: '中文标题', key: 'summary', format: dash },
      { label: '来源', key: 'source_text', format: dash },
      { label: '创建时间', key: 'created_at', format: fmtDate },
    ],
    actions: ['批量文件问答', '批量下载', '批量删除'],
    searchPlaceholder: '请输入文件名称',
    searchButtons: ['查询'],
    rowActions: ['下载'],
    fetcher: () => fileApi.list({ limit: 200 }),
    rowHandlers: { 下载: (row) => downloadFile(row.id, row.file_name) },
    handlers: {
      批量下载: (rows) => downloadMany(rows),
      批量删除: (rows) => deleteMany(rows),
      // 参考站 I-30：没勾选时提示「请先选择文件」。
      // 文件问答要靠知识库检索，所以未入库的文件要如实点名，不假装「已带上文件」；
      // 都已入库就带着问题跳进智能问答页（输入框预填）。
      批量文件问答: (rows) => {
        if (!rows?.length) {
          ElMessage.warning('请先选择文件')
          return false
        }
        const notIn = rows.filter((r) => !r.in_kb)
        if (notIn.length) {
          ElMessage.warning(
            `有 ${notIn.length} 个文件还没入知识库（如「${notIn[0].file_name}」），先入库再问答`,
          )
          return false
        }
        askWithQuestion('请基于我选中的这些文件回答问题：')
        return false
      },
    },
  },
  // 训练模型接口实测：/api/training-models → {items:[{name, task_id, status_text, method,
  // intro, base_model, dataset_name, updated_at, progress}]}。
  // 「GPU占用 / 预计剩余时长 / 训练耗时」后端没有对应字段 → 保持 —，不编。
  模型管理: {
    columns: [
      { label: '模型名称', key: 'name', format: dash },
      { label: '任务ID', key: 'task_id', format: dash },
      { label: '模型状态', key: 'status_text', format: dash },
      { label: 'GPU占用', key: 'gpu', format: dash },
      { label: '微调方法', key: 'method', format: dash },
      { label: '模型描述', key: 'intro', format: dash },
      { label: '基础模型', key: 'base_model', format: dash },
      { label: '训练数据集', key: 'dataset_name', format: dash },
      { label: '预计剩余时长', key: 'eta', format: dash },
      { label: '训练耗时', key: 'cost', format: dash },
      { label: '更新时间', key: 'updated_at', format: fmtDate },
      { label: '训练进度', key: 'progress_text', format: dash },
      { label: '克隆', key: 'clone', format: dash },
    ],
    actions: ['新建模型'],
    searchPlaceholder: '请输入模型名称',
    searchButtons: ['查 询'],
    rowActions: ['导出', '更多'],
    fetcher: async () => {
      const res = await modelApi.list()
      return (res?.data?.data?.items || []).map((r) => ({
        ...r,
        progress_text: r.progress === null || r.progress === undefined ? '' : `${r.progress}%`,
      }))
    },
  },
   // 数据源实测：后端没有「全局样本」路由，样本挂在数据集下（/api/datasets/{id}/samples）。
  // 所以先取 kind=qa 的数据集（2 个：售后问答对 18 条 / 产品问答标注集 90 条），再把各自样本摊平。
  // 样本字段实测：input / output / tags / created_at / source_type_text / source_ref /
  // status / status_text / answer_updated_at。后端**没有**「问题更新时间」，只有 created_at
  // （样本创建时间），所以「问题更新时间」用 created_at，「答案更新时间」用 answer_updated_at。
  问答对: {
    columns: [
      { label: '问题', key: 'input', format: dash },
      { label: '来源方式', key: 'source_type_text', format: dash },
      { label: '具体来源', key: 'source_ref', format: dash },
      { label: '答案', key: 'output', format: dash },
      { label: '状态', key: 'status_text', format: dash },
      { label: '问题更新时间', key: 'created_at', format: fmtDate },
      { label: '答案更新时间', key: 'answer_updated_at', format: fmtDate },
    ],
    actions: ['生成答案', '添加问答对', '创建数据集'],
    // R228 逐页实测（/ui/modely/qa）：
    //   一行里挤着 h3「问答对」(54×26) + 搜索框(200) + 「来源方式:」select(200)
    //   + 「具体来源:」input(200) + 「查询」72×32；右侧「生成答案」82 + 「添加问答对」96 + 「创建数据集」96
    //   表 1608×539 带勾选列，行尾有 ⋯ 下拉（24×24）；分页 small 在下方
    headInline: true,
    searchPlaceholder: '请输入问题、答案',
    searchWidth: 200,
    // 参考站 label 实测 60 宽，但「来源方式:」在 60 里会被挤成竖排 —— 给到 72 再加 nowrap
    filterLabelWidth: 72,
    filters: [
      // 候选不写死：从已加载行的 source_type_text 去重取（后端没有独立字典接口）
      { label: '来源方式:', key: 'source_type_text', type: 'select',
        placeholder: '请选择来源方式', optionsFrom: 'source_type_text' },
      { label: '具体来源:', key: 'source_ref', placeholder: '请输入具体来源' },
    ],
    searchButtons: ['查询'],
    rowActions: ['编辑'],
    fetcher: async () => {
      const res = await datasetApi.list({ kind: 'qa', limit: 100 })
      const sets = res?.data?.data?.items || []
      const lists = await Promise.all(
        sets.map((s) => datasetApi.samples(s.id, { limit: 500 })),
      )
      return lists.flatMap((r, i) =>
        (r?.data?.data?.items || []).map((x) => ({
          // id 用样本主键（全局唯一），「生成答案」的 sample_ids 就是这个值
          id: x.id,
          dataset_id: sets[i].id,
          input: x.input,
          source_type_text: x.source_type_text,
          source_ref: x.source_ref,
          output: x.output,
          status_text: x.status_text,
          created_at: x.created_at,
          answer_updated_at: x.answer_updated_at,
        })),
      )
    },

    dialogs: {
      // 参考站 E-06「生成答案」：AI 模型(必选) + 提示词(必填)，
      // 提示词里的 {data} 会被替换成问题内容（后端已支持）。
      // 没勾选问答对时按参考站口径先提示，不弹空窗。
      生成答案: (row, rows) => {
        if (!rows?.length) {
          ElMessage.warning('请先勾选问答对')
          return null
        }
        return {
          title: '生成答案',
          hint: '提示词中的 {data} 为问题内容的占位符，执行时替换为问题内容发送给 AI 模型。\n'
            + '生成效果依赖于所选模型和提示词，用户可自行调整至最佳效果。',
          confirmText: '确定',
          fields: [
            {
              label: 'AI 模型',
              type: 'select',
              required: true,
              placeholder: '请选择 AI 模型',
              load: async () => {
                const res = await modelApi.providers()
                return (res?.data?.data?.items || [])
                  .filter((p) => p.kind === 'text' && p.model)
                  .map((p) => ({ label: `${p.name}（${p.model}）`, value: p.model }))
              },
            },
            { label: '提示词', type: 'textarea', rows: 6, required: true, placeholder: '请输入提示词' },
          ],
          submit: async (v) => {
            const res = await datasetApi.generateAnswers({
              sample_ids: rows.map((r) => r.id),
              model: v['AI 模型'] || null,
              prompt: String(v['提示词'] || '').trim() || null,
            })
            const d = res?.data?.data || {}
            if (d.failed) {
              throw new Error(`成功 ${d.ok} 条 / 失败 ${d.failed} 条：${(d.errors || []).join('；')}`)
            }
            return `已为 ${d.ok} 条问答对生成答案`
          },
        }
      },
      创建数据集: createDatasetDialog('qa'),
      // 参考站 E-07：问题(必填，占位「请输入问题」) / 答案(占位「请输入答案」)，
      // 底部按钮是「取消 / 提交」。数据集那格是后端必需（本页是全量平铺，不绑定某个数据集）。
      添加问答对: {
        title: '添加问答对',
        confirmText: '提交',
        fields: [
          {
            label: '数据集',
            type: 'select',
            required: true,
            placeholder: '请选择数据集',
            load: async () => {
              const res = await datasetApi.list({ kind: 'qa', limit: 100 })
              return (res?.data?.data?.items || []).map((s) => ({ label: s.name, value: s.id }))
            },
          },
          { label: '问题', type: 'textarea', required: true, placeholder: '请输入问题' },
          { label: '答案', type: 'textarea', placeholder: '请输入答案' },
        ],
        submit: async (v) => {
          const res = await datasetApi.addSamples(v['数据集'], [
            { input: String(v['问题']).trim(), output: String(v['答案'] || '').trim() },
          ])
          const d = res?.data?.data || {}
          return `已添加 ${d.added ?? d.imported ?? 1} 条问答对`
        },
      },
      // 行内「编辑」：回填当前行的问题/答案，两格都提交（后端只写传了的字段）；
      // 状态由后端按「有没有答案」自动落，不让用户直接改状态。
      编辑: (row) => ({
        title: '编辑问答对',
        values: { 问题: row.input, 答案: row.output },
        fields: [
          { label: '问题', type: 'textarea', required: true, placeholder: '请输入问题' },
          { label: '答案', type: 'textarea', placeholder: '留空表示还没有答案' },
        ],
        submit: async (v) => {
          await datasetApi.updateSample(row.dataset_id, row.id, {
            input: String(v['问题']).trim(),
            output: String(v['答案'] || '').trim(),
          })
          return '已保存'
        },
      }),
    },
  },
  // 模型设置不在这里：R277 在参考站实测它是「左栏供应商折叠 + 右侧模型卡网格」，
  // 与列表页不是一套结构，已改为独立页面 views/system/ModelSetup.vue（BESPOKE 注册）。
  // 数据源：/api/enterprise/audit/logs（实测返回数组，字段 id/action/timestamp/ip_address/
  // details.username）。只取 action 以 user.login 开头的事件 —— 这页叫「登录日志」。
  // 后端没有「所属部门 / 操作系统 / 浏览器」字段 → 保持 —，不编。
  // R287 单次实测（参考站 /ui/system/logininfo）：
  //   表头 访问编号232 | 用户名称228 | 地址228 | 所属部门228 | 操作系统228 | 浏览器228 | 访问时间228
  //   首行 admin / 127.0.0.1 / 未分配 / Windows / Edge / 2026-11-10 14:19:55
  //     → 访问编号是**完整 UUID**（不是截断串）；部门空值显示「未分配」；时间带秒
  //   筛选区：登录地址(label 68 + 输入 200) + 用户名称(同) + 搜索(84×32) / 重置(84×32)
  //   分页：共 N 条　10条/页　1 2 3 4 5 6 102　前往 页
  登录日志: {
    // 参考站这页没有卡片标题（.role-page 直接就是筛选行 @(280,95)），故标题留空
    title: '',
    columns: [
      { label: '访问编号', key: 'code', format: dash },
      { label: '用户名称', key: 'user_name', format: dash },
      { label: '地址', key: 'ip', format: dash },
      { label: '所属部门', key: 'dept', format: dash },
      { label: '操作系统', key: 'os', format: dash },
      { label: '浏览器', key: 'browser', format: dash },
      { label: '访问时间', key: 'visited', format: dash },
    ],
    actions: [],
    // 参考站这张表**没有勾选列**（七列均分 1600 → 228/232），所以关掉 selection
    selection: false,
    // 两个带 label 的筛选（后端 /audit/logs 没有 ip / 用户名参数 → 前端就地过滤）
    filters: [
      { label: '登录地址', key: 'ip', placeholder: '请输入登录地址' },
      { label: '用户名称', key: 'user_name', placeholder: '请输入用户名称' },
    ],
    searchButtons: ['搜索', '重置'],
    rowActions: [],
    fetcher: async () => {
      const res = await auditApi.logs()
      const list = res?.data?.data || []
      return list
        .filter((r) => String(r.action || '').startsWith('user.login'))
        .map((r) => {
          const t = r.timestamp ? new Date(r.timestamp * 1000) : null
          const p = (n) => String(n).padStart(2, '0')
          return {
            id: r.id,
            code: r.id,
            user_name: r.details?.username || r.user_id,
            ip: r.ip_address,
            // 这三个字段接口里本来就有（department / user_agent），之前没取所以显示「—」
            dept: r.department || '未分配',
            os: osOf(r.user_agent),
            browser: browserOf(r.user_agent),
            visited: t
              ? `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())} `
                + `${p(t.getHours())}:${p(t.getMinutes())}:${p(t.getSeconds())}`
              : '',
          }
        })
    },
  },
}

/**
 * 表单类页面 —— 控件实测自 R236：
 *   问题反馈：问题名称*(必填) / 问题内容*(必填)
 * 下拉候选项在参考站里没取到（未获取），所以 options 一律留空。
 *
 * 模型评测不在这一类：R280 在参考站实测它是「左表单卡 + 右结果面板」的两栏结构，
 * 已改为独立页面 views/model/ModelMetrics.vue（BESPOKE 注册）。
 */
export const FORM_PAGES = {
  // 提交接口是后端新补的：POST /api/feedbacks/issues（issue_feedbacks 表）。
  // 原来的 /feedbacks 是「对某条回答打分」，要 message_id + rating，跟这一页对不上。
  问题反馈: {
    fields: [
      { label: '问题名称', type: 'text', placeholder: '请输入', required: true },
      { label: '问题内容', type: 'textarea', required: true },
    ],
    actions: [],
    submitText: '提交',
    submitAction: async (values) => {
      const res = await feedbackApi.submitIssue({
        name: String(values['问题名称']).trim(),
        content: String(values['问题内容']).trim(),
      })
      return res?.data?.message || '已提交'
    },
  },
  // 参考站实测：标题「AI一键生成PPT」+ 多行输入 734×120（占位「请输入PPT主题」）
  // + 上传文件/选择知识库两个入口 + 高级设置/生成PPT。入口条本轮未做（近似省略）。
  // 生成接口实测：POST /api/ppt/generate {topic} → 约 8.5 秒返回 {id,title,slide_count,model,slides}。
  PPT列表: {
    fields: [{ label: 'PPT主题', type: 'textarea', placeholder: '请输入PPT主题' }],
    actions: ['高级设置'],
    submitText: '生成PPT',
    submitAction: async (values) => {
      const topic = String(values['PPT主题'] || '').trim()
      if (!topic) throw new Error('请填写 PPT 主题')
      const res = await pptApi.generate({ topic })
      const d = res?.data?.data || {}
      return `已生成《${d.title}》（${d.slide_count} 页，模型 ${d.model}）`
    },
  },
}

/** 卡片网格页（参考站这两个页面是卡片、不是表格；卡片样式取 B-12） */
export const CARD_PAGES = {
  // 数据源实测：/api/datasets?kind=train → 2 条 {name, description, sample_count}。
  // 卡面只放名称 + 描述（参考站卡面内容未取到，不编）。
  // R228 逐页实测（14 号 /ui/modely/dataManagement）：
  //   h3「数据集管理」1616×26 → 工具条 1616×32（左 搜索框 450 + 查询 72；右 创建数据集 115）
  //   → 卡片区每行 3 张（⋯ 下拉落点 620 / 1024 / 1428）
  训练数据集: {
    title: '数据集管理',
    searchWidth: 450,
    searchButtons: ['查询'],
    actions: ['创建数据集'],
    // 卡右上这枚 ⋯ 是实测存在的；后端数据集有 PUT / DELETE，就接真动作
    cardMenu: ['编辑', '删除'],
    searchPlaceholder: '请输入数据集名称',
    fetcher: async () => {
      const res = await datasetApi.list({ kind: 'train', limit: 100 })
      return (res?.data?.data?.items || []).map((r) => ({
        id: r.id,
        name: r.name,
        description: r.description,
      }))
    },
    dialogs: {
      创建数据集: createDatasetDialog('train'),
      编辑: (card) => ({
        title: '编辑数据集',
        confirmText: '保存',
        values: { 数据集名称: card.name, 数据集描述: card.description === '—' ? '' : (card.description || '') },
        fields: [
          { label: '数据集名称', type: 'text', required: true, placeholder: '请输入数据集名称' },
          { label: '数据集描述', type: 'textarea', rows: 3, placeholder: '请输入数据集描述' },
        ],
        submit: async (v) => {
          await datasetApi.update(card.id, {
            name: String(v['数据集名称']).trim(),
            description: String(v['数据集描述'] || '').trim() || null,
          })
          return '已保存'
        },
      }),
    },
    cardHandlers: {
      删除: async (card) => {
        try {
          await ElMessageBox.confirm(
            `确认删除数据集「${card.name}」？其下的样本会一并删除。`,
            '提示',
            { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
          )
        } catch {
          return false
        }
        await datasetApi.remove(card.id)
        ElMessage.success('已删除')
        return true
      },
    },
  },
  // R228 实测（12 号 /ui/ppt/template）：
  //   h3「PPT模板」1600×26 @(280,95) → 工具条 1600×32 @(280,141)，左侧簇是空的
  //   （div 宽 0），右侧并排「创建模板」101×32 +「导入pptx文件」108×32
  //   → 卡片区 div.ppt-card-box.grid-layout 1600 宽（当时无数据，卡片列数未取到，按 3 列排）
  // 数据源实测：/api/ppt/templates → 7 条内置模板 {key, name, category, description}。
  模板列表: {
    title: 'PPT模板',
    searchPlaceholder: '',
    searchButtons: [],
    actions: ['创建模板', '导入pptx文件'],
    fetcher: async () => {
      const res = await pptApi.templates()
      return (res?.data?.data?.items || []).map((r) => ({
        id: r.key,
        name: r.name,
        description: r.description,
      }))
    },
    // 参考站这个按钮开的是新建弹窗；接口 POST /api/ppt/templates 支持
    // name / category / description / theme，配色主题取自 /api/ppt/themes。
    // 「导入pptx文件」后端没有对应接口（老实现也是禁用态），这里不放假的导入。
    dialogs: {
      创建模板: {
        title: '创建模板',
        confirmText: '创建',
        fields: [
          { label: '模板名称', type: 'text', required: true, placeholder: '请输入模板名称' },
          { label: '分类', type: 'text', placeholder: '默认「自定义」' },
          { label: '说明', type: 'text', placeholder: '可留空' },
          {
            label: '配色主题',
            type: 'select',
            placeholder: '请选择配色主题',
            load: async () => {
              const res = await pptApi.themes()
              const list = res?.data?.data || []
              return (Array.isArray(list) ? list : list.items || []).map((t) => ({
                label: t.name,
                value: t.key,
              }))
            },
          },
        ],
        submit: async (v) => {
          const res = await pptApi.createTemplate({
            name: String(v['模板名称']).trim(),
            category: String(v['分类'] || '').trim() || '自定义',
            description: String(v['说明'] || '').trim(),
            theme: v['配色主题'] || 'blue',
            style: {},
          })
          return `已创建模板「${res?.data?.data?.name || v['模板名称']}」`
        },
      },
    },
  },
  // 数据源实测：/api/datasets?kind=eval → 2 条
  // R228 实测（15 号 /ui/modely/dataReview）：左 tree-side 300 宽（节点带 ⋯）+ 右 dataset-box 1288×614；
  // 内容区左上两枚分段「基础数据集」(主色,96×32) /「自定义数据集」(110×32)，右边「查询」54×32。
  // 后端没有「内置 / 自定义」标记（列表字段只有 id/name/kind/status/version/sample_count…），
  // 所以两枚分段照参考只切选中态（I-45/I-46 本来也如此），左侧那棵树没有依据，暂不造。
  评测数据集: {
    segments: ['基础数据集', '自定义数据集'],
    searchPlaceholder: '请输入数据集名称、描述',
    fetcher: async () => {
      const res = await datasetApi.list({ kind: 'eval', limit: 100 })
      return (res?.data?.data?.items || []).map((r) => ({
        id: r.id,
        name: r.name,
        description: r.description,
      }))
    },
  },
}
