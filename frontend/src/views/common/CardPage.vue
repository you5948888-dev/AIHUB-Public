<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import ActionDialog from './ActionDialog.vue'

/**
 * 卡片网格页（训练数据集 / 评测数据集）。
 * 结构照 R228 逐页取证（14 号 训练数据集）：
 *   `.dataset-list-container p-24` 里 h3「数据集管理」（1616×26）
 *   → 一行工具条（1616×32）：左 搜索框 **450** + 「查询」72×32；右「创建数据集」115×32
 *   → 卡片区：**每行 3 张**（⋯ 下拉分别落在 x620/1024/1428，卡宽约 404）
 * 卡面内容参考站没取到（未获取），仍只渲染 名称 + 描述；右上角这枚 ⋯ 是实测存在的，接真动作。
 */
const props = defineProps({
  title: { type: String, default: '' },
  actions: { type: Array, default: () => [] },
  searchPlaceholder: { type: String, default: '' },
  searchWidth: { type: Number, default: 450 },
  /** 搜索类按钮（参考站是「查询」）；不传就不显示 */
  searchButtons: { type: Array, default: () => ['查询'] },
  /**
   * 分段切换（评测数据集实测：「基础数据集」主色 + 「自定义数据集」普通，成对出现在内容区左上）。
   * 参考站这两枚点了只切选中态、不改列表（I-45/I-46），这里照做，不假装过滤。
   */
  segments: { type: Array, default: () => [] },
  /** 卡片右上 ⋯ 菜单项，如 ['编辑', '删除'] */
  cardMenu: { type: Array, default: () => [] },
  cards: { type: Array, default: () => [] },
  fetcher: { type: Function, default: null },
  /** 弹窗动作，结构同 TablePage（见 common/ActionDialog.vue） */
  dialogs: { type: Object, default: () => ({}) },
  /** ⋯ 菜单里按钮的真实动作：{ 菜单名: async (card) => 是否刷新 } */
  cardHandlers: { type: Object, default: () => ({}) },
})

const keyword = ref('')
const applied = ref('')
/** 分段选中项（只切视觉，与参考站一致） */
const seg = ref(0)
const loaded = ref([])
const loading = ref(false)
const dlg = ref(null)

/** 传了 fetcher 就接真接口；没传就按 cards（默认空）显示「暂无数据」 */
const data = computed(() => {
  const all = props.fetcher ? loaded.value : props.cards
  const kw = applied.value.trim().toLowerCase()
  if (!kw) return all
  return all.filter((c) => [c.name, c.description]
    .some((v) => String(v || '').toLowerCase().includes(kw)))
})

function act(n) {
  if (props.dialogs[n]) {
    const def = props.dialogs[n]
    const built = typeof def === 'function' ? def() : def
    if (!built) return
    dlg.value = { name: n, ...built }
    return
  }
  ElMessage.info(`「${n}」：界面已就位，功能待接后端`)
}

async function search() {
  applied.value = keyword.value
}

async function onMenu(cmd, card) {
  // ⋯ 菜单也能开弹窗（编辑类按卡片生成：dialogs[名称] 可以是 (card) => def）
  if (props.dialogs[cmd]) {
    const def = props.dialogs[cmd]
    const built = typeof def === 'function' ? def(card) : def
    if (!built) return
    dlg.value = { name: cmd, ...built }
    return
  }
  const fn = props.cardHandlers[cmd]
  if (!fn) {
    ElMessage.info(`「${cmd}」：界面已就位，功能待接后端`)
    return
  }
  try {
    const changed = await fn(card)
    if (changed) await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || `「${cmd}」执行失败`)
  }
}

async function reload() {
  if (!props.fetcher) return
  loading.value = true
  try {
    const res = await props.fetcher()
    loaded.value = Array.isArray(res) ? res : (res?.data?.data?.items || [])
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(reload)

defineExpose({ reload })
</script>

<template>
  <div class="wrap">
    <section class="card-wrap">
      <h3 class="page-title">{{ title }}</h3>

      <div class="toolbar">
        <div class="left">
          <div v-if="segments.length" class="segs">
            <button v-for="(s, i) in segments" :key="s" type="button"
                    class="seg" :class="{ on: seg === i }" @click="seg = i">{{ s }}</button>
          </div>
          <el-input v-if="searchPlaceholder" v-model="keyword" class="search"
                    :style="{ width: searchWidth + 'px' }"
                    :placeholder="searchPlaceholder" clearable @keyup.enter="search" />
          <el-button v-for="b in searchButtons" :key="b" type="primary" @click="search">{{ b }}</el-button>
        </div>
        <div class="right">
          <el-button v-for="b in actions" :key="b" type="primary" @click="act(b)">{{ b }}</el-button>
        </div>
      </div>

      <div v-loading="loading" class="area">
        <div v-if="data.length" class="grid">
          <article v-for="c in data" :key="c.id" class="tile">
            <div class="tile-head">
              <p class="tile-name" :title="c.name">{{ c.name }}</p>
              <el-dropdown v-if="cardMenu.length" trigger="click"
                           @command="(cmd) => onMenu(cmd, c)">
                <button class="tile-more" type="button" aria-label="更多操作">⋯</button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-for="m in cardMenu" :key="m" :command="m">{{ m }}</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
            <p class="tile-desc">{{ c.description || '—' }}</p>
          </article>
        </div>
        <div v-else class="empty">暂无数据</div>
      </div>
    </section>

    <ActionDialog :def="dlg" @close="dlg = null"
                  @done="dlg = null; reload()" />
  </div>
</template>

<style scoped>
/* 参考站这页外层 p-24（284,91 起），卡片区在 1616 宽里三等分 */
.wrap { padding: 20px; }
.card-wrap { background: #fff; border-radius: 6px; padding: 24px; }
/* h3 实测 1616×26（约 20px/600） */
.page-title { margin: 0 0 20px; font-size: 20px; font-weight: 600; color: var(--c-text); }
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 20px;
}
.left, .right { display: flex; align-items: center; gap: 8px; }
/* 分段实测：基础数据集 96×32（主色实心）/ 自定义数据集 110×32（白底描边） */
.segs { display: inline-flex; align-items: center; gap: 8px; margin-right: 12px; }
.seg {
  height: 32px;
  padding: 0 16px;
  border: 1px solid #dcdfe6;
  border-radius: var(--r-card);
  background: #fff;
  color: var(--c-text);
  font-size: var(--fs-base);
  cursor: pointer;
}
.seg.on { background: var(--c-primary); border-color: var(--c-primary); color: #fff; }
/* 宽度由 searchWidth 内联给（实测 450），不让 max-width 百分比把它压窄 */
.search { flex: 0 0 auto; max-width: none; }
.area { min-height: 120px; }
/* 实测每行 3 张（⋯ 落点 620/1024/1428） */
.grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
/* B-12：白底 / 圆角 4 / 1px #E4E7ED */
.tile {
  background: var(--c-bg-card);
  border: 1px solid var(--c-border-card);
  border-radius: var(--r-card);
  padding: 16px;
}
.tile-head { display: flex; align-items: flex-start; gap: 8px; }
.tile-name {
  flex: 1 1 auto;
  min-width: 0;
  margin: 0;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 实测 ⋯ 是 24×24 的图标按钮 */
.tile-more {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--c-text);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.tile-desc { margin: 6px 0 0; color: var(--c-text-th); font-size: 12px; }
.empty { padding: 60px 0; text-align: center; color: #909399; }
</style>
