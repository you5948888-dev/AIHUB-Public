<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { tagApi } from '../../api/http'

/**
 * 业务管理页 —— 结构照 R282/R283/R284 在参考站实测（此前是「一张标签分类表」）：
 *   顶部外层 tab 只有一枚「标签管理」（40 高、下划线）
 *   工具条（1600×38）：
 *     左 cluster —— 分段两枚「标签分类管理」(132×36) /「标签管理」(120×36)；
 *       「标签管理」段右侧再接「标签分类」下拉(280，占位 请选择标签分类)、
 *       「标签名称」输入(256，占位 请输入标签名称)、「重置」、「查 询」
 *     右 —— 「添加标签分类」(130×32) 或「添加标签」(102×32)
 *   表：
 *     标签分类管理段：标签分类 / 是否启用 / 添加-编辑时间 / 备注 / 操作(编辑 删除)
 *     标签管理段：    标签分类 / 标签名称 / 是否启用 / 添加-编辑时间 / 备注 / 操作(编辑 删除)
 *   底部分页：「共 N 条　1　10条/页」
 *   弹窗（实测）：
 *     「新建标签分类」550×313：标签分类*（请输入标签分类）/ 备注（0 / 50，请输入备注）/ 是否启用*（是 否）
 *     「添加标签」550×361：标签名称*（请输入标签名称）/ 标签分类（请选择标签分类）/
 *                          备注（0 / 50）/ 是否启用（是 否）；底部「取消 / 确认」
 *
 * 未摆的参考列 / 控件：**是否启用**（两张表 + 两个弹窗都有）和**标签的备注** ——
 *   analysis_tag_categories 只有 name/description/color/sort_order，analysis_tags 只有
 *   name/category_id/color：没有 enabled，标签也没有 description。摆上去就是「选了不落库」，
 *   故两者都不放，分类的「备注」用真实字段 description。
 */
const seg = ref('cat')            // cat = 标签分类管理｜tag = 标签管理
const loading = ref(false)
const cats = ref([])
const tags = ref([])

const filterCat = ref('')
const filterName = ref('')
const appliedCat = ref('')
const appliedName = ref('')
const pageSize = ref(10)
const page = ref(1)

const catDlg = reactive({ open: false, id: null, name: '', description: '' })
const tagDlg = reactive({ open: false, id: null, name: '', category_id: '' })
const saving = ref(false)

