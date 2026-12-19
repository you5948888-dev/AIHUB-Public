<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { kbApi } from '../../api/http'
import CreateKbDialog from './CreateKbDialog.vue'

/**
 * 知识库列表 —— 规格来源 reference-spec.md（B-10/B-11、E-01）+ R233 对参考站的补充实测：
 *   main padding 40；左侧分类树列 276 宽（行内左缩进 14，选中行 #1B88FF / 14px / 500）；
 *   右侧白卡 `.dataset-list-container`：白底、圆角 6、(556,95,1324×818)；
 *   卡头标题「知识库」18px / 700；卡内第二行是「请输入知识库名称」+ 查询 + 右侧「+ 创建知识库」。
 *   数据全部来自现有 FastAPI（/api/knowledge-base/bases），分类树由真实标签现算，不造数据。
 */
const rows = ref([])
const loading = ref(false)
const keyword = ref('')        // 卡内搜索：按名称
const treeKeyword = ref('')    // 分类树搜索：按标签名
const activeTag = ref('')      // '' = 全部；'__none__' = 未分类
const page = ref(1)
const size = ref(10)
const dialog = ref(false)

const tagName = (t) => (typeof t === 'string' ? t : t?.name || '')

/** 分类树：全部 / 各标签 / 未分类，计数按知识库条数现算 */
const tree = computed(() => {
  const counter = new Map()
  let untagged = 0
  rows.value.forEach((r) => {
    const tags = (r.tags || []).map(tagName).filter(Boolean)
    if (!tags.length) untagged += 1
    tags.forEach((t) => counter.set(t, (counter.get(t) || 0) + 1))
  })
  const items = [...counter.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([name, count]) => ({ key: name, name, count }))
  const list = [
    { key: '', name: '全部', count: rows.value.length },
    ...items,
  ]
  if (untagged) list.push({ key: '__none__', name: '未分类', count: untagged })
  const k = treeKeyword.value.trim()
  return k ? list.filter((x) => x.name.includes(k)) : list
})

const filtered = computed(() => {
  let list = rows.value
  if (activeTag.value === '__none__') {
    list = list.filter((r) => !(r.tags || []).length)
  } else if (activeTag.value) {
    list = list.filter((r) => (r.tags || []).map(tagName).includes(activeTag.value))
  }
  const k = keyword.value.trim()
  return k ? list.filter((r) => (r.name || '').includes(k)) : list
})

const paged = computed(() => filtered.value.slice((page.value - 1) * size.value, page.value * size.value))
const total = computed(() => filtered.value.length)

// 向量模型候选：已有知识库里出现过的模型名去重（参考站选项列表未获取，不臆造）
const models = computed(() => {
  const set = new Set()
  rows.value.forEach((r) => r.embedding_model_effective && set.add(r.embedding_model_effective))
  return [...set]
})

function charText(n) {
  if (!n) return '0'
  return n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n)
}
function tagText(r) {
  const t = (r.tags || []).map(tagName).filter(Boolean)
  return t.length ? t.join('、') : '—'
}

async function load() {
  loading.value = true
  try {
    const { data } = await kbApi.listBases()
    // 实测返回：{ status, data: { items: [...], total } }
    rows.value = data?.data?.items || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '加载知识库失败')
  } finally {
    loading.value = false
  }
}
function pickTag(key) {
  activeTag.value = key
  page.value = 1
}
function onSearch() {
  page.value = 1
}
function onMore(cmd, row) {
  ElMessage.info(`「${cmd}」：${row.name}`)
}

onMounted(load)
</script>

