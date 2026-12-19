<script setup>
defineProps({ page: { type: String, default: '' } })
</script>

<template>
  <div class="ph">
    <div class="ph-card">
      <p class="ph-title">{{ page }}</p>
      <p class="ph-sub">本轮范围只复刻「智能问答」。这一页的规格在 reference-spec.md 的 A/B/C 节里，
        但还没进入实现，所以这里不放置任何假控件。</p>
    </div>
  </div>
</template>

<style scoped>
.ph { display: flex; align-items: flex-start; }
.ph-card {
  width: 100%;
  background: var(--c-bg-card);          /* B-12 卡片底色 */
  border: 1px solid var(--c-border-card);
  border-radius: var(--r-card);
  padding: var(--sp-main);
}
.ph-title { margin: 0 0 8px; font-size: var(--fs-title); font-weight: 500; }
.ph-sub { margin: 0; color: var(--c-text-th); line-height: 1.6; }
</style>
