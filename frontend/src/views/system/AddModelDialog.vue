<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { modelApi } from '../../api/http'

/**
 * 「模型设置 · 添加模型」—— 结构照 R277 在参考站实测（E-08 此前只记到正文，字段未获取）：
 *   第一屏（957×910，标题栏只有 ×）：右上「全部模型」下拉 + 两列供应商卡（卡高 58，共 22 张）
 *       在线模型 18：阿里云百炼 / Anthropic / Amazon Bedrock / Azure OpenAI / DeepSeek / Gemini /
 *                    Kimi / OCR / OpenAI / 通义千问 / SILICONFLOW / Text Embeddings Inference /
 *                    腾讯云 / 腾讯混元 / 火山引擎 / 千帆大模型 / 讯飞星火 / 智谱AI
 *       私有模型 4：本地模型 / Ollama / vLLM / Xorbits Inference
 *   第二屏：面包屑「选择供应商 > 添加 X」+ 分段「基础信息 / 高级设置」+ 底部「取消 / 添加」
 *       基础信息（七项，顺序同参考站）：模型名称（占位「请给基础模型设置一个名称」、0/64 计数）/
 *         权限（私有「仅当前用户使用」·公用「所有用户都可使用，不能编辑」）/ 模型类型（下拉）/
 *         基础模型（可输入，回车即选）/ 模型上下文长度 / 模型上下文字数（各 144 宽、同一行）/
 *         是否监控（开关）
 *       高级设置：参考站要「先选模型类型和基础模型」才让切，提示语逐字照抄
 *       「请先选择基础信息的模型类型和基础模型」。这里落服务地址 / 密钥 / 备注。
 *   以上字段全部落库（migration 0018 给 model_providers 补了 visibility / context_length /
 *   context_words / monitor / creator 五列），不再有「摆着不生效」的控件。
 */
const props = defineProps({
  /** 传了就是编辑：直接进第二屏，面包屑写「编辑 X」 */
  model: { type: Object, default: null },
})
const emit = defineEmits(['close', 'done'])

/** 第一屏卡片的**排列顺序**照参考站 DOM（按行读：Azure OpenAI｜千帆大模型，Ollama｜OpenAI…） */
const ALL = [
  'Azure OpenAI', '千帆大模型', 'Ollama', 'OpenAI', 'Kimi', '通义千问', '智谱AI', '讯飞星火',
  'DeepSeek', 'Gemini', '火山引擎', '腾讯混元', '腾讯云', 'Amazon Bedrock', '本地模型',
  'Xorbits Inference', 'vLLM', '阿里云百炼', 'Anthropic', 'SILICONFLOW',
  'Text Embeddings Inference', 'OCR',
]
/** 私有模型分组（左栏折叠里那一折的四个） */
const PRIVATE = ['本地模型', 'Ollama', 'vLLM', 'Xorbits Inference']

/** 参考站供应商名 → 后端 provider 键（后端只有 7 个键，认不出的记 custom） */
const PROVIDER_KEY = {
  DeepSeek: 'deepseek',
  OpenAI: 'openai',
  阿里云百炼: 'public',
  本地模型: 'local',
}
const isEdit = computed(() => !!props.model)
const step = ref(props.model ? 2 : 1)
const group = ref('全部模型')
const tab = ref('base')
const saving = ref(false)
const providerName = ref(props.model?.provider_name || '')
const kinds = ref([])

const form = reactive({
  name: props.model?.name || '',
  // 参考站第二屏实测的七项（权限/上下文长度/上下文字数/是否监控都照摆）
  visibility: props.model?.visibility || 'private',
  kind: props.model?.kind || '',
  model: props.model?.model || '',
  context_length: props.model?.context_length ?? '',
  context_words: props.model?.context_words ?? '',
  monitor: !!props.model?.monitor,
  base: props.model?.base || '',
  api_key: '',
  remark: props.model?.remark || '',
})

