import { ref } from 'vue'

/**
 * 极简导航状态（没有引入 vue-router：这套复刻是单壳内切页）。
 * 抽出来的原因：跨页动作要能「带着内容跳过去」——参考站的文件列表
 * 「批量文件问答」就是先确认文件都已入库，再带着问题进智能问答页。
 */
export const currentPage = ref('智能问答')

/** 进问答页时要预填到输入框里的问题 */
export const chatSeed = ref('')

export function navigate(name) {
  currentPage.value = name
}

export function askWithQuestion(question) {
  chatSeed.value = question
  currentPage.value = '智能问答'
}
