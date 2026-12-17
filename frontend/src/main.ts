import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { translate } from './design/i18n'

// Fonts are self-hosted: no cross-origin request, and font-display: swap
// keeps the first paint readable while the woff2 is still arriving.
import '@fontsource-variable/inter/wght.css'
import '@fontsource-variable/jetbrains-mono/wght.css'

import './styles/index.css'

// `$t` is available in every template; a module imports `translate` itself.
const app = createApp(App)
app.config.globalProperties.$t = translate
app.use(router).mount('#app')
