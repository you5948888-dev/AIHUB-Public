<script setup>
import { computed, ref } from 'vue'
import SideNav from './layout/SideNav.vue'
import ChatHome from './views/chat/ChatHome.vue'
import KbList from './views/kb/KbList.vue'
import ReportGen from './views/content/ReportGen.vue'
import TablePage from './views/common/TablePage.vue'
import CardPage from './views/common/CardPage.vue'
import FormPage from './views/common/FormPage.vue'
import ThemeConfig from './views/theme/ThemeConfig.vue'
import ModelSetup from './views/system/ModelSetup.vue'
import ModelMetrics from './views/model/ModelMetrics.vue'
import EventAnalyze from './views/analysis/EventAnalyze.vue'
import Placeholder from './views/Placeholder.vue'
import { CARD_PAGES, FORM_PAGES, TABLE_PAGES } from './views/common/specs'
import { currentPage } from './stores/nav'

/**
 * 已复刻页面：智能问答（整屏 hero）、知识库（分类树 + 白卡表格）、
 * 10 个列表页（配置驱动，列名/按钮名逐条来自实测）、2 个卡片页。
 * 其余页面没有可靠规格（参考站是非表格结构且未取到内部布局）→ 显式占位，不臆造。
 */
const page = currentPage
const collapsed = ref(false)

/** 模板里 ref 会被自动解包，所以赋值要走函数，不能在模板里写 currentPage.value */
function selectPage(name) {
  currentPage.value = name
}

const BESPOKE = {
  智能问答: ChatHome,
  知识库: KbList,
  报告生成: ReportGen,
  主题配置: ThemeConfig,
  模型设置: ModelSetup,
  模型评测: ModelMetrics,
  业务管理: EventAnalyze,
}

// 真实存在的页面名 —— 分组标题若也是页面（如「模型管理」），点击时既要跳页也要展开
const pageList = computed(() => [
  ...Object.keys(BESPOKE), ...Object.keys(TABLE_PAGES),
  ...Object.keys(CARD_PAGES), ...Object.keys(FORM_PAGES),
])

const view = computed(() => {
  if (BESPOKE[page.value]) return BESPOKE[page.value]
  if (TABLE_PAGES[page.value]) return TablePage
  if (CARD_PAGES[page.value]) return CardPage
  if (FORM_PAGES[page.value]) return FormPage
  return Placeholder
})

const viewProps = computed(() => {
  if (TABLE_PAGES[page.value]) {
    return { title: page.value, ...TABLE_PAGES[page.value], rows: [] }
  }
  if (CARD_PAGES[page.value]) {
    return { title: page.value, ...CARD_PAGES[page.value], cards: [] }
  }
  if (FORM_PAGES[page.value]) {
    return { title: page.value, ...FORM_PAGES[page.value] }
  }
  return { page: page.value }
})
</script>

<template>
  <div class="shell">
    <SideNav :collapsed="collapsed" :active="page" :pages="pageList"
             @select="selectPage" />

    <section class="body">
      <header class="topbar">
        <button class="nav-toggle" type="button" aria-label="收起/展开导航"
                @click="collapsed = !collapsed">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none"
               stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
            <path d="M3 6h18M3 12h18M3 18h18" />
          </svg>
        </button>
        <nav class="crumb">
          <span class="crumb-item">{{ page }}</span>
        </nav>
      </header>

      <main class="main" :class="{ 'main--flush': page === '智能问答' }">
        <!-- key 必须给：同类组件（TablePage）在不同页之间会被复用实例，
             onMounted 不再触发，数据就会停在上一个页面（实测踩到过：智能体页显示 50 条） -->
        <component :is="view" :key="page" v-bind="viewProps" />
      </main>
    </section>
  </div>
</template>

<style scoped>
.shell { display: flex; height: 100vh; overflow: hidden; }
.body { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; }
/* B-1：55 高、padding 0 15px、14px/500 */
.topbar {
  flex: 0 0 var(--h-header);
  height: var(--h-header);
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 var(--sp-header-x);
  background: var(--c-white);
  border-bottom: 1px solid #f0f0f0; /* 近似：B 节未单独取 header 底线色 */
  font-size: var(--fs-base);
  font-weight: var(--fw-medium);
  color: var(--c-text);
}
.nav-toggle {
  border: 0; background: transparent; padding: 0; width: 18px; height: 18px;
  color: var(--c-text); cursor: pointer; display: inline-flex; align-items: center;
}
.crumb-item { font-size: var(--fs-base); font-weight: var(--fw-normal); color: var(--c-text); }
/* B-4：main 背景 rgb(242,243,245)、padding 20px */
.main {
  flex: 1 1 auto;
  min-height: 0;
  padding: var(--sp-main);
  background: var(--c-bg-page);
  overflow: auto;
}
.main--flush { padding: 0; }
</style>
