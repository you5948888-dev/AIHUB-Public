<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { modelApi } from '../../api/http'
import AddModelDialog from './AddModelDialog.vue'

/**
 * 模型设置页 —— 结构照 R277 在参考站实测（此前这页是「表 + 通用表单弹窗」，与参考不是一回事）：
 *   整页：h4「模型设置」（p-16，底 8）
 *   左栏 280（p-8、右边框）：一条「全部模型」（宫格图标）+ 折叠「在线模型 / 私有模型」，
 *       两个分组里的供应商名逐个照抄（在线 18 / 私有 4），点一下按该供应商过滤右侧
 *   右栏：p-24 头（h4 = 当前筛选名）+ 一行工具条（左「添加模型」，右「启用状态：」开关 +
 *       「模型名称」下拉 + 搜索框）+ 模型卡网格（实测卡 427×180、三列、悬停出阴影）
 *   卡面实测四行：模型名称 + 标签（公用/私有）、模型类型、基础模型、创建者
 *       —— 权限与创建者已在 migration 0018 落库（visibility / creator），卡面按参考站原样显示。
 *   卡右上两个图标按钮（默认项那枚是 disabled）：一枚直接「设为默认」，一枚「⋯」菜单（编辑 / 删除）。
 */
const ONLINE = [
  '阿里云百炼', 'Anthropic', 'Amazon Bedrock', 'Azure OpenAI', 'DeepSeek', 'Gemini',
  'Kimi', 'OCR', 'OpenAI', '通义千问', 'SILICONFLOW', 'Text Embeddings Inference',
  '腾讯云', '腾讯混元', '火山引擎', '千帆大模型', '讯飞星火', '智谱AI',
]
const PRIVATE = ['本地模型', 'Ollama', 'vLLM', 'Xorbits Inference']

/** 参考站供应商名 → 后端 provider 键（后端只有 7 个键） */
const PROVIDER_KEY = {
  DeepSeek: 'deepseek',
  OpenAI: 'openai',
  阿里云百炼: 'public',
  本地模型: 'local',
}

const items = ref([])
const loading = ref(false)
const provider = ref('')          // 左栏选中的供应商（空 = 全部模型）
const onlyEnabled = ref(true)     // 右栏「启用状态」开关，参考站默认打开
const namePick = ref('')          // 「模型名称」下拉
const keyword = ref('')           // 搜索框
// 参考站初始两折都是收起的（el-collapse-item aria-expanded=false）
const openGroups = ref([])
const adding = ref(false)
const editing = ref(null)

const title = computed(() => provider.value || '全部模型')

const nameOptions = computed(() => [...new Set(items.value.map((m) => m.name))])

const cards = computed(() => {
  let list = items.value
  if (provider.value) {
    const key = PROVIDER_KEY[provider.value]
    list = list.filter((m) => (key ? m.provider === key : m.provider_name === provider.value))
  }
  if (onlyEnabled.value) list = list.filter((m) => m.enabled)
  if (namePick.value) list = list.filter((m) => m.name === namePick.value)
  const kw = keyword.value.trim().toLowerCase()
  if (kw) {
    list = list.filter((m) => [m.name, m.kind_name, m.model, m.base]
      .some((v) => String(v || '').toLowerCase().includes(kw)))
  }
  return list
})

