<script setup>
import { reactive, ref } from 'vue'
import UserMenu from './UserMenu.vue'

const emit = defineEmits(['select'])

/**
 * A 节结构树：21 个菜单项（智能问答 / 知识库 / 智能体编排 / 模型管理 为一级项，
 * 其余按参考站分组）。分组的父子归属按 A 节树还原；「近似」处见注释。
 */
const NAV = [
  { name: '智能问答' },
  { name: '知识库' },
  { name: '内容生成', children: ['报告生成', '我的素材', '我的报告', '文本模板'] },
  { name: '智能体编排' },
  { name: '文件分析', children: ['业务管理', '文件管理', '文件列表'] },
  { name: 'PPT', children: ['PPT列表', '模板列表'] },
  { name: '模型管理', children: ['训练数据集', '评测数据集', '问答对', '模型评测'] },
  { name: '系统管理', children: ['主题配置', '登录日志', '模型设置', '问题反馈'] },
]

/**
 * 图标：从参考站页面内存里取出的 8 张 20px PNG（data URI 解码后落在
 * templates/assets/nav/ 下，经 /ui-assets 提供）。参考站只给「一级项 / 分组标题」配图标，
 * 分组里的子项没有图标 —— 与第 167 轮定的口径一致。
 */
const ICONS = {
  智能问答: '/ui-assets/nav/01_icon.png',
  知识库: '/ui-assets/nav/02_icon.png',
  内容生成: '/ui-assets/nav/03_icon.png',
  智能体编排: '/ui-assets/nav/04_icon.png',
  文件分析: '/ui-assets/nav/05_icon.png',
  PPT: '/ui-assets/nav/06_ppt.png',
  模型管理: '/ui-assets/nav/07_icon.png',
  系统管理: '/ui-assets/nav/08_icon.png',
}

// 参考站初始状态：分组全部收起（截图取证），不是展开
const props = defineProps({
  active: { type: String, default: '智能问答' },
  collapsed: { type: Boolean, default: false },
  /** 哪些名字是「真页面」——分组名同时是页面时（如「模型管理」），点一下要跳页而不是只展开 */
  pages: { type: Array, default: () => [] },
})

// 分组点击：若该分组名本身就是页面 → 跳页；否则只做展开/收起
function onGroup(name) {
  if (props.pages.includes(name)) emit('select', name)
  toggle(name)
}

const open = reactive({})

function toggle(g) {
  open[g] = !open[g]
}
</script>

<template>
  <aside class="aside" :class="{ 'aside--collapsed': collapsed }">
    <div class="brand">
      <!-- 参考站左上角就是一张 41×46 的 logo 图（实测坐标 61,34），不带文字 -->
      <img class="brand-logo" :src="'/ui-assets/logo.png'" alt="AI HUB" />
    </div>

    <nav class="nav">
      <template v-for="g in NAV" :key="g.name">
        <!-- 一级项 / 分组标题：B-3 实测 line-height 45px、padding 0 20px、14px 500 -->
        <template v-if="!g.children">
          <div class="nav-item" :class="{ 'is-active': active === g.name }"
               @click="emit('select', g.name)">
            <span class="nav-left">
              <img v-if="ICONS[g.name]" class="nav-ico" :src="ICONS[g.name]" alt="" />
              <span class="nav-text">{{ g.name }}</span>
            </span>
          </div>
        </template>
        <template v-else>
          <div class="nav-item nav-group" @click="onGroup(g.name)">
            <span class="nav-left">
              <img v-if="ICONS[g.name]" class="nav-ico" :src="ICONS[g.name]" alt="" />
              <span class="nav-text">{{ g.name }}</span>
            </span>
            <svg class="chev" :class="{ 'chev--open': open[g.name] }" viewBox="0 0 24 24"
                 width="12" height="12" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M9 6l6 6-6 6" />
            </svg>
          </div>
          <div v-show="open[g.name]" class="nav-children">
            <div v-for="c in g.children" :key="c" class="nav-item nav-child"
                 :class="{ 'is-active': active === c }" @click="emit('select', c)">
              <span class="nav-text">{{ c }}</span>
            </div>
          </div>
        </template>
      </template>
    </nav>

    <!-- 左下角账号栏（R227 实测：41 高、人形图标 20 + 名字 14、整行居中） -->
    <UserMenu />
  </aside>
</template>

<style scoped>
.aside {
  flex: 0 0 var(--w-aside);
  width: var(--w-aside);
  background: var(--c-white);       /* B-2：白底 */
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid #f0f0f0;  /* 近似：spec 未取侧栏右边框色 */
}
.aside--collapsed { flex-basis: 64px; width: 64px; }

/* 实测：logo 图 41×46 位于 (61,34)，即品牌区高约 83、左侧留 20 */
.brand {
  height: 83px;
  display: flex;
  align-items: center;
  padding: 0 var(--sp-nav-x);
}
.brand-logo { width: 41px; height: 46px; object-fit: contain; }
.brand-name { font-size: var(--fs-title); font-weight: 600; color: var(--c-text); }

/* 实测：品牌区高 83，第一个菜单项 y=115 —— 中间空 32 */
.nav { flex: 1 1 auto; overflow: auto; padding-top: 32px; }

/* B-3：45 高 / 0 20px / 14px 500 / #303133；选中 #1B88FF */
.nav-item {
  height: var(--h-nav-item);
  line-height: var(--h-nav-item);
  padding: 0 var(--sp-nav-x);
  font-size: var(--fs-base);
  font-weight: var(--fw-medium);
  color: var(--c-text-nav);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: space-between;
  white-space: nowrap;
}
.nav-item:hover { color: var(--c-primary); }   /* 近似：hover 颜色 spec 未取 */
/* 选中态：参考站截图是「浅蓝底 + 蓝色文字」的圆角条（底色值 spec 未取 → 近似） */
.nav-item.is-active {
  color: var(--c-primary);
  background: #e8f1fe;
  border-radius: 4px;
  margin: 0 8px;
  padding: 0 12px;
}
.nav-left { display: flex; align-items: center; gap: 10px; min-width: 0; }
/* 图标 20×20（参考站每个一级项前一枚彩色 PNG） */
.nav-ico { width: 20px; height: 20px; flex: 0 0 auto; object-fit: contain; }
.nav-child { padding-left: 36px; }             /* 近似：子项缩进 */
.nav-text { overflow: hidden; text-overflow: ellipsis; }
.chev { transition: transform 0.2s; color: #a8abb2; }
.chev--open { transform: rotate(90deg); }
</style>