<template>
  <div class="kb">
    <!-- 左：分类树（实测列宽 276，行内左缩进 14） -->
    <aside class="kb-tree">
      <div class="kb-tree-top">
        <el-input v-model="treeKeyword" size="small" placeholder="输入名称搜索" clearable />
        <el-button type="primary" class="kb-tree-add" title="新建分类">+</el-button>
      </div>
      <div class="kb-tree-list">
        <div
          v-for="t in tree"
          :key="t.key || 'all'"
          class="kb-tree-row"
          :class="{ 'is-active': activeTag === t.key }"
          @click="pickTag(t.key)"
        >
          <span class="kb-tree-name">{{ t.name }}</span>
          <span class="kb-tree-count">{{ t.count }}</span>
        </div>
      </div>
    </aside>

    <!-- 右：白卡（实测 白底 / 圆角 6 / 1324×818） -->
    <section class="kb-card">
      <header class="kb-card-head">
        <h2 class="kb-card-title">知识库</h2>
        <p class="kb-card-desc">按标签归类管理与检索你的知识库</p>
      </header>

      <div class="kb-toolbar">
        <div class="kb-toolbar-left">
          <el-input v-model="keyword" class="kb-search" placeholder="请输入知识库名称"
                    clearable @keyup.enter="onSearch" />
          <el-button type="primary" @click="onSearch">查询</el-button>
        </div>
        <el-button type="primary" @click="dialog = true">+ 创建知识库</el-button>
      </div>

      <el-table :data="paged" v-loading="loading" class="kb-table" :row-key="(r) => r.id">
        <!-- 参考站每行前面有勾选框（截图取证） -->
        <el-table-column type="selection" width="40" />
        <el-table-column prop="name" label="知识库名称" min-width="180" />
        <el-table-column prop="description" label="描述" min-width="180" show-overflow-tooltip />
        <el-table-column label="类型" width="100">
          <template #default="{ row }">{{ row.type || '—' }}</template>
        </el-table-column>
        <el-table-column label="标签" min-width="110">
          <template #default="{ row }">{{ tagText(row) }}</template>
        </el-table-column>
        <el-table-column prop="doc_count" label="文档数" width="80" />
        <el-table-column label="字符数" width="80">
          <template #default="{ row }">{{ charText(row.char_count) }}</template>
        </el-table-column>
        <el-table-column label="创建人" width="100">
          <template #default="{ row }">{{ row.created_by || '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button size="small" @click="ElMessage.info('导出：' + row.name)">导出</el-button>
            <el-dropdown trigger="click" @command="(c) => onMore(c, row)">
              <el-button size="small">更多</el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="编辑">编辑</el-dropdown-item>
                  <el-dropdown-item command="删除" divided>删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>

      <div class="kb-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="size"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          background
        />
      </div>
    </section>

    <CreateKbDialog v-model="dialog" :models="models" @created="load" />
  </div>
</template>

<style scoped>
/* 实测：main padding 40（卡片顶 95 = 55+40，右边界 1880） */
/* main 本身 20（B-4），这里再补 20 → 内容左边界 280、卡片顶 95，与实测一致 */
.kb {
  display: flex;
  gap: 0;
  align-items: flex-start;
  min-height: 100%;
  padding: 20px;
}

/* R241 实测：分类树容器 `.tree-side` 宽 257、位于 (260,75)，树本体 237 宽 @x=270 */
.kb-tree { flex: 0 0 257px; width: 257px; padding: 0 10px; }
.kb-tree-top { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; }
.kb-tree-add { width: 32px; padding: 0; }
.kb-tree-list { display: flex; flex-direction: column; gap: 2px; }
/* 实测行高 20、14px / 500、选中 #1B88FF */
.kb-tree-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 30px;
  padding: 0 8px;
  border-radius: 4px;          /* 近似 */
  font-size: 14px;
  font-weight: 500;
  color: var(--c-text-nav);
  cursor: pointer;
}
.kb-tree-row:hover { background: #f5f7fa; }          /* 近似 */
.kb-tree-row.is-active { color: var(--c-primary); }
.kb-tree-count { color: #a8abb2; font-weight: 400; }  /* 近似 */

/* 白卡：实测 白底 / 圆角 6 / (556,95,1324×818) */
.kb-card {
  flex: 1 1 auto;
  min-width: 0;
  background: #ffffff;
  border-radius: 6px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.kb-card-title { margin: 0; font-size: 18px; font-weight: 700; color: var(--c-text); }
/* 说明文字：实测有这一行，字号/色值取 B-10 的灰 #646A73（近似字号 12） */
.kb-card-desc { margin: 4px 0 0; font-size: 12px; color: var(--c-text-th); }

.kb-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.kb-toolbar-left { display: flex; align-items: center; gap: 8px; flex: 1 1 auto; }
.kb-search { width: 560px; max-width: 60%; }   /* 近似：卡内搜索框宽度未单独取 */
.kb-table { width: 100%; }
.kb-pager { display: flex; justify-content: flex-end; }
</style>

<style>
/* B-10 第二套：表头 #3A3C40 on #F6F8FD、16px、500、46 高、无内边距 */
.kb-table .el-table__header th.el-table__cell {
  background: #f6f8fd;
  color: #3a3c40;
  font-size: 16px;
  font-weight: 500;
  height: 46px;
  padding: 0;
}
/* B-11：单元格 12px 0 */
.kb-table .el-table__body td.el-table__cell { padding: 12px 0; color: #1f2329; }
</style>
