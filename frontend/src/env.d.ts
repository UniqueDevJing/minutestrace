/// <reference types="vite/client" />

import 'vue'
import type { translate } from './design/i18n'

declare module 'vue' {
  interface ComponentCustomProperties {
    /** The message catalogue lookup, available in every template. */
    $t: typeof translate
  }
}

export {}
