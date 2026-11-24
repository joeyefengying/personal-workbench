<script setup>
import { ref, computed, onMounted } from 'vue'
import { scanVisuals } from '@/api'
import { message } from 'ant-design-vue'

const projects = ref([])
const loading = ref(false)
const totalCount = ref(0)
const typeStats = ref({})
const typeFilter = ref('')
const searchText = ref('')

const kindMeta = {
  archify:   { icon: '🏗️', label: 'archify 交互图' },
  drawio:    { icon: '📐', label: 'drawio 源文件' },
  image:     { icon: '🖼️', label: 'PNG/SVG 图片' },
  'html-report': { icon: '📄', label: 'HTML 报告' },
  pdf:       { icon: '📕', label: 'PDF' },
}

async function load() {
  loading.value = true
  try {
    const d = await scanVisuals(typeFilter.value)
    if (d.ok) {
      projects.value = d.projects || []
      totalCount.value = d.total || 0
      typeStats.value = d.types || {}
    } else {
      message.error(d.error || '加载失败')
    }
  } catch (e) {
    message.error('加载失败')
  } finally {
    loading.value = false
  }
}

function changeFilter(k) {
  typeFilter.value = k
  load()
}

const filteredProjects = computed(() => {
  if (!searchText.value.trim()) return projects.value
  const q = searchText.value.toLowerCase()
  return projects.value.map(proj => ({
    ...proj,
    modules: proj.modules.map(mod => ({
      ...mod,
      items: mod.items.filter(it => it.title.toLowerCase().includes(q)),
    })).filter(mod => mod.items.length > 0),
  })).filter(proj => proj.modules.length > 0)
})

const collapsedMods = ref({})
function toggleMod(projName, modName) {
  collapsedMods.value[`${projName}::${modName}`] = !collapsedMods.value[`${projName}::${modName}`]
}
function isCollapsed(projName, modName) {
  return collapsedMods.value[`${projName}::${modName}`] || false
}

onMounted(load)
</script>

<template>
  <div class="vh-root">
    <!-- 顶栏 -->
    <div class="vh-header">
      <h2 class="wb-page-title">🧠 可视化中心</h2>
      <div class="vh-header-spacer" />
      <a-tag v-if="totalCount" color="purple">{{ totalCount }} 件资产</a-tag>
      <a-button class="wb-btn" size="small" :loading="loading" @click="load">刷新</a-button>
    </div>

    <!-- 工具栏 -->
    <a-card size="small" style="margin-bottom:16px">
      <div class="vh-toolbar">
        <a-input
          v-model:value="searchText"
          placeholder="🔍 搜索标题..."
          size="small"
          style="width: 280px"
          allow-clear
        />
        <div class="vh-filters">
          <a-tag
            v-for="(meta, kind) in kindMeta" :key="kind"
            :color="typeFilter === kind ? 'blue' : undefined"
            :style="{ opacity: typeStats[kind] ? 1 : 0.35, cursor: 'pointer' }"
            @click="changeFilter(typeFilter === kind ? '' : kind)"
          >
            {{ meta.icon }} {{ meta.label }}
            <template v-if="typeStats[kind]"> · {{ typeStats[kind] }}</template>
          </a-tag>
          <a-tag v-if="typeFilter" color="red" @click="changeFilter('')" style="cursor: pointer">✕ 清除</a-tag>
        </div>
      </div>
    </a-card>

    <!-- 列表 -->
    <a-spin :spinning="loading">
      <template v-if="filteredProjects.length">
        <div v-for="proj in filteredProjects" :key="proj.name" style="margin-bottom:16px">
          <a-card size="small" :title="proj.name" class="vh-proj-card">
            <template #extra>
              <a-tag color="blue">{{ proj.total }} 件</a-tag>
            </template>

            <div v-for="mod in proj.modules" :key="mod.name" class="vh-mod">
              <div class="vh-mod-hd" @click="toggleMod(proj.name, mod.name)">
                <span class="vh-mod-arrow">{{ isCollapsed(proj.name, mod.name) ? '▸' : '▾' }}</span>
                <span class="vh-mod-name">{{ mod.name }}</span>
                <span class="vh-mod-cnt">{{ mod.count }} 项</span>
              </div>

              <div v-if="!isCollapsed(proj.name, mod.name)" class="vh-items">
                <div v-for="item in mod.items" :key="item.title" class="vh-item">
                  <span class="vh-item-title">{{ item.title }}</span>
                  <span class="vh-item-links">
                    <a-button v-if="item.archify_url" type="link" size="small" :href="item.archify_url" target="_blank" title="archify 交互图">🏗️</a-button>
                    <a-button v-if="item.drawio_path" type="link" size="small" :href="'file://' + item.drawio_path" title="drawio 源文件">📐</a-button>
                    <a-button v-if="item.image_url" type="link" size="small" :href="item.image_url" target="_blank" title="PNG/SVG">🖼️</a-button>
                    <a-button v-if="item['html-report_url']" type="link" size="small" :href="item['html-report_url']" target="_blank" title="HTML 报告">📄</a-button>
                    <a-button v-if="item.view_url" type="link" size="small" :href="item.view_url" target="_blank" title="查看">👁️</a-button>
                  </span>
                </div>
              </div>
            </div>
          </a-card>
        </div>
      </template>
      <a-empty v-else-if="!loading" description="未发现匹配的可视化资产" style="padding:60px 0" />
    </a-spin>
  </div>
</template>

<style scoped>
.vh-root { padding: 0; max-width: 1100px; }

.vh-header {
  display: flex; align-items: center; gap: 10px; margin-bottom: 12px;
}
.vh-header-spacer { flex: 1; }

.vh-toolbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.vh-filters { display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }

.vh-mod { margin: 2px 0; }
.vh-mod-hd {
  display: flex; align-items: center; gap: 6px;
  padding: 6px 8px; cursor: pointer; border-radius: 4px;
  user-select: none; transition: background .1s;
}
.vh-mod-hd:hover { background: #f5f6fa; }
.vh-mod-arrow { font-size: 11px; color: #bbb; width: 14px; flex-shrink: 0; }
.vh-mod-name { font-size: 13px; font-weight: 600; color: #4b5563; }
.vh-mod-cnt { font-size: 11px; color: #aaa; margin-left: auto; }

.vh-items { margin: 2px 0 8px 22px; }
.vh-item {
  display: flex; align-items: center; gap: 8px;
  padding: 3px 8px; border-radius: 4px; transition: background .08s;
}
.vh-item:hover { background: #f8f9fb; }
.vh-item-title {
  flex: 1; font-size: 12px; color: #374151;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.vh-item-links {
  display: flex; gap: 0; flex-shrink: 0; align-items: center;
  opacity: 0.45;
}
.vh-item:hover .vh-item-links { opacity: 1; }
</style>