/** 空串 → null（后端这两列可空，别把空串写进去） */
function numOrNull(v) {
  const s = String(v ?? '').trim()
  if (!s) return null
  const n = Number(s)
  return Number.isFinite(n) ? Math.trunc(n) : null
}

const shown = computed(() => {
  if (group.value === '在线模型') return ALL.filter((p) => !PRIVATE.includes(p))
  if (group.value === '私有模型') return ALL.filter((p) => PRIVATE.includes(p))
  return ALL
})

onMounted(async () => {
  try {
    const res = await modelApi.kinds()
    kinds.value = res?.data?.data?.kinds || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '模型类型候选加载失败')
  }
})

function pick(name) {
  providerName.value = name
  step.value = 2
}

function backToProviders() {
  if (isEdit.value) return
  step.value = 1
}

/** 参考站的门槛：没选类型 + 基础模型时不让切「高级设置」，提示语逐字一致 */
function toAdv() {
  if (!form.kind || !form.model) {
    ElMessage.warning('请先选择基础信息的模型类型和基础模型')
    return
  }
  tab.value = 'adv'
}

async function submit() {
  if (!form.name.trim()) {
    ElMessage.warning('请填写「模型名称」')
    return
  }
  if (!form.kind) {
    ElMessage.warning('请选择「模型类型」')
    return
  }
  const payload = {
    kind: form.kind,
    name: form.name.trim(),
    provider: props.model?.provider || PROVIDER_KEY[providerName.value] || 'custom',
    model: form.model.trim(),
    base: form.base.trim(),
    api_key: form.api_key.trim(),
    remark: form.remark.trim(),
    visibility: form.visibility,
    context_length: numOrNull(form.context_length),
    context_words: numOrNull(form.context_words),
    monitor: !!form.monitor,
  }
  saving.value = true
  try {
    const res = isEdit.value
      ? await modelApi.updateProvider(props.model.id, { ...payload, enabled: props.model.enabled })
      : await modelApi.createProvider(payload)
    const d = res?.data?.data || {}
    ElMessage.success(isEdit.value ? `已保存「${d.name || payload.name}」` : `已添加模型「${d.name || payload.name}」`)
    emit('done')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '提交失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog :model-value="true" :width="step === 1 ? '957px' : '960px'"
             :class="{ 'md-dlg': step === 1 }" :close-on-click-modal="false"
             @close="emit('close')">
    <template #header><span class="md-no-title" /></template>

    <!-- 第一屏：选供应商 -->
    <div v-if="step === 1" class="md-pick">
      <div class="md-pick-head">
        <span>选择供应商</span>
        <el-dropdown trigger="click" @command="(g) => (group = g)">
          <span class="md-drop">{{ group }}<span class="md-caret">▾</span></span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-for="g in ['全部模型', '在线模型', '私有模型']" :key="g"
                                :command="g">{{ g }}</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <div class="md-grid">
        <div v-for="p in shown" :key="p" class="md-card" @click="pick(p)">
          <span class="md-card-name">{{ p }}</span>
        </div>
      </div>
    </div>

    <!-- 第二屏：基础信息 / 高级设置 -->
    <div v-else class="md-form">
      <p class="md-crumb">
        <span class="md-link" @click="backToProviders">选择供应商</span>
        <span class="md-sep">&gt;</span>
        <span>{{ isEdit ? '编辑' : '添加' }} {{ providerName || props.model?.provider_name }}</span>
      </p>
      <div class="md-tabs">
        <span class="md-tab" :class="{ on: tab === 'base' }" @click="tab = 'base'">基础信息</span>
        <span class="md-tab" :class="{ on: tab === 'adv' }" @click="toAdv">高级设置</span>
      </div>

      <el-form :model="form" label-position="top" class="md-elform">
        <template v-if="tab === 'base'">
          <el-form-item label="模型名称">
            <el-input v-model="form.name" maxlength="64" show-word-limit
                      placeholder="请给基础模型设置一个名称" />
          </el-form-item>
          <!-- 参考站顺序：模型名称 → 权限 → 模型类型 → 基础模型 → 上下文长度/字数 → 是否监控 -->
          <el-form-item label="权限">
            <el-radio-group v-model="form.visibility">
              <el-radio value="private">私有（仅当前用户使用）</el-radio>
              <el-radio value="public">公用（所有用户都可使用，不能编辑）</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="模型类型">
            <el-select v-model="form.kind" placeholder="请选择模型类型" style="width: 100%">
              <el-option v-for="k in kinds" :key="k.key" :label="k.name" :value="k.key" />
            </el-select>
          </el-form-item>
          <el-form-item label="基础模型">
            <el-select v-model="form.model" filterable allow-create default-first-option
                       placeholder="自定义输入基础模型后回车即可" style="width: 100%">
              <el-option v-if="form.model" :label="form.model" :value="form.model" />
            </el-select>
          </el-form-item>
          <div class="md-row2">
            <el-form-item label="模型上下文长度">
              <el-input v-model="form.context_length" placeholder="" class="md-num" />
            </el-form-item>
            <el-form-item label="模型上下文字数">
              <el-input v-model="form.context_words" placeholder="" class="md-num" />
            </el-form-item>
          </div>
          <el-form-item label="是否监控">
            <el-switch v-model="form.monitor" />
          </el-form-item>
        </template>
        <template v-else>
          <el-form-item label="服务地址">
            <el-input v-model="form.base" placeholder="例如：https://api.example.com/v1" />
          </el-form-item>
          <el-form-item label="密钥">
            <el-input v-model="form.api_key" placeholder="编辑时留空表示不修改" />
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="form.remark" type="textarea" :rows="3" placeholder="选填" />
          </el-form-item>
        </template>
      </el-form>
    </div>

    <template #footer>
      <template v-if="step === 1">
        <!-- 参考站第一屏只有右上角 ×，没有底部按钮 -->
      </template>
      <template v-else>
        <el-button @click="emit('close')">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">
          {{ isEdit ? '保存' : '添加' }}
        </el-button>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
/* 第一屏标题栏为空（参考站那一屏只有右上角 ×），把默认标题区高度收掉 */
.md-dlg :deep(.el-dialog__header) { padding: 8px 16px 0; }
.md-no-title { display: block; height: 0; }

.md-pick-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 20px;
}
.md-drop { cursor: pointer; color: var(--c-text); }
.md-caret { margin-left: 4px; font-size: 12px; color: #909399; }

.md-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px 0; }
/* 参考站卡片：449×58、悬停阴影 */
.md-card {
  margin-right: 16px;
  height: 58px;
  display: flex;
  align-items: center;
  padding: 0 16px;
  border: 1px solid var(--c-border-card);
  border-radius: var(--r-card);
  background: var(--c-white);
  cursor: pointer;
}
.md-card:nth-child(2n) { margin-right: 0; }
.md-card:hover { box-shadow: 0 2px 4px rgba(31, 35, 41, 0.12); }
.md-card-name { font-size: var(--fs-base); color: var(--c-text); }

.md-crumb { margin: 0 0 16px; font-size: var(--fs-base); color: var(--c-text); }
.md-link { color: var(--c-primary); cursor: pointer; }
.md-sep { margin: 0 8px; color: #909399; }

.md-tabs { display: flex; gap: 24px; margin-bottom: 16px; border-bottom: 1px solid #f0f0f0; }
.md-tab {
  padding: 8px 0;
  font-size: var(--fs-base);
  color: var(--c-text);
  cursor: pointer;
  border-bottom: 2px solid transparent;
}
.md-tab.on { color: var(--c-primary); border-bottom-color: var(--c-primary); }

.md-elform :deep(.el-form-item__label) { padding-bottom: 4px; }
/* 实测：上下文长度 / 上下文字数 两个输入框各 144 宽、同一行 */
.md-row2 { display: flex; gap: 24px; }
.md-row2 :deep(.el-form-item) { margin-bottom: 18px; }
.md-num { width: 144px; }
</style>
