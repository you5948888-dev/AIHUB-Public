<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { contentApi } from '../../api/http'

/**
 * 报告生成（写作模板工作台）。
 * 结构取自参考站参照图 `.iteration-refinement/r227/ref/03_报告生成.png`：
 *   右上「生成历史」文字按钮 + 按分类分组（通用写作 / 科研论文 / …）+ 每组四列卡片
 *   卡片 = 方形图标 + 名称 + 一行描述。
 * 数据源实测 `/api/content/templates` → {templates:[{id,name,category,description,…}], categories:[…]}，
 * 分类标题与卡片文案全部来自接口，不写死。
 * 图标：参考站每张卡片的图标与配色未取到一一对应关系，这里用统一字形 + 四种配色轮转近似。
 */
const groups = ref([])
const loading = ref(false)

const COLORS = ['#1b88ff', '#8b5cf6', '#ff9a2e', '#13b5a6']

function act(name) {
  ElMessage.info(`「${name}」：界面已就位，功能待接后端`)
}

onMounted(async () => {
  loading.value = true
  try {
    const res = await contentApi.templates()
    const d = res?.data?.data || {}
    const list = d.templates || []
    const order = d.categories || []
    const map = new Map()
    for (const t of list) {
      const c = t.category || '未分组'
      if (!map.has(c)) map.set(c, [])
      map.get(c).push({ id: t.id || t.key, name: t.name, description: t.description })
    }
    const rank = (c) => (order.indexOf(c) < 0 ? order.length : order.indexOf(c))
    groups.value = [...map.entries()]
      .sort((a, b) => rank(a[0]) - rank(b[0]))
      .map(([name, items]) => ({ name, items }))
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '模板加载失败')
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div v-loading="loading" class="wrap">
    <section class="card">
      <div v-if="!groups.length && !loading" class="empty">暂无数据</div>

      <div v-for="(g, gi) in groups" :key="g.name" class="group">
        <header class="group-head">
          <h3 class="group-title">{{ g.name }}</h3>
          <el-button v-if="gi === 0" type="primary" link @click="act('生成历史')">
            生成历史
          </el-button>
        </header>

        <div class="grid">
          <article v-for="(t, ti) in g.items" :key="t.id" class="tpl" @click="act(t.name)">
            <span class="tpl-ico" :style="{ background: COLORS[(gi * 4 + ti) % COLORS.length] }">
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#fff"
                   stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 20h9" />
                <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
              </svg>
            </span>
            <div class="tpl-main">
              <p class="tpl-name">{{ t.name }}</p>
              <p class="tpl-desc">{{ t.description || '—' }}</p>
            </div>
          </article>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.wrap { padding: 20px; min-height: 100%; }
.card { background: #fff; border-radius: 6px; padding: 20px; }
.group + .group { margin-top: 24px; }
.group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.group-title { margin: 0; font-size: 16px; font-weight: 700; color: var(--c-text); }
.grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
}
.tpl {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px;
  border-radius: 6px;
  background: #f7f9fd;
  cursor: pointer;
  transition: background 0.15s;
}
.tpl:hover { background: #eef4ff; }
.tpl-ico {
  flex: 0 0 28px;
  width: 28px;
  height: 28px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.tpl-main { min-width: 0; }
.tpl-name {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 500;
  color: var(--c-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tpl-desc {
  margin: 0;
  font-size: 12px;
  color: var(--c-text-th);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.empty { padding: 60px 0; text-align: center; color: #909399; }
</style>
