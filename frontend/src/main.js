import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import './styles/tokens.css'   // 必须排在 element-plus 之后，才能盖住它的默认变量
import App from './App.vue'

// Element Plus 默认是英文文案（分页会显示 Total / Go to），参考站是中文 —— 挂中文包
createApp(App).use(ElementPlus, { locale: zhCn }).mount('#app')
