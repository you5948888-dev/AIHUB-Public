<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { datasetApi, evalApi, modelApi } from '../../api/http'

/**
 * 模型评测页 —— 结构照 R280 在参考站实测（此前是通用表单页，与参考不是一回事）：
 *   左卡 435×556（padding 20）：标题「模型评测」(16/600) + 右上「模型对比」(文字按钮)
 *     + 表单（label 在上，行距 78）：选择模型*（请选择）/ 选择数据集*（请选择）/
 *       数据集数量（请输入数据集数量）/ 并发数（步进器，实测默认 2、min 1）/ 生成温度
 *       （步进器，实测默认 0.6、min 0 max 1 step 0.01）
 *     + 「开始评测」整宽蓝按钮（395×32）+ 下方居中「模型评测记录」(文字按钮)
 *   右面板（1153 宽、比左卡低 16）：头行「测评日志结果」+ 右侧「导出测评结果」；空态「暂无结果」
 *
 * 真链路：POST /api/model-eval/tasks {name, dataset_id, models, metrics, sample_limit}
 *   → 后台跑评测，前端轮询 GET /api/model-eval/tasks/{id} 把 result 画成表；
 *   「模型评测记录」列出 GET /api/model-eval/tasks 并可点回来查看；「导出测评结果」按当前结果导 CSV。
 *
 * 并发数 / 生成温度：**后端评测接口没有接收这两个参数**（EvalTaskCreate 只有 name/dataset_id/
 * models/metrics/sample_limit，执行侧写死并发 1、温度 0.2），所以这两个控件按参考摆位、置灰，
 * 悬停说明原因 —— 摆成能改却静默丢弃，就是「填了不生效」。
 */
const models = ref([])
const datasets = ref([])
const modelName = ref('')
const datasetId = ref('')
const sampleLimit = ref('')
const concurrency = ref(2)
const temperature = ref(0.6)

const running = ref(false)
const task = ref(null)
const historyOpen = ref(false)
const history = ref([])

/** 置灰控件的原因（悬停可见）：不写清楚就成了「明明有输入框却不给改」 */
const NOT_ACCEPTED = '评测接口暂未接收该参数：执行侧固定并发 1、温度 0.2'

let timer = null

const hasResult = computed(() => {
  const r = task.value?.result
  return !!r && Object.keys(r).length > 0
})

const statusText = {
  pending: '排队中',
  running: '评测中',
  completed: '已完成',
  failed: '失败',
}

/** 结果里出现过的指标列（不同任务选的指标不同，按实际有的列画） */
const metricCols = computed(() => {
  const COLS = [
    ['accuracy', '准确率'],
    ['keyword_hit', '关键词命中率'],
    ['latency', '平均耗时(s)'],
    ['char_ratio', '长度比'],
  ]
  const any = task.value?.result || {}
  const first = Object.values(any)[0] || {}
  return COLS.filter(([k]) => k in first)
})

const rows = computed(() => {
  const r = task.value?.result || {}
  return Object.entries(r).map(([model, m]) => ({ model, ...m }))
})

function fmt(v) {
  if (v === null || v === undefined || v === '') return '—'
  return typeof v === 'number' ? String(v) : v
}

onMounted(async () => {
  try {
    const [m, d] = await Promise.all([
      modelApi.providers(),
      datasetApi.list({ kind: 'eval', limit: 100 }),
    ])
    models.value = (m?.data?.data?.items || []).filter((x) => x.kind === 'text')
    datasets.value = d?.data?.data?.items || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '候选加载失败')
  }
})

onBeforeUnmount(() => clearTimeout(timer))

function stopPoll() {
  clearTimeout(timer)
  timer = null
}

async function poll(id) {
  try {
    const res = await evalApi.task(id)
    task.value = res?.data?.data || null
    const st = task.value?.status
    if (st === 'completed' || st === 'failed') {
      running.value = false
      stopPoll()
      if (st === 'failed') ElMessage.error(task.value.error || '评测失败')
      else ElMessage.success('评测完成')
      return
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '进度查询失败')
    running.value = false
    stopPoll()
    return
  }
  timer = setTimeout(() => poll(id), 1500)
}