function fmtTime(v) {
  if (!v) return '—'
  const d = new Date(typeof v === 'number' ? v * 1000 : v)
  if (Number.isNaN(d.getTime())) return String(v)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} `
    + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

const catRows = computed(() => cats.value.map((c) => ({
  id: c.id,
  name: c.name,
  description: c.description || '—',
  time: fmtTime(c.updated_at || c.created_at),
})))

const tagRows = computed(() => {
  let list = tags.value
  if (appliedCat.value) list = list.filter((t) => t.category_id === appliedCat.value)
  const kw = appliedName.value.trim().toLowerCase()
  if (kw) list = list.filter((t) => String(t.name || '').toLowerCase().includes(kw))
  return list.map((t) => ({
    id: t.id,
    category: t.category_name || catLabel(t.category_id),
    name: t.name,
    time: fmtTime(t.updated_at || t.created_at),
  }))
})

function catLabel(id) {
  const c = cats.value.find((x) => x.id === id)
  return c ? c.name : '—'
}

const rows = computed(() => (seg.value === 'cat' ? catRows.value : tagRows.value))
const total = computed(() => rows.value.length)
const paged = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return rows.value.slice(start, start + pageSize.value)
})

async function reload() {
  loading.value = true
  try {
    const [c, t] = await Promise.all([tagApi.categories(), tagApi.tags()])
    const cd = c?.data?.data
    cats.value = Array.isArray(cd) ? cd : (cd?.items || [])
    const td = t?.data?.data
    tags.value = Array.isArray(td) ? td : (td?.items || [])
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(reload)

function switchSeg(v) {
  seg.value = v
  page.value = 1
}

function queryTags() {
  appliedCat.value = filterCat.value
  appliedName.value = filterName.value
  page.value = 1
}

function resetTagFilters() {
  filterCat.value = ''
  filterName.value = ''
  appliedCat.value = ''
  appliedName.value = ''
  page.value = 1
}

function openCat(row) {
  catDlg.id = row?.id || null
  catDlg.name = row?.name || ''
  catDlg.description = row?.description === '—' ? '' : (row?.description || '')
  catDlg.open = true
}

function openTag(row) {
  tagDlg.id = row?.id || null
  tagDlg.name = row?.name || ''
  const found = tags.value.find((t) => t.id === row?.id)
  tagDlg.category_id = found?.category_id || ''
  tagDlg.open = true
}

async function saveCat() {
  if (!catDlg.name.trim()) {
    ElMessage.warning('请填写「标签分类」')
    return
  }
  saving.value = true
  try {
    const payload = { name: catDlg.name.trim(), description: catDlg.description.trim() }
    if (catDlg.id) await tagApi.updateCategory(catDlg.id, payload)
    else await tagApi.createCategory(payload)
    ElMessage.success(catDlg.id ? '已保存' : '已新建标签分类')
    catDlg.open = false
    await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}

async function saveTag() {
  if (!tagDlg.name.trim()) {
    ElMessage.warning('请填写「标签名称」')
    return
  }
  if (!tagDlg.category_id) {
    ElMessage.warning('请选择「标签分类」')
    return
  }
  saving.value = true
  try {
    const payload = { name: tagDlg.name.trim(), category_id: tagDlg.category_id }
    if (tagDlg.id) await tagApi.updateTag(tagDlg.id, payload)
    else await tagApi.createTag(payload)
    ElMessage.success(tagDlg.id ? '已保存' : '已添加标签')
    tagDlg.open = false
    await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  const isCat = seg.value === 'cat'
  try {
    await ElMessageBox.confirm(
      isCat ? `确认删除标签分类「${row.name}」？其下的标签会一并受影响。`
        : `确认删除标签「${row.name}」？`,
      '提示',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    if (isCat) await tagApi.removeCategory(row.id)
    else await tagApi.removeTag(row.id)
    ElMessage.success('已删除')
    await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}
</script>

<template>
  <div class="ea">
    <!-- 外层 tab：参考站这一页只有一枚「标签管理」 -->
    <div class="ea-tabs">
      <span class="ea-tab on">标签管理</span>
    </div>

    <div class="ea-bar">
      <div class="ea-left">
        <div class="ea-segs">
          <button class="ea-seg seg-cat" :class="{ on: seg === 'cat' }" @click="switchSeg('cat')">标签分类管理</button>
          <button class="ea-seg seg-tag" :class="{ on: seg === 'tag' }" @click="switchSeg('tag')">标签管理</button>
        </div>
        <template v-if="seg === 'tag'">
          <el-select v-model="filterCat" placeholder="请选择标签分类" clearable class="ea-select">
            <el-option v-for="c in cats" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
          <el-input v-model="filterName" placeholder="请输入标签名称" clearable class="ea-input" />
          <el-button @click="resetTagFilters">重置</el-button>
          <el-button type="primary" @click="queryTags">查 询</el-button>
        </template>
      </div>
      <div class="ea-right">
        <el-button v-if="seg === 'cat'" type="primary" @click="openCat()">添加标签分类</el-button>
        <el-button v-else type="primary" @click="openTag()">添加标签</el-button>
      </div>
    </div>

    <el-table v-loading="loading" :data="paged" class="ea-table">
      <template v-if="seg === 'cat'">
        <el-table-column prop="name" label="标签分类" min-width="200" show-overflow-tooltip />
        <el-table-column prop="time" label="添加/编辑时间" width="200" />
        <el-table-column prop="description" label="备注" min-width="200" show-overflow-tooltip />
      </template>
      <template v-else>
        <el-table-column prop="category" label="标签分类" min-width="160" show-overflow-tooltip />
        <el-table-column prop="name" label="标签名称" min-width="200" show-overflow-tooltip />
        <el-table-column prop="time" label="添加/编辑时间" width="200" />
      </template>
      <el-table-column label="操作" width="140">
        <template #default="{ row }">
          <span class="ea-link" @click="seg === 'cat' ? openCat(row) : openTag(row)">编辑</span>
          <span class="ea-link" @click="remove(row)">删除</span>
        </template>
      </el-table-column>
      <template #empty>暂无数据</template>
    </el-table>

    <el-pagination
      v-model:current-page="page"
      v-model:page-size="pageSize"
      :total="total"
      :page-sizes="[10, 20, 50]"
      layout="total, prev, pager, next, sizes"
      class="ea-pager"
    />

    <!-- 新建 / 编辑标签分类 -->
    <el-dialog v-model="catDlg.open" :title="catDlg.id ? '编辑标签分类' : '新建标签分类'" width="550px">
      <el-form label-position="top" class="ea-form">
        <el-form-item label="标签分类" required>
          <el-input v-model="catDlg.name" placeholder="请输入标签分类" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="catDlg.description" type="textarea" :rows="4" maxlength="50"
                    show-word-limit placeholder="请输入备注" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="catDlg.open = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveCat">确认</el-button>
      </template>
    </el-dialog>

    <!-- 添加 / 编辑标签 -->
    <el-dialog v-model="tagDlg.open" :title="tagDlg.id ? '编辑标签' : '添加标签'" width="550px">
      <el-form label-position="top" class="ea-form">
        <el-form-item label="标签名称" required>
          <el-input v-model="tagDlg.name" placeholder="请输入标签名称" />
        </el-form-item>
        <el-form-item label="标签分类" required>
          <el-select v-model="tagDlg.category_id" placeholder="请选择标签分类" style="width: 100%">
            <el-option v-for="c in cats" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="tagDlg.open = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveTag">确认</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 实测：外层 tab 40 高贴在 main 顶部，工具条在其下 21px */
.ea { display: flex; flex-direction: column; min-height: 100%; }
.ea-tabs { display: flex; align-items: center; }
.ea-tab {
  height: 40px;
  display: inline-flex;
  align-items: center;
  padding: 0 20px;
  font-size: var(--fs-base);
  color: var(--c-text);
  border-bottom: 2px solid transparent;
  cursor: pointer;
}
.ea-tab.on { color: var(--c-primary); border-bottom-color: var(--c-primary); }

.ea-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 21px 0 18px;
  gap: 16px;
}
.ea-left { display: flex; align-items: center; gap: 12px; flex: 1 1 auto; min-width: 0; }
/* 分段按钮实测 132×36 / 120×36：圆角、无边框、选中底色 */
/* 实测：分段结束在 533，右侧「标签分类」下拉起于 632 → 中间留 99 */
.ea-segs { display: inline-flex; align-items: center; gap: 4px; margin-right: 87px; }
.ea-seg {
  height: 36px;
  /* 实测 132 / 120：6 字 84 + 左右各 24；4 字 56 + 48 */
  padding: 0 24px;
  border: 0;
  border-radius: var(--r-card);
  background: transparent;
  font-size: var(--fs-base);
  color: var(--c-text);
  cursor: pointer;
}
.ea-seg.on { color: var(--c-primary); background: #e8f1fe; font-weight: 500; }
/* 实测宽度：标签分类管理 132、标签管理 120（按实测钉住，不靠 padding 凑） */
.seg-cat { min-width: 132px; }
.seg-tag { min-width: 120px; }
.ea-select { width: 280px; }
.ea-input { width: 256px; }
.ea-right { flex: 0 0 auto; }

.ea-table { flex: 1 1 auto; }
.ea-link { margin-right: 16px; color: var(--c-primary); cursor: pointer; font-size: var(--fs-base); }
.ea-link:last-child { margin-right: 0; }
.ea-pager { margin-top: 16px; justify-content: flex-end; }
.ea-form :deep(.el-form-item__label) { padding-bottom: 4px; }
</style>
