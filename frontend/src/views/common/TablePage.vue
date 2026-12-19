<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import ActionDialog from './ActionDialog.vue'

/**
 * 通用列表页（白卡 + 表头 + 工具条 + 分页）。
 * 列名、按钮名、占位符全部取自 reference-spec.md / r227 逐页实测，不自行发挥：
 *   表头 → B-10 第二套 #3A3C40 on #F6F8FD、16px/500、46 高
 *   单元格 → B-11 padding 12px 0、字色 #1F2329
 *   白卡 → 实测 白底、圆角 6
 * 数据：本页没有对应后端接口的，就老老实实显示「暂无数据」，不放假数据。
 */
const props = defineProps({
  title: { type: String, default: '' },
  desc: { type: String, default: '' },
  columns: { type: Array, default: () => [] },
  actions: { type: Array, default: () => [] },       // 工具条右侧按钮
  searchPlaceholder: { type: String, default: '' },
  searchButtons: { type: Array, default: () => ['查询'] },
  /**
   * 参考站那种「标签在左、输入框 200 宽」的筛选行（如登录日志的 登录地址 / 用户名称）。
   * [{ label, key(按行的哪个字段过滤), placeholder,
   *    type?: 'text' | 'select', options?, optionsFrom?(从已加载行的该字段取值去做候选) }]
   */
  filters: { type: Array, default: () => [] },
  /** 筛选行 label 宽度：登录日志实测 68，问答对实测 60 */
  filterLabelWidth: { type: Number, default: 68 },
  /** 搜索框宽度：多数页 320，问答对实测 200 */
  searchWidth: { type: Number, default: 320 },
  /** 标题与筛选行同一行（问答对实测：h3 在筛选行最左侧，卡片头不单独占一行） */
  headInline: { type: Boolean, default: false },
  selection: { type: Boolean, default: true },
  rows: { type: Array, default: () => [] },
  fetcher: { type: Function, default: null },
  rowActions: { type: Array, default: () => ['导出', '更多'] },
  emptyText: { type: String, default: '暂无数据' },
  /** 工具条按钮的真实动作：{ 按钮名: async () => 是否要刷新列表 } */
  handlers: { type: Object, default: () => ({}) },
  /** 行内按钮的真实动作：{ 按钮名: async (row) => void } */
  rowHandlers: { type: Object, default: () => ({}) },
  /** 弹窗动作：{ 按钮名: { title, fields:[{label,type,required,placeholder,options?,load?}], submit: async (values) => 成功文案 } } */
  dialogs: { type: Object, default: () => ({}) },
})

const keyword = ref('')
const page = ref(1)
const size = ref(10)
const loaded = ref([])
const loading = ref(false)
/** 勾选的行（批量下载 / 批量删除 / 生成答案 用） */
const picked = ref([])

/** 生效的搜索词（点「查询」才落，输入过程中不跳） */
const applied = ref('')

/** 多字段筛选行：输入值与「已生效值」分开，点搜索才落 */
const filterVals = ref({})
const appliedFilter = ref({})

/** 下拉筛选项：写死的 options，或从已加载行的某字段去重取（不编候选） */
function optsOf(f) {
  if (f.options) return f.options
  if (!f.optionsFrom) return []
  const seen = new Set()
  loaded.value.forEach((r) => {
    const v = r[f.optionsFrom]
    if (v !== undefined && v !== null && v !== '' && v !== '—') seen.add(v)
  })
  return [...seen].map((v) => ({ label: v, value: v }))
}

/** 传了 fetcher 就接真接口；没传就按 rows（默认空）显示参考站那种「暂无数据」 */
const data = computed(() => {
  let all = props.fetcher ? loaded.value : props.rows
  const kw = applied.value.trim().toLowerCase()
  if (kw) {
    // 后端列表接口没有 keyword 参数，这里对**已加载**的行做包含匹配（跨所有列）
    all = all.filter((row) =>
      props.columns.some((c) => {
        const v = cell(row, c)
        return String(v === undefined || v === null ? '' : v).toLowerCase().includes(kw)
      }),
    )
  }
  // 多字段筛选：按各自 key 做包含匹配（字段值取原值，不是格式化后的显示值）
  const pairs = Object.entries(appliedFilter.value).filter(([, v]) => String(v || '').trim())
  if (pairs.length) {
    all = all.filter((row) => pairs.every(([k, v]) =>
      String(row[k] === undefined || row[k] === null ? '' : row[k])
        .toLowerCase().includes(String(v).trim().toLowerCase())))
  }
  return all
})
const paged = computed(() => data.value.slice((page.value - 1) * size.value, page.value * size.value))