async function start() {
  if (!modelName.value) {
    ElMessage.warning('请选择模型')
    return
  }
  if (!datasetId.value) {
    ElMessage.warning('请选择数据集')
    return
  }
  const ds = datasets.value.find((x) => x.id === datasetId.value)
  const limit = Number(String(sampleLimit.value).trim())
  if (sampleLimit.value !== '' && (!Number.isInteger(limit) || limit < 1)) {
    ElMessage.warning('数据集数量要填正整数')
    return
  }
  running.value = true
  try {
    const res = await evalApi.create({
      // 参考站的表单里没有「任务名称」，这里按「模型 · 数据集」派生，接口有 1~200 字长度约束
      name: `${modelName.value} · ${ds?.name || datasetId.value}`.slice(0, 200),
      dataset_id: datasetId.value,
      models: [modelName.value],
      sample_limit: limit || undefined,
    })
    task.value = res?.data?.data || null
    ElMessage.success(res?.data?.message || '评测任务已启动')
    const id = task.value?.id
    if (id) poll(id)
    else running.value = false
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '启动失败')
    running.value = false
  }
}

async function openHistory() {
  historyOpen.value = true
  try {
    const res = await evalApi.tasks()
    history.value = res?.data?.data?.items || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '记录加载失败')
  }
}

async function viewTask(row) {
  historyOpen.value = false
  try {
    const res = await evalApi.task(row.id)
    task.value = res?.data?.data || null
    running.value = false
    stopPoll()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '详情加载失败')
  }
}

/** 模型对比在参考站是独立页面（/ui/modelCompare），本仓没有那一页，如实说明而不是假装切页 */
function compare() {
  ElMessage.info('「模型对比」在参考站是独立页面，本仓还没有这一页')
}

function exportResult() {
  if (!hasResult.value) return
  const cols = metricCols.value.map(([, name]) => name)
  const head = ['模型', ...cols, '样本数', '失败数']
  const body = rows.value.map((r) => [
    r.model,
    ...metricCols.value.map(([k]) => fmt(r[k])),
    fmt(r.samples),
    fmt(r.failed),
  ])
  const csv = [head, ...body].map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(',')).join('\r\n')
  // 带 BOM：Excel 打开中文表头不乱码（与文件管理导出同一口径）
  const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `模型评测结果_${task.value?.id || ''}.csv`
  a.click()
  URL.revokeObjectURL(url)
}
</script>

