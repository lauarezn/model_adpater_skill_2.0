<script setup lang="ts">
/*
 * -------------------------------------------------------------------------
 * This file is part of the MindStudio project.
 * Copyright (c) 2026 Huawei Technologies Co.,Ltd.
 *
 * MindStudio is licensed under Mulan PSL v2.
 * You can use this software according to the terms and conditions of the Mulan PSL v2.
 * You may obtain a copy of Mulan PSL v2 at:
 *
 *          http://license.coscl.org.cn/MulanPSL2
 *
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
 * EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
 * MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
 * See the Mulan PSL v2 for more details.
 * -------------------------------------------------------------------------
 */

/**
 * Scenario Performance (场景化极致性能) — merged into the msmodeling console.
 * Renders the measured-first / cache / simulation / deployment-script workspace
 * served by the workbench at /msmodeling/perf-frame, and keeps its theme in
 * sync with the console shell.
 */
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRoute } from 'vue-router'
import { useTheme } from '@/composables/useTheme'

const { theme } = useTheme()
const route = useRoute()
const frame = ref<HTMLIFrameElement | null>(null)

const queryTheme = route.query.theme
const current = ref<'light' | 'dark'>(
  queryTheme === 'dark' || queryTheme === 'light' ? queryTheme : theme.value,
)
const frameSrc = `/msmodeling/perf-frame?embed=1&theme=${current.value}`

function pushTheme(): void {
  frame.value?.contentWindow?.postMessage({ type: 'pae-theme', theme: current.value }, '*')
}

function onMessage(ev: MessageEvent): void {
  const data = ev.data as { type?: string; theme?: string } | null
  if (data && data.type === 'pae-theme' && (data.theme === 'dark' || data.theme === 'light')) {
    current.value = data.theme
  }
}

watch(current, pushTheme)
watch(theme, (next) => {
  if (queryTheme !== 'dark' && queryTheme !== 'light') current.value = next
})

onMounted(() => {
  window.addEventListener('message', onMessage)
  frame.value?.addEventListener('load', pushTheme)
})

onBeforeUnmount(() => {
  window.removeEventListener('message', onMessage)
})
</script>

<template>
  <div class="perf-page">
    <iframe ref="frame" class="perf-frame" :src="frameSrc" title="场景化极致性能"></iframe>
  </div>
</template>

<style scoped>
.perf-page {
  height: 100%;
}

.perf-frame {
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
}
</style>
