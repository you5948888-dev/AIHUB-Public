<script setup>
import { reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { kbApi } from '../../api/http'

/**
 * 创建知识库弹窗 —— 规格来自 reference-spec.md **E-01**（实测）：
 *   760×425，圆角 4，阴影 rgba(0,0,0,.04) 0 12px 32px 4px + rgba(0,0,0,.08) 0 8px 20px，
 *   header padding `0 40px 24px 0`，body padding 0，弹窗整体 padding 24；
 *   四个字段：知识库名称(input，必填，0/64)、知识库描述(textarea，必填，0/256)、
 *            向量模型(select，必填)、默认模式(radio，必填)；
 *   底部按钮：高级设置(link) / 取消 / 创建；
 *   空提交校验文案实测为「请输入知识库名称」「请输入知识库描述」。
 *   字段 3、4 的**可选项**在参考站里没取到（只取了控件类型与必填）→ 这里不编选项，
 *   向量模型用已有知识库出现过的模型值去重，默认模式沿用参考站的两种取值口径但标注待确认。
 */
const props = defineProps({
  modelValue: { type: Boolean, default: false },
  models: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue', 'created'])

const visible = ref(props.modelValue)
watch(() => props.modelValue, (v) => (visible.value = v))
watch(visible, (v) => emit('update:modelValue', v))

const formRef = ref(null)
const submitting = ref(false)
const advanced = ref(false)   // 「高级设置」才露向量模型 / 默认模式（R240 实测）

const form = reactive({
  name: '',
  description: '',
  embedding_model: '',
  mode: 'none',
})

// 校验文案与参考站实测一致
const rules = {
  name: [{ required: true, message: '请输入知识库名称', trigger: 'blur' },
    { max: 64, message: '最多 64 个字', trigger: 'blur' }],
  description: [{ required: true, message: '请输入知识库描述', trigger: 'blur' },
    { max: 256, message: '最多 256 个字', trigger: 'blur' }],
  embedding_model: [{ required: true, message: '请选择向量模型', trigger: 'change' }],
}

function reset() {
  form.name = ''
  form.description = ''
  form.embedding_model = ''
  form.mode = 'none'
  formRef.value?.clearValidate()
}

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  submitting.value = true
  try {
    await kbApi.createBase({
      name: form.name.trim(),
      description: form.description.trim(),
      embedding_model: form.embedding_model,
      index_question_mode: form.mode,
    })
    ElMessage.success('创建成功')
    visible.value = false
    reset()
    emit('created')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '创建失败')
  } finally {
    submitting.value = false
  }
}

function onClosed() {
  reset()
}
</script>

<template>
  <el-dialog
    v-model="visible"
    title="创建知识库"
    width="760px"
    class="kb-dialog"
    :close-on-click-modal="false"
    @closed="onClosed"
  >
    <el-form ref="formRef" :model="form" :rules="rules" label-position="top">
      <el-form-item label="知识库名称" prop="name">
        <el-input v-model="form.name" maxlength="64" show-word-limit
                  placeholder="请输入知识库名称" />
      </el-form-item>
      <el-form-item label="知识库描述" prop="description">
        <el-input v-model="form.description" type="textarea" :rows="3" maxlength="256"
                  show-word-limit
                  placeholder="请详细描述该知识库的主题和内容范围，这将帮助AI更好地理解并准确检索相关知识。" />
      </el-form-item>
      <!-- R240 实测：参考站弹窗默认只露「知识库名称 / 知识库描述」两项（另两项 form-item
           高 0，即收起），点「高级设置」才展开——这也正是它总高 425 而我们 452 的原因。 -->
      <template v-if="advanced">
        <el-form-item label="向量模型" prop="embedding_model">
          <el-select v-model="form.embedding_model" placeholder="请选择向量模型" style="width: 100%">
            <el-option v-for="m in models" :key="m" :label="m" :value="m" />
          </el-select>
        </el-form-item>
        <el-form-item label="默认模式">
          <!-- 参考站控件类型实测为 radio；具体两项文案未获取，这里先按既有取值给两种 -->
          <el-radio-group v-model="form.mode">
            <el-radio value="none">不使用索引问题</el-radio>
            <el-radio value="auto">自动生成索引问题</el-radio>
          </el-radio-group>
        </el-form-item>
      </template>
    </el-form>

    <template #footer>
      <div class="kb-dialog-foot">
        <el-button link type="primary" class="kb-advanced" @click="advanced = !advanced">
          {{ advanced ? '收起高级设置' : '高级设置' }}
        </el-button>
        <div class="kb-dialog-actions">
          <el-button @click="visible = false">取消</el-button>
          <el-button type="primary" :loading="submitting" @click="submit">创建</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.kb-dialog-foot { display: flex; align-items: center; justify-content: space-between; }
.kb-dialog-actions { display: flex; gap: 8px; }
</style>

<style>
/* E-01 实测的弹窗尺寸/内边距/圆角/阴影（:deep 之外的全局覆盖才能盖住 el-dialog 默认值） */
.kb-dialog.el-dialog {
  border-radius: 4px;
  padding: 24px;
  box-shadow: 0 12px 32px 4px rgba(0, 0, 0, 0.04), 0 8px 20px 0 rgba(0, 0, 0, 0.08);
}
.kb-dialog .el-dialog__header { padding: 0 40px 24px 0; }
.kb-dialog .el-dialog__body { padding: 0; }
/* 实测弹窗总高 425（我们初版 526）—— 先按更紧的行距压，剩余差额待用真实截图再校 */
.kb-dialog .el-form-item { margin-bottom: 16px; }   /* 实测 margin-bottom 15.9999px */
</style>