<template>
  <div class="mm">
    <section class="mm-left">
      <div class="mm-left-top">
        <h3 class="mm-title">模型评测</h3>
        <el-button text type="primary" class="mm-link" @click="compare">模型对比</el-button>
      </div>

      <el-form label-position="top" class="mm-form">
        <el-form-item label="选择模型" required>
          <!-- 选项显示的是**模型 ID**（后端评测拿这个字符串去调上游），不是配置里的展示名；
               参考站列表项实测也是 Qwen3.8-27B-FP8 这类 ID -->
          <el-select v-model="modelName" placeholder="请选择" style="width: 100%">
            <el-option v-for="m in models" :key="m.id" :label="m.model || m.name"
                       :value="m.model || m.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="选择数据集" required>
          <el-select v-model="datasetId" placeholder="请选择" style="width: 100%">
            <el-option v-for="d in datasets" :key="d.id" :label="d.name" :value="d.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="数据集数量">
          <el-input v-model="sampleLimit" placeholder="请输入数据集数量" />
        </el-form-item>
        <el-form-item label="并发数">
          <el-tooltip :content="NOT_ACCEPTED" placement="right">
            <el-input-number v-model="concurrency" :min="1" :max="9999999" disabled />
          </el-tooltip>
        </el-form-item>
        <el-form-item label="生成温度">
          <el-tooltip :content="NOT_ACCEPTED" placement="right">
            <el-input-number v-model="temperature" :min="0" :max="1" :step="0.01" :precision="2" disabled />
          </el-tooltip>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" class="mm-start" :loading="running" @click="start">开始评测</el-button>
          <div class="mm-history">
            <el-button text type="primary" class="mm-link" @click="openHistory">模型评测记录</el-button>
          </div>
        </el-form-item>
      </el-form>
    </section>

    <section class="mm-right">
      <div class="mm-right-top">
        <span class="mm-right-title">测评日志结果</span>
        <el-button text type="primary" class="mm-link" :disabled="!hasResult" @click="exportResult">
          导出测评结果
        </el-button>
      </div>

      <div class="mm-right-body">
        <template v-if="task">
          <p class="mm-task-line">
            任务 #{{ task.id }}·{{ task.dataset_name }}
            <span :class="['mm-state', task.status]">{{ statusText[task.status] || task.status }}</span>
            <span v-if="task.status === 'running' || task.status === 'pending'" class="mm-progress">
              {{ task.progress }}%
            </span>
          </p>
          <p v-if="task.error" class="mm-error">{{ task.error }}</p>
          <el-table v-if="hasResult" :data="rows" class="mm-table">
            <el-table-column prop="model" label="模型" min-width="180" />
            <el-table-column v-for="[k, name] in metricCols" :key="k" :label="name" min-width="120">
              <template #default="{ row }">{{ fmt(row[k]) }}</template>
            </el-table-column>
            <el-table-column label="样本数" min-width="90">
              <template #default="{ row }">{{ fmt(row.samples) }}</template>
            </el-table-column>
            <el-table-column label="失败数" min-width="90">
              <template #default="{ row }">{{ fmt(row.failed) }}</template>
            </el-table-column>
          </el-table>
          <p v-else class="mm-empty">暂无结果</p>
        </template>
        <el-empty v-else description="暂无结果" :image-size="120" />
      </div>
    </section>

    <el-dialog v-model="historyOpen" title="模型评测记录" width="820px">
      <el-table :data="history" height="420" @row-click="viewTask">
        <el-table-column prop="id" label="编号" width="70" />
        <el-table-column prop="name" label="任务名称" min-width="200" show-overflow-tooltip />
        <el-table-column prop="dataset_name" label="数据集" min-width="140" show-overflow-tooltip />
        <el-table-column label="模型" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ (row.models || []).join('、') }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">{{ statusText[row.status] || row.status }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" min-width="150" />
      </el-table>
      <p class="mm-hint">点一行查看该次评测的结果（画到右侧「测评日志结果」里）</p>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 参考站这页两栏都不带主容器额外内边距：左卡紧贴 main 的 20px（实测 260,75） */
.mm { display: flex; gap: 36px; align-items: flex-start; min-height: 100%; }

.mm-left {
  flex: 0 0 435px;
  width: 435px;
  padding: 20px;
  background: var(--c-bg-card);
  border-radius: var(--r-card);
}
.mm-left-top { display: flex; align-items: center; justify-content: space-between; }
.mm-title { margin: 0; font-size: var(--fs-title); font-weight: 600; color: var(--c-text); }
/* 参考站这两个是「主色文字按钮、无底色」（el-button is-text + 14px） */
.mm-link { padding: 0; height: auto; font-size: var(--fs-base); }

.mm-form { margin-top: 20px; }
/* 实测行距 78：label 22 + 控件 32 + 间距 24 */
.mm-form :deep(.el-form-item) { margin-bottom: 24px; }
.mm-form :deep(.el-form-item__label) { padding-bottom: 0; line-height: 22px; font-size: var(--fs-base); }
.mm-form :deep(.el-input-number) { width: 126px; }
.mm-start { width: 100%; }
.mm-history { width: 100%; margin-top: 8px; text-align: center; }

.mm-right {
  flex: 1 1 auto;
  min-width: 0;
  margin-top: 16px;
  padding: 0 0 24px;   /* 参考站右栏没有卡片底，只有一条头行 */
}
.mm-right-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 0 16px;
}
.mm-right-title { font-size: var(--fs-base); font-weight: 500; color: var(--c-text); }
.mm-right-body { min-height: 600px; }
.mm-task-line { margin: 0 0 12px; font-size: var(--fs-base); color: var(--c-text); }
.mm-state { margin-left: 8px; color: var(--c-primary); }
.mm-state.failed { color: #f56c6c; }
.mm-state.completed { color: #67c23a; }
.mm-progress { margin-left: 8px; color: var(--c-text-th); }
.mm-error { margin: 0 0 12px; color: #f56c6c; font-size: 13px; }
.mm-empty { margin: 40px 0; text-align: center; color: #bbb; }
.mm-hint { margin: 8px 0 0; font-size: 12px; color: var(--c-text-th); }
</style>
