import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  // public 目前仅存放品牌源文件，交由 Vite 按引用打包至 /assets，避免另发一份 /brand。
  publicDir: false,
  server: {
    proxy: {
      '/api': 'http://localhost:8000'
    }
  },
  build: {
    // 阶段六A：首屏不再等一个 1.4 MB 的单包。
    // 框架、组件库与图表库各自成块，业务代码按需加载；浏览器可以并行下载，
    // 升级组件库时也不会让业务 chunk 一起失效。
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('echarts')) return 'vendor-echarts'
          if (id.includes('element-plus') || id.includes('@element-plus')) return 'vendor-element'
          if (id.includes('/vue/') || id.includes('@vue') || id.includes('pinia') || id.includes('vue-router')) return 'vendor-vue'
          return 'vendor'
        }
      }
    },
    chunkSizeWarningLimit: 900
  }
})
