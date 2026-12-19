<script setup>
/**
 * 问答首页那一排入口。参考站实测：
 *   容器 `.chat_action2` = 1200×50，位于 (480,439)；
 *   五个入口 = 上传文件 / 选择知识库 / 问题优化（禁用）/ 魔法词 / 参数设置；
 *   每个入口是「图标 PNG + 文字」。
 * 单项的尺寸与间距 spec 未取（只有容器 1200×50）→ 标「近似」。
 */
const items = [
  { key: 'upload', label: '上传文件', icon: '/ui-assets/chip-upload.png' },
  { key: 'dataset', label: '选择知识库', icon: '/ui-assets/chip-dataset.png' },
  { key: 'optimize', label: '问题优化', icon: '/ui-assets/chip-optimize.png', disabled: true },
  { key: 'magic', label: '魔法词', icon: '/ui-assets/chip-magic.png' },
  { key: 'param', label: '参数设置', icon: '/ui-assets/chip-param.png' },
]

const emit = defineEmits(['action'])
</script>

<template>
  <div class="entry-bar">
    <button
      v-for="it in items"
      :key="it.key"
      class="entry"
      :class="{ 'is-disabled': it.disabled }"
      type="button"
      :disabled="it.disabled"
      @click="!it.disabled && emit('action', it.key)"
    >
      <img class="entry-ico" :src="it.icon" alt="" />
      <span class="entry-text">{{ it.label }}</span>
    </button>
  </div>
</template>

<style scoped>
/* 容器 1200×50 来自实测；内部间距与单项尺寸为近似 */
/* 容器实测 1200×50，但它和模型下拉**同一行**（下拉在 1438..1679，落在 1200 列的右端），
   所以这里不写死 1200，而是占满整行、把右侧位置让给下拉。 */
/* 容器 1200×50 实测；外圈那道白卡与每个入口的描边是照着参考站截图目测的（近似）：
   参考站里五个入口各自是「白底 + 1px 描边 + 圆角」的小按钮，整排又被一张白卡托住。 */
.entry-bar {
  flex: 1 1 auto;
  min-width: 0;
  height: 50px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.entry {
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--c-border);
  background: #ffffff;
  border-radius: var(--r-btn);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-base);
  color: var(--c-text);
  cursor: pointer;
}
.entry:hover { border-color: var(--c-primary); color: var(--c-primary); }  /* 近似 */
.entry.is-disabled { color: #a8abb2; cursor: not-allowed; border-color: #ebeef5; }
.entry.is-disabled:hover { color: #a8abb2; border-color: #ebeef5; }
.entry-ico { width: 20px; height: 20px; object-fit: contain; }
</style>
