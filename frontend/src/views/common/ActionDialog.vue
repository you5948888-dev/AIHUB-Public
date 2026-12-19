<script setup>
import { reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

/**
 * 配置驱动的弹窗（列表页 / 卡片页共用）。
 * def = {
 *   name, title, hint?, values?, before?, readonly?,
 *   confirmText?, cancelText?, closeText?,
 *   fields: [{ label, type, required, placeholder, rows?, options?, load?, multiple?, accept? }],
 *   submit(values, { files }) => 成功文案,
 * }
 * type 支持 text / textarea / select / radio / file —— 都是参考站 E-01~E-08 里实际出现的控件。
 */
const props = defineProps({
  def: { type: Object, default: null },
})
const emit = defineEmits(['close', 'done'])

const form = reactive({})
const opts = reactive({})
const loading = ref(false)
/** 文件类字段：label → File[]（值本身放在这里，不进 form） */
const files = reactive({})
const fileNames = reactive({})

function pick(f) {
  const el = document.createElement('input')
  el.type = 'file'
  el.multiple = !!f.multiple
  el.accept = f.accept || ''
  el.onchange = () => {
    files[f.label] = [...el.files]
    fileNames[f.label] = files[f.label].map((x) => x.name).join('、')
  }
  el.click()
}

watch(
  () => props.def,
  async (def) => {
    for (const k of Object.keys(form)) delete form[k]
    for (const k of Object.keys(opts)) delete opts[k]
    for (const k of Object.keys(files)) delete files[k]
    for (const k of Object.keys(fileNames)) delete fileNames[k]
    if (!def) return
    // 编辑类弹窗带初值：values 是静态回填，before 是「打开前先拉一次详情」的异步回填
    Object.assign(form, def.values || {})
    for (const f of def.fields || []) {
      if (f.type === 'multiselect' && !Array.isArray(form[f.label])) form[f.label] = []
    }
    if (typeof def.before === 'function') {
      try {
        Object.assign(form, (await def.before()) || {})
      } catch (e) {
        ElMessage.error(e?.response?.data?.detail || '详情加载失败')
      }
    }
    for (const f of def.fields || []) {
      if (typeof f.load !== 'function') continue
      try {
        opts[f.label] = await f.load()
      } catch (e) {
        ElMessage.error(e?.response?.data?.detail || `${f.label} 候选项加载失败`)
      }
    }
  },
)

async function confirm() {
  const empty = (f) =>
    f.type === 'file' ? !(files[f.label] || []).length : !String(form[f.label] || '').trim()
  const miss = (props.def.fields || []).filter((f) => f.required && empty(f))
  if (miss.length) {
    ElMessage.warning(
      miss[0].type === 'file' ? `请选择「${miss[0].label}」` : `请填写「${miss[0].label}」`,
    )
    return
  }
  loading.value = true
  try {
    const msg = await props.def.submit({ ...form }, { files: { ...files } })
    if (msg) ElMessage.success(msg)
    emit('done')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '提交失败')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <el-dialog v-if="def" :model-value="true" :title="def.title || def.name"
             :width="def.width || '520px'" :close-on-click-modal="false" @close="emit('close')">
    <p v-if="def.hint" class="dlg-hint">{{ def.hint }}</p>
    <el-form :model="form" label-width="90px">
      <template v-for="f in def.fields" :key="f.type === 'section' ? `s-${f.text}` : f.label">
      <div v-if="f.type === 'section'" class="dlg-section">{{ f.text }}</div>
      <el-form-item v-else :label="f.label" :required="f.required">
        <el-select v-if="f.type === 'select'" v-model="form[f.label]" :disabled="def.readonly"
                   :placeholder="f.placeholder || '请选择'" style="width: 100%">
          <el-option v-for="o in (opts[f.label] || f.options || [])" :key="o.value ?? o"
                     :label="o.label ?? o" :value="o.value ?? o" />
        </el-select>
        <el-select v-else-if="f.type === 'multiselect'" v-model="form[f.label]" multiple
                   :disabled="def.readonly" :placeholder="f.placeholder || '请选择'"
                   style="width: 100%">
          <el-option v-for="o in (opts[f.label] || f.options || [])" :key="o.value ?? o"
                     :label="o.label ?? o" :value="o.value ?? o" />
        </el-select>
        <el-radio-group v-else-if="f.type === 'radio'" v-model="form[f.label]"
                        :disabled="def.readonly" class="dlg-radio">
          <el-radio v-for="o in (f.options || [])" :key="o.value" :value="o.value">
            {{ o.label }}
            <span v-if="o.desc" class="radio-desc">{{ o.desc }}</span>
          </el-radio>
        </el-radio-group>
        <div v-else-if="f.type === 'file'" class="dlg-file">
          <el-button size="small" @click="pick(f)">选择文件</el-button>
          <span class="file-names">{{ fileNames[f.label] || f.placeholder || '未选择文件' }}</span>
        </div>
        <el-input v-else-if="f.type === 'textarea'" v-model="form[f.label]" type="textarea"
                  :rows="f.rows || 4" :disabled="def.readonly" :placeholder="f.placeholder || ''" />
        <el-input v-else v-model="form[f.label]" :disabled="def.readonly"
                  :placeholder="f.placeholder || ''" />
      </el-form-item>
      </template>
    </el-form>
    <template #footer>
      <template v-if="def.readonly">
        <el-button type="primary" @click="emit('close')">{{ def.closeText || '关闭' }}</el-button>
      </template>
      <template v-else>
        <el-button @click="emit('close')">{{ def.cancelText || '取消' }}</el-button>
        <el-button type="primary" :loading="loading" @click="confirm">
          {{ def.confirmText || '确定' }}
        </el-button>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
.dlg-hint {
  margin: 0 0 16px;
  padding: 10px 12px;
  font-size: 12px;
  line-height: 20px;
  color: #606266;
  background: #f5f7fa;
  border-radius: 4px;
  white-space: pre-line;
}
.dlg-radio { display: flex; flex-direction: column; gap: 6px; }
/* 「一级标题格式」这类分段小标题（E-02 的弹窗正文就是这样分块的） */
.dlg-section {
  margin: 4px 0 12px;
  padding-left: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #303133;
  border-left: 3px solid #1b88ff;
}
.radio-desc { margin-left: 8px; font-size: 12px; color: #909399; }
.dlg-file { display: flex; align-items: center; gap: 10px; }
.file-names { font-size: 13px; color: #909399; }
</style>
