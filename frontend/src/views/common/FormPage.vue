<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

/**
 * 表单类页面（本轮用于「模型评测」「问题反馈」「PPT列表」）。
 * 字段名、控件类型、占位符、控件宽度全部来自 R236 对参考站的实测：
 *   模型评测：模型(选择) 数据集(选择) 数据集数量(输入) 并发数(number 126 宽) 生成温度(number 126 宽)
 *   问题反馈：问题名称*(输入) 问题内容*(富文本 → 这里用 textarea) + 提交
 * 参考站字段的**取值范围**没取到（下拉候选项）；字段上配了 load() 的，
 * 候选项就以真实接口返回为准，没配的一律留空。
 */
const props = defineProps({
  title: { type: String, default: '' },
  fields: { type: Array, default: () => [] },   // {label, type, placeholder, width, required, load}
  actions: { type: Array, default: () => [] },  // 右上/右侧按钮
  submitText: { type: String, default: '提交' },
  /** 提交动作（可选）：(values) => 成功文案；没配就只提示「接口待接」 */
  submitAction: { type: Function, default: null },
})

const form = reactive({})
const opts = reactive({})
const submitting = ref(false)

async function submit() {
  const miss = props.fields.filter((f) => f.required && !String(form[f.label] || '').trim())
  if (miss.length) {
    ElMessage.warning(`请填写「${miss[0].label}」`)
    return
  }
  if (!props.submitAction) {
    ElMessage.info(`「${props.submitText}」：表单已就位，提交接口待接`)
    return
  }
  submitting.value = true
  try {
    const msg = await props.submitAction({ ...form })
    if (msg) ElMessage.success(msg)
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '提交失败')
  } finally {
    submitting.value = false
  }
}

onMounted(async () => {
  for (const f of props.fields) {
    if (typeof f.load !== 'function') continue
    try {
      opts[f.label] = await f.load()
    } catch (e) {
      ElMessage.error(e?.response?.data?.detail || `${f.label} 候选项加载失败`)
    }
  }
})
</script>

<template>
  <div class="wrap">
    <section class="card">
      <h2 class="card-title">{{ title }}</h2>

      <div v-if="actions.length" class="top-actions">
        <el-button v-for="a in actions" :key="a" type="primary" plain>{{ a }}</el-button>
      </div>

      <el-form :model="form" label-width="100px" class="form">
        <el-form-item v-for="f in fields" :key="f.label" :label="f.label" :required="f.required">
          <el-select v-if="f.type === 'select'" v-model="form[f.label]"
                     :placeholder="f.placeholder || '请选择'"
                     :style="{ width: (f.width || 371) + 'px' }">
            <!-- 候选项来自字段上的 load()（真实接口）；没有 load 就不放任何假选项 -->
            <el-option v-for="o in (opts[f.label] || [])" :key="o" :label="o" :value="o" />
          </el-select>
          <el-input v-else-if="f.type === 'number'" v-model="form[f.label]" type="number"
                    :style="{ width: (f.width || 126) + 'px' }" />
          <el-input v-else-if="f.type === 'textarea'" v-model="form[f.label]" type="textarea"
                    :rows="6" :placeholder="f.placeholder || ''" />
          <el-input v-else v-model="form[f.label]" :placeholder="f.placeholder || ''"
                    :style="{ width: (f.width || 371) + 'px' }" />
        </el-form-item>
      </el-form>

      <div class="foot">
        <el-button type="primary" :loading="submitting" @click="submit">{{ submitText }}</el-button>
      </div>
    </section>
  </div>
</template>

<style scoped>
/* 与列表页同一套容器：main 20 + 本层 20 */
.wrap { padding: 20px; min-height: 100%; }
.card { background: #fff; border-radius: 6px; padding: 20px; }
.card-title { margin: 0 0 16px; font-size: 18px; font-weight: 700; }
.top-actions { display: flex; gap: 8px; margin-bottom: 16px; }
.form { max-width: 720px; }
.foot { margin-top: 8px; padding-left: 100px; }
</style>
