<script setup>
import { ref } from 'vue'

/**
 * 问答页输入区。实测（B-9 + 问答页元素坐标）：
 *   textarea 1200×163 @(480,501)，圆角 10，内阴影 inset 0 0 0 1px #DEE0E3，
 *   padding 5px 11px，line-height 21px，占位符「请输入具体问题，按回车进行提问」；
 *   模型下拉 241×41 @(1438,444) —— 与入口条同一行、右对齐。
 * 模型下拉的交互编号见 spec C 节 I-01。
 */
const props = defineProps({
  /** 预填内容（文件列表「批量文件问答」带过来的问题） */
  initial: { type: String, default: '' },
})

const text = ref(props.initial || '')
const model = ref('ali')   // 参考站默认模型显示为 ali
const MODELS = [{ value: 'ali', label: 'ali' }]   // 其余模型未获取，不臆造

const emit = defineEmits(['send'])

function onEnter(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    if (text.value.trim()) emit('send', { text: text.value, model: model.value })
  }
}
</script>

<template>
  <div class="composer">
    <div class="composer-row">
      <slot name="left" />
      <!-- I-01 模型下拉 -->
      <el-select v-model="model" class="model-select" size="default">
        <el-option v-for="m in MODELS" :key="m.value" :label="m.label" :value="m.value" />
      </el-select>
    </div>

    <textarea
      v-model="text"
      class="composer-input"
      placeholder="请输入具体问题，按回车进行提问"
      @keydown="onEnter"
    />
  </div>
</template>

<style scoped>
.composer { width: 1200px; max-width: 100%; }
/* 参考站截图里这排入口与模型下拉被一张白卡托住（实测容器 1200×50）——
   白卡、圆角与极轻的落影是目测值（近似），尺寸仍按实测。 */
.composer-row {
  width: 100%;
  height: 50px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #ffffff;
  border-radius: 8px;
  padding: 0 8px;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
}
/* I-01：下拉实测 241×41（Element Plus 默认 32 高，这里按实测值压回来） */
.model-select { width: 241px; }
.model-select :deep(.el-select__wrapper) { min-height: 41px; }
.composer-input {
  width: 100%;
  height: 163px;
  margin-top: 12px;   /* 实测：入口行底 489 → 输入框顶 501，正好 12px */
  padding: var(--sp-input-y) var(--sp-input-x);
  border: 0;
  border-radius: var(--r-input-chat);
  background: var(--c-bg-card);
  box-shadow: var(--sd-input-inset);
  font-family: inherit;
  font-size: var(--fs-base);
  line-height: var(--lh-input);
  color: var(--c-text);
  resize: vertical;   /* 参考站输入框右下角有拖拽手柄（截图可见） */
  outline: none;
}
.composer-input::placeholder { color: #a8abb2; }  /* 近似：占位色 spec 未取 */
</style>
