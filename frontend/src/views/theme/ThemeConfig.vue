<script setup>
import { reactive } from 'vue'
import { ElMessage } from 'element-plus'

/**
 * 主题配置页 —— 规格来自 R237 实测：
 *   整页容器 `.theme-page` (260,75,1640×853)；
 *   表单标签实测：系统主题色 / 导航选中色 / logo配置 / 首页背景配置 / logo名称 /
 *                首页标题名称 / AI 配置；
 *   左栏输入实测 728 宽（logo名称 @402,348；首页标题名称 @402,396），行距 48；
 *   右栏输入实测 586 / 632 宽（@1282,246 / @1248,287）；
 *   顶部有「首页配置预览」与「还原配置」。
 * 两栏的**分界与左预览卡的内容**未取到（参考站预览是渲染出来的首页），这里只保留占位区。
 */
const form = reactive({
  themeColor: '#1b88ff',
  navColor: '#1b88ff',
  logoName: '',
  homeTitle: '',
  aiKey: '',
  aiPrompt: '',
})

function save() {
  ElMessage.info('主题配置：界面已就位，保存接口待接')
}
</script>

<template>
  <div class="wrap">
    <section class="card">
      <header class="head">
        <h2 class="title">主题配置</h2>
        <el-button>还原配置</el-button>
      </header>

      <div class="cols">
        <!-- 左：首页配置预览（参考站这块是实时预览；内容未取到，留占位，不放假预览） -->
        <div class="col">
          <p class="col-title">首页配置预览</p>
          <div class="preview">
            <p class="preview-tip">预览区：参考站的预览内容未获取</p>
          </div>
        </div>

        <!-- 右：配置表单（标签与宽度均实测） -->
        <div class="col">
          <p class="col-title">配置项</p>
          <el-form :model="form" label-width="110px">
            <el-form-item label="系统主题色">
              <el-color-picker v-model="form.themeColor" />
              <span class="hint">为了方便您的使用，不建议使用白色</span>
            </el-form-item>
            <el-form-item label="导航选中色">
              <el-color-picker v-model="form.navColor" />
            </el-form-item>
            <el-form-item label="logo名称">
              <el-input v-model="form.logoName" placeholder="请输入logo名称" style="width: 586px" />
            </el-form-item>
            <el-form-item label="首页标题名称">
              <el-input v-model="form.homeTitle" placeholder="请输入首页标题名称" style="width: 586px" />
            </el-form-item>
            <el-form-item label="首页背景配置">
              <el-upload :auto-upload="false" :show-file-list="true">
                <el-button>选择图片</el-button>
              </el-upload>
            </el-form-item>
            <el-form-item label="AI 配置">
              <el-input v-model="form.aiKey" placeholder="Type something" style="width: 586px" />
              <el-input v-model="form.aiPrompt" type="textarea" :rows="2" placeholder="Please input"
                        style="width: 632px; margin-top: 8px" />
            </el-form-item>
          </el-form>
          <div class="foot">
            <el-button type="primary" @click="save">保存</el-button>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.wrap { padding: 20px; min-height: 100%; }
.card { background: #fff; border-radius: 6px; padding: 20px; }
.head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }
.title { margin: 0; font-size: 18px; font-weight: 700; }
/* 左右两栏：实测左栏输入 728 宽、右栏 586/632 宽（近似：分界比例） */
.cols { display: flex; gap: 24px; align-items: flex-start; }
.col { flex: 1 1 50%; min-width: 0; }
.col-title { margin: 0 0 12px; font-size: 14px; font-weight: 500; color: var(--c-text); }
.preview {
  border: 1px dashed var(--c-border);
  border-radius: var(--r-card);
  min-height: 320px;
  display: grid;
  place-items: center;
  color: var(--c-text-th);
  font-size: 12px;
}
.hint { margin-left: 8px; font-size: 12px; color: var(--c-text-th); }
.foot { margin-top: 8px; }
</style>