async function reload() {
  loading.value = true
  try {
    const res = await modelApi.providers()
    items.value = res?.data?.data?.items || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(reload)

function pickProvider(name) {
  provider.value = provider.value === name ? '' : name
}

async function makeDefault(m) {
  if (m.is_default) return
  try {
    await modelApi.activateProvider(m.id)
    ElMessage.success(`已切换到「${m.name}」`)
    await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '切换失败')
  }
}

function onMenu(cmd, m) {
  if (cmd === 'edit') {
    editing.value = m
    return
  }
  removeOne(m)
}

async function removeOne(m) {
  try {
    await ElMessageBox.confirm(
      `确认删除模型配置「${m.name}」？同类型若无其它默认项，调用会失败。`,
      '提示',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await modelApi.removeProvider(m.id)
    ElMessage.success('已删除')
    await reload()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}

async function onSaved() {
  adding.value = false
  editing.value = null
  await reload()
}
</script>

<template>
  <div class="ms">
    <h4 class="ms-title">模型设置</h4>

    <div class="ms-body">
      <aside class="ms-left">
        <ul class="ms-all">
          <li class="ms-all-item" :class="{ on: !provider }" @click="provider = ''">
            <span class="ms-grid-ico">
              <svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor">
                <path d="M8.33 1.67H2.5a.83.83 0 0 0-.83.83v5.83c0 .46.37.83.83.83h5.83c.46 0 .83-.37.83-.83V2.5a.83.83 0 0 0-.83-.83Z" />
                <path d="M8.33 10.83H2.5a.83.83 0 0 0-.83.83v5.84c0 .46.37.83.83.83h5.83c.46 0 .83-.37.83-.83v-5.84a.83.83 0 0 0-.83-.83Z" />
                <path d="M17.5 1.67h-5.83a.83.83 0 0 0-.84.83v5.83c0 .46.38.83.84.83h5.83c.46 0 .83-.37.83-.83V2.5a.83.83 0 0 0-.83-.83Z" />
                <path d="M17.45 10.83h-5.73c-.5 0-.89.4-.89.89v5.73c0 .49.4.88.89.88h5.73c.5 0 .88-.4.88-.88v-5.73c0-.5-.39-.89-.88-.89Z" />
              </svg>
            </span>
            <span>全部模型</span>
          </li>
        </ul>

        <el-collapse v-model="openGroups" class="ms-collapse">
          <el-collapse-item title="在线模型" name="在线模型">
            <ul class="ms-list">
              <li v-for="p in ONLINE" :key="p" class="ms-item" :class="{ on: provider === p }"
                  @click="pickProvider(p)">{{ p }}</li>
            </ul>
          </el-collapse-item>
          <el-collapse-item title="私有模型" name="私有模型">
            <ul class="ms-list">
              <li v-for="p in PRIVATE" :key="p" class="ms-item" :class="{ on: provider === p }"
                  @click="pickProvider(p)">{{ p }}</li>
            </ul>
          </el-collapse-item>
        </el-collapse>
      </aside>

      <section class="ms-right">
        <div class="ms-head">
          <h4 class="ms-head-title">{{ title }}</h4>
          <div class="ms-tools">
            <div class="ms-tools-left">
              <el-button type="primary" @click="adding = true">添加模型</el-button>
            </div>
            <div class="ms-tools-right">
              <span class="ms-switch-label">启用状态：</span>
              <el-switch v-model="onlyEnabled" />
              <el-select v-model="namePick" placeholder="模型名称" clearable filterable
                         class="ms-select">
                <el-option v-for="n in nameOptions" :key="n" :label="n" :value="n" />
              </el-select>
              <el-input v-model="keyword" placeholder="请输入模型名称" clearable class="ms-search" />
            </div>
          </div>
        </div>

        <div v-loading="loading" class="ms-cards">
          <el-card v-for="m in cards" :key="m.id" class="ms-card" shadow="hover">
            <div class="ms-card-head">
              <span class="ms-cube">
                <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor">
                  <path d="M12 2 3 7v10l9 5 9-5V7l-9-5Zm0 2.3 6.6 3.7L12 11.7 5.4 8 12 4.3ZM5 9.7l6 3.4v6.3l-6-3.3V9.7Zm8 9.7v-6.3l6-3.4v6.4l-6 3.3Z" />
                </svg>
              </span>
              <span class="ms-card-name" :title="m.name">{{ m.name }}</span>
              <span class="ms-card-acts">
                <el-button text size="small" :disabled="m.is_default" title="设为默认"
                           @click="makeDefault(m)">
                  <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor">
                    <path d="M12 2.5 14.9 9l7.1.6-5.4 4.7 1.6 7L12 17.7 5.8 21.3l1.6-7L2 9.6 9.1 9 12 2.5Z" />
                  </svg>
                </el-button>
                <el-dropdown trigger="click" @command="(c) => onMenu(c, m)">
                  <el-button text size="small" class="ms-more">⋯</el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="edit">编辑</el-dropdown-item>
                      <el-dropdown-item command="delete">删除</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </span>
            </div>
            <!-- 参考站标签在名字下一行（.model-container > .mt-4 > el-tag）：公用 / 私有 -->
            <div class="ms-card-tags">
              <el-tag size="small" type="info">{{ m.visibility_text || '私有' }}</el-tag>
              <el-tag v-if="m.is_default" size="small" type="info">默认</el-tag>
              <el-tag v-if="!m.enabled" size="small" type="info">停用</el-tag>
            </div>
            <!-- 参考站卡面四行：模型类型 / 基础模型 / 创建者 -->
            <ul class="ms-facts">
              <li><span class="ms-fact-k">模型类型</span><span class="ms-fact-v">{{ m.kind_name || '—' }}</span></li>
              <li><span class="ms-fact-k">基础模型</span><span class="ms-fact-v">{{ m.model || '—' }}</span></li>
              <li><span class="ms-fact-k">创建者</span><span class="ms-fact-v">{{ m.creator || '—' }}</span></li>
            </ul>
          </el-card>

          <p v-if="!loading && !cards.length" class="ms-empty">暂无数据</p>
        </div>
      </section>
    </div>

    <AddModelDialog v-if="adding" @close="adding = false" @done="onSaved" />
    <AddModelDialog v-if="editing" :model="editing" @close="editing = null" @done="onSaved" />
  </div>
</template>

<style scoped>
/* 参考站这一页不带额外内边距：h4 紧贴 main 的 20px 内边距（实测 260,75） */
.ms { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.ms-title {
  margin: 0;
  padding: 16px 16px 8px;
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--c-text);
}
.ms-body { flex: 1 1 auto; display: flex; min-height: 0; }

.ms-left {
  flex: 0 0 280px;
  width: 280px;
  padding: 8px;
  border-right: 1px solid #f0f0f0;
  overflow: auto;
}
.ms-all { margin: 0 0 8px; padding: 0; list-style: none; }
.ms-all-item,
.ms-item {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 8px;
  border-radius: var(--r-card);
  font-size: var(--fs-base);
  color: var(--c-text);
  cursor: pointer;
}
.ms-all-item:hover,
.ms-item:hover { color: var(--c-primary); }
.ms-all-item.on,
.ms-item.on { color: var(--c-primary); background: #e8f1fe; }
.ms-grid-ico { display: inline-flex; color: var(--c-primary); }
.ms-list { margin: 0; padding: 0; list-style: none; }
.ms-collapse :deep(.el-collapse-item__header) {
  height: 32px;
  font-size: var(--fs-base);
  color: var(--c-text);
}
.ms-collapse :deep(.el-collapse-item__content) { padding-bottom: 4px; }

.ms-right { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; }
.ms-head { padding: 24px 24px 0; margin-bottom: 20px; }
.ms-head-title { margin: 0; font-size: var(--fs-title); font-weight: 600; color: var(--c-text); }
.ms-tools {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 16px;
}
.ms-tools-right { display: flex; align-items: center; gap: 10px; }
.ms-switch-label { font-size: var(--fs-base); color: var(--c-text); }
.ms-select { width: 200px; }
.ms-search { width: 220px; }

.ms-cards {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 0 24px 24px;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  align-content: start;
}
/* 卡实测 427×180；这里用 grid 三等分 + 定高，尺寸随窗口弹性 */
.ms-card { height: 180px; }
.ms-card :deep(.el-card__body) { padding: 16px 20px; }
.ms-card-head { display: flex; align-items: center; gap: 8px; }
.ms-cube { display: inline-flex; color: var(--c-text); }
.ms-card-name {
  font-size: var(--fs-base);
  font-weight: 500;
  color: var(--c-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ms-card-acts { margin-left: auto; display: inline-flex; align-items: center; }
.ms-more { padding: 0 4px; font-size: 16px; line-height: 1; }
.ms-card-tags { display: flex; gap: 6px; margin-top: 4px; min-height: 20px; }
.ms-facts { margin: 8px 0 0; padding: 0; list-style: none; }
.ms-facts li { display: flex; margin-top: 6px; font-size: var(--fs-base); }
.ms-fact-k { flex: 0 0 72px; color: #909399; }
.ms-fact-v { flex: 1 1 auto; min-width: 0; color: var(--c-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ms-empty { grid-column: 1 / -1; margin: 40px 0; text-align: center; color: #bbb; }
</style>
