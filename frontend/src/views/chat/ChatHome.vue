<script setup>
import { onMounted, ref } from 'vue'
import EntryBar from './EntryBar.vue'
import ChatComposer from './ChatComposer.vue'
import { chatSeed } from '../../stores/nav'

// 从别的页面「带着问题」跳进来的：预填一次，随后清掉，免得来回切页一直挂着
const seed = ref(chatSeed.value)
onMounted(() => {
  chatSeed.value = ''
})

/**
 * 智能问答首页（本轮试点页）。
 * 实测锚点：
 *   hero `.home_warp` 从 (240,55) 起、1679×897，背景图铺满（参考站是 index_bg-*.png，
 *   本地换成 /ui-assets/chat-bg.jpg —— 素材替换，属「近似」）；
 *   入口条 1200×50 @(480,439)；输入框 1200×163 @(480,501)；
 *   模型下拉 241×41 @(1438,444)。
 * 即：内容列宽 1200 居中，纵向大致居中（内容块顶部约在 897 的 43% 处）。
 */
function onAction(key) {
  // 五个入口的具体行为 spec 未获取（点开后多为弹窗/文件选择），本轮只留钩子，不臆造。
  console.info('[entry]', key)
}
</script>

<template>
  <div class="home-warp">
    <div class="home-inner">
      <div class="greeting">
        <img class="greeting-ico" :src="'/ui-assets/chat-robot.png'" alt="" />
        <span class="greeting-text">您好，欢迎使用<span class="greeting-brand">AI情报助手</span></span>
      </div>

      <ChatComposer :initial="seed" @send="() => {}">
        <template #left>
          <EntryBar @action="onAction" />
        </template>
      </ChatComposer>
    </div>
  </div>
</template>

<style scoped>
/* 整屏铺背景图：实测 hero 容器就是这么大，背景来自 .home_warp 的 background-image */
.home-warp {
  height: 100%;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background-image: url('/ui-assets/chat-bg.jpg'); /* 近似：素材取自本地 /ui-assets */
  background-size: cover;
  background-position: center;
  background-repeat: no-repeat;
}
/* 实测锚点：入口行 y=439、输入框 y=501（视口 1920×953）。本地按垂直居中算出来整体高 17px，
   这里按实测下移对齐，不再靠感觉调。 */
.home-inner {
  width: 1200px;
  max-width: calc(100% - 40px);
  transform: translateY(17px);
}

/* 问候行：参考站是「机器人图 + 一句欢迎语」，具体字号/间距 spec 未取 → 近似 */
.greeting {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 24px;
}
.greeting-ico { width: 40px; height: 40px; object-fit: contain; }
.greeting-text { font-size: 18px; font-weight: 500; color: var(--c-text); }
/* 参考站把品牌名单独染成主色（截图为证）；字号与加粗 spec 未取 → 沿用同一行 */
.greeting-brand { color: var(--c-primary); }
</style>
