<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

/**
 * 左下角账号栏 + 向上弹出的菜单。
 * 规格来源：R227 对参考站的实测（不来自 A/B 两节）——
 *   一行 41 高、padding 10px 0、整行水平居中；人形图标 20px #333 + 用户名 14px #333；
 *   菜单 180 宽、一项 47 高、14px #1f2329、项间 1px #dee0e3、白底圆角 6、向上弹。
 */
const open = ref(false)
const wrap = ref(null)

const user = ref({ name: '未登录', role: '' })

const roleText = computed(() => user.value.role || '')

function toggle() {
  open.value = !open.value
}
function close() {
  open.value = false
}

function onDocClick(e) {
  if (!open.value) return
  if (wrap.value && wrap.value.contains(e.target)) return
  close()
}
function onKey(e) {
  if (e.key === 'Escape') close()
}

onMounted(() => {
  document.addEventListener('click', onDocClick)
  document.addEventListener('keydown', onKey)
  // 与老前端共用同一份登录态存储
  try {
    const raw = localStorage.getItem('af-user')
    if (raw) {
      const u = JSON.parse(raw)
      user.value = { name: u.nickname || u.username || '未登录', role: u.is_admin ? '管理员' : '普通用户' }
    }
  } catch (e) {
    /* 读不到就保持「未登录」，不臆造 */
  }
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div ref="wrap" class="userbar">
    <!-- 向上弹出的菜单 -->
    <div v-show="open" class="umenu" role="menu">
      <div class="umenu-head">
        <span class="pill pill--good">{{ user.name }}</span>
        <span v-if="roleText" class="pill pill--info">{{ roleText }}</span>
      </div>
      <!-- 菜单项顺序照参考站前端包：个性化配置 → 修改密码 →（系统管理，仅管理员）→ 退出 -->
      <button class="umenu-row" type="button" role="menuitem" @click="close">个性化配置</button>
      <button class="umenu-row" type="button" role="menuitem" @click="close">修改密码</button>
      <button class="umenu-row" type="button" role="menuitem" @click="close">退出</button>
    </div>

    <button class="userbar-btn" type="button" aria-haspopup="menu"
            :aria-expanded="open" @click="toggle">
      <svg class="userbar-ico" viewBox="0 0 1024 1024" width="20" height="20" aria-hidden="true">
        <path fill="currentColor"
              d="M288 320a224 224 0 1 0 448 0 224 224 0 1 0-448 0m544 608H160a32 32 0 0 1-32-32v-96a160 160 0 0 1 160-160h448a160 160 0 0 1 160 160v96a32 32 0 0 1-32 32z" />
      </svg>
      <span class="userbar-name">{{ user.name }}</span>
    </button>
  </div>
</template>

<style scoped>
.userbar {
  position: relative;
  flex: 0 0 var(--h-user-bar);
  height: var(--h-user-bar);
  padding: 0 12px;
  display: flex;
  align-items: center;
  justify-content: center;
}
.userbar-btn {
  width: 100%;
  height: var(--h-user-bar);
  padding: 10px 0;
  border: 0;
  background: transparent;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  cursor: pointer;
  color: #333;
}
.userbar-ico { width: 20px; height: 20px; flex: 0 0 auto; }
.userbar-name { font-size: 14px; color: #333; max-width: 120px; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.userbar-btn:hover { color: var(--c-primary); }

.umenu {
  position: absolute;
  left: 12px;
  bottom: 45px;
  width: 180px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  box-shadow: 0 6px 16px rgba(0, 0, 0, 0.12);
  padding: 4px 0;
  z-index: 60;
}
.umenu-head { display: flex; align-items: center; gap: 6px; padding: 4px 11px 8px; }
.pill {
  font-size: 10px; font-weight: 400; padding: 1px 6px; border-radius: 999px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 80px;
}
.pill--good { background: #e8f8ee; color: #2eb872; }
.pill--info { background: #e8f1fe; color: var(--c-primary); }
.umenu-row {
  display: block;
  width: 100%;
  height: 47px;
  padding: 12px 11px;
  border: 0;
  border-top: 1px solid #dee0e3;
  background: transparent;
  font-size: 14px;
  color: #1f2329;
  text-align: left;
  cursor: pointer;
}
.umenu-row:hover { background: #f5f7fa; }
</style>
