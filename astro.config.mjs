import { defineConfig } from 'astro/config';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  site: 'https://mhalberto.github.io',
  base: '/Hemeroteca',
  output: 'static',
  vite: {
    plugins: [tailwindcss()],
  },
});