function cell(row, col) {
  if (typeof col === 'string') return row[col] ?? '—'
  const raw = row[col.key]
  return col.format ? col.format(raw, row) : (raw ?? '—')
}

async function reload() {
  if (!props.fetcher) return
  loading.value = true
  try {
    const res = await props.fetcher()
    // fetcher 可以返回「已经整理好的数组」，也可以返回 axios 响应（再从 data.data 里取 items）
    if (Array.isArray(res)) {
      loaded.value = res
    } else {
      const inner = res?.data?.data
      loaded.value = (inner?.items || inner || []).map((r) => ({ ...r }))
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}

/** 工具条上的搜索类按钮（参考站叫「查询」「查 询」「搜索」）就地过滤，不发给后端 */
const SEARCH_BUTTONS = ['查询', '搜索']

/** 有真实动作就执行（返回 true 表示数据变了要刷新），没有就照旧提示「待接后端」 */
async function act(name) {
  const flat = String(name).replace(/\s/g, '')
  if (SEARCH_BUTTONS.includes(flat)) {
    applied.value = keyword.value
    appliedFilter.value = { ...filterVals.value }
    page.value = 1
    return
  }
  if (flat === '重置') {
    keyword.value = ''
    applied.value = ''
    filterVals.value = {}
    appliedFilter.value = {}
    page.value = 1
    return
  }
  if (props.dialogs[name]) {
    // 批量类弹窗（如「生成答案」）要看勾选，所以把当前勾选一并传进工厂函数；
    // 工厂返回 null 表示这次不该弹（例如没勾选，它自己会给出提示）
    const def = props.dialogs[name]
    const built = typeof def === 'function' ? def(undefined, picked.value) : def
    if (!built) return
    dlg.value = { name, ...built }
    return
  }
  const fn = props.handlers[name]
  if (!fn) {
    ElMessage.info(`「${name}」：界面已就位，功能待接后端`)
    return
  }
  try {
    // 批量动作要靠勾选，所以把当前勾选的行一并交给 handler
    const changed = await fn(picked.value)
    if (changed) {
      picked.value = []
      page.value = 1
      await reload()
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || `「${name}」执行失败`)
  }
}

async function rowAct(row, name) {
  if (props.dialogs[name]) {
    // 编辑类弹窗按行生成：dialogs[名称] 可以是 (row, selection) => def
    const def = props.dialogs[name]
    const built = typeof def === 'function' ? def(row, [row]) : def
    if (!built) return
    dlg.value = { name, ...built }
    return
  }
  const fn = props.rowHandlers[name]
  if (!fn) return act(name)
  try {
    const changed = await fn(row)
    if (changed) await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || `「${name}」执行失败`)
  }
}

/** 弹窗（spec.dialogs 驱动）：具体渲染交给 ActionDialog，这里只管开关与刷新 */
const dlg = ref(null)

function openDialog(name) {
  const def = props.dialogs[name]
  dlg.value = { name, ...(typeof def === 'function' ? def() : def) }
}

async function onDialogDone() {
  dlg.value = null
  picked.value = []
  page.value = 1
  await reload()
}

onMounted(reload)
</script>

<template>
  <div class="wrap">
    <section class="card">
      <header v-if="title && !headInline" class="card-head">
        <h2 class="card-title">{{ title }}</h2>
        <p v-if="desc" class="card-desc">{{ desc }}</p>
      </header>

      <div class="toolbar">
        <div class="toolbar-left">
          <!-- 标题跟筛选同一行（问答对实测：h3 在筛选行最左，54 宽、右边距 20） -->
          <h3 v-if="headInline && title" class="inline-title">{{ title }}</h3>
          <el-input v-if="searchPlaceholder" v-model="keyword" class="search"
                    :style="{ width: searchWidth + 'px' }"
                    :placeholder="searchPlaceholder" clearable />
          <!-- 参考站的多字段筛选行：label 在左、输入/下拉 200 宽、按钮跟在后面 -->
          <el-form v-if="filters.length" inline class="filters" :label-width="filterLabelWidth">
            <el-form-item v-for="f in filters" :key="f.key" :label="f.label || undefined">
              <el-select v-if="f.type === 'select'" v-model="filterVals[f.key]"
                         :placeholder="f.placeholder" clearable class="filter-input">
                <el-option v-for="o in optsOf(f)" :key="o.value" :label="o.label" :value="o.value" />
              </el-select>
              <el-input v-else v-model="filterVals[f.key]" :placeholder="f.placeholder" clearable
                        class="filter-input" />
            </el-form-item>
          </el-form>
          <el-button v-for="b in searchButtons" :key="b"
                     :type="b === '重置' ? 'default' : 'primary'" @click="act(b)">{{ b }}</el-button>
        </div>
        <div class="toolbar-right">
          <el-button v-for="b in actions" :key="b" type="primary" @click="act(b)">{{ b }}</el-button>
        </div>
      </div>

      <el-table v-loading="loading" :data="paged" class="tbl" :empty-text="emptyText"
                @selection-change="(v) => (picked = v)">
        <el-table-column v-if="selection" type="selection" width="40" />
        <el-table-column v-for="(c, i) in columns" :key="i"
                         :label="typeof c === 'string' ? c : c.label"
                         min-width="120" show-overflow-tooltip>
          <template #default="{ row }">{{ cell(row, c) }}</template>
        </el-table-column>
        <!-- 参考站操作列宽 180（1592→1772），三枚文字按钮并排不换行 -->
        <el-table-column v-if="rowActions.length" label="操作" min-width="180" fixed="right">
          <template #default="{ row }">
            <span class="row-ops">
              <el-button v-for="a in rowActions" :key="a" link size="small"
                         :type="a === '删除' ? 'danger' : 'primary'"
                         @click="rowAct(row, a)">{{ a }}</el-button>
            </span>
          </template>
        </el-table-column>
      </el-table>

      <div class="pager">
        <el-pagination v-model:current-page="page" v-model:page-size="size"
                       :page-sizes="[10, 20, 50]" :total="data.length"
                       layout="total, sizes, prev, pager, next, jumper" background />
      </div>
    </section>

    <ActionDialog :def="dlg" @close="dlg = null" @done="onDialogDone" />
  </div>
</template>

<style scoped>
/* 与知识库页同一套：main 20 + 本层 20 → 内容左边界 280 */
.wrap { padding: 20px; min-height: 100%; }
.card {
  background: #ffffff;
  border-radius: 6px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.card-title { margin: 0; font-size: 18px; font-weight: 700; color: var(--c-text); }
.card-desc { margin: 4px 0 0; font-size: 12px; color: var(--c-text-th); }
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.toolbar-left, .toolbar-right { display: flex; align-items: center; gap: 8px; }
.search { max-width: 60%; }
/* 实测：每条筛选 268×32（label 68 + 输入 200），条间距 32；按钮跟在最后 */
.filters :deep(.el-form-item) { margin: 0 32px 0 0; margin-bottom: 0; }
.filters :deep(.el-form-item__label) {
  font-size: var(--fs-base);
  color: var(--c-text);
  white-space: nowrap; /* 「来源方式:」这种带冒号的标签不能被挤成竖排 */
}
.filter-input { width: 200px; }
/* 问答对实测：h3 54×26、右边距 20，与筛选同一行居中对齐 */
.inline-title {
  margin: 0 20px 0 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--c-text);
  white-space: nowrap;
}
.pager { display: flex; justify-content: flex-end; }
/* 行内文字按钮并排（Element 默认给相邻按钮加 margin-left，这里用 gap 统一） */
.row-ops { display: inline-flex; align-items: center; gap: 8px; flex-wrap: nowrap; white-space: nowrap; }
.row-ops :deep(.el-button) { margin-left: 0; }
</style>

<style>
.tbl .el-table__header th.el-table__cell {
  background: #f6f8fd;
  color: #3a3c40;
  font-size: 16px;
  font-weight: 500;
  height: 46px;
  padding: 0;
}
.tbl .el-table__body td.el-table__cell { padding: 12px 0; color: #1f2329; }
</style>
