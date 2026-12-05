import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 桌面版（VITE_DESKTOP=1）需要相对路径，否则 file:// 下 /assets/* 会 404。
const isDesktop = process.env.VITE_DESKTOP === '1';

export default defineConfig({
  plugins: [react()],
  base: isDesktop ? './' : '/',
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.VITE_BACKEND_URL || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/health': {
        target: process.env.VITE_BACKEND_URL || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
});